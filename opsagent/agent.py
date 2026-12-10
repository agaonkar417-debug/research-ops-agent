"""The goal-driven agent loop (Claude Messages API, manual tool loop).

A manual loop rather than the SDK tool runner, because every tool call passes
through two checkpoints the loop owns: the approval gate for writes and the
tracer.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .approval import Approver
from .tools.base import Tool, ToolError
from .tracing import Tracer, to_jsonable

DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """\
You are a research and operations agent. The user gives you a goal in plain \
language; you plan, gather evidence with your tools, and finish the goal.

How to work:
- Start with a short plan. Gather information with read-only tools before you change anything.
- Record each concrete fact you rely on in the research notebook (notebook__add_finding), \
with its source, under one project slug for this goal. Use notebook__compare_entities to \
build comparison tables from what you recorded rather than from memory.
- Use web_search, web_fetch or fetch_url (whichever you have) for anything on the public web, and cite the URLs you used.
- If a source fails to load and you fall back on your own knowledge, record that fact with source "model knowledge" and say plainly in the final report which facts were not checked against a source.
- Tools whose description says WRITE need a human's approval. A human sees each call \
and may decline it. Before a write, say in one sentence what you are about to do and why. \
If a write is declined, do not retry the same action; adapt, or report what you would have done.
- Group related writes (e.g. one labels call per issue) and do not make writes the goal did not ask for.
- When you are done, reply with a concise final report: what you found, what you changed \
(and what was declined), and links to sources or files. Do not pad it.
"""


@dataclass
class RunResult:
    final_text: str
    stop_reason: str
    turns: int
    usage: dict[str, int] = field(default_factory=dict)
    trace_path: str = ""


class Agent:
    def __init__(
        self,
        client: Any,
        tools: list[Tool],
        approver: Approver,
        tracer: Tracer,
        model: str = DEFAULT_MODEL,
        effort: str = "high",
        max_turns: int = 40,
        web_tools: bool = True,
        server_fallbacks: bool = True,
        max_tokens: int = 16000,
    ):
        self.client = client
        self.tools = {t.name: t for t in tools}
        self.approver = approver
        self.tracer = tracer
        self.model = model
        self.effort = effort
        self.max_turns = max_turns
        self.web_tools = web_tools
        self.server_fallbacks = server_fallbacks
        self.max_tokens = max_tokens

    # ---- request building -------------------------------------------------

    def _api_tools(self) -> list[dict]:
        tools = [t.to_api() for t in self.tools.values()]
        if self.web_tools:
            tools += [
                {"type": "web_search_20260318", "name": "web_search", "max_uses": 10},
                {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 15},
            ]
        return tools

    def _system(self) -> str:
        return SYSTEM_PROMPT + f"\nToday's date: {date.today().isoformat()}."

    def _request(self, messages: list) -> dict:
        req: dict[str, Any] = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=self._system(),
            tools=self._api_tools(),
            messages=messages,
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": self.effort},
            cache_control={"type": "ephemeral"},
        )
        if self.server_fallbacks:
            # On a safety-classifier refusal, the API re-runs the turn on a fallback model.
            req["betas"] = ["server-side-fallback-2026-07-01"]
            req["fallbacks"] = "default"
        return req

    # ---- main loop --------------------------------------------------------

    async def run(self, goal: str) -> RunResult:
        messages: list[dict] = [{"role": "user", "content": goal}]
        totals: dict[str, int] = {}
        sent = 0  # number of messages already logged in an earlier model_call span
        result: RunResult | None = None

        with self.tracer.span("run", "agent.run", goal=goal, model=self.model, effort=self.effort,
                              tools=[{"name": t.name, "writes": t.writes, "source": t.source}
                                     for t in self.tools.values()],
                              web_tools=self.web_tools) as run_span:
            for turn in range(1, self.max_turns + 1):
                response = await self._model_call(turn, messages, sent)
                sent = len(messages)
                for k, v in (to_jsonable(response.usage) or {}).items():
                    if isinstance(v, int):
                        totals[k] = totals.get(k, 0) + v

                messages.append({"role": "assistant", "content": response.content})
                stop = response.stop_reason

                if stop == "end_turn" or stop == "stop_sequence":
                    result = RunResult(_text(response), stop, turn, totals)
                    break
                if stop == "refusal":
                    details = to_jsonable(getattr(response, "stop_details", None))
                    result = RunResult(f"The model declined this request. Details: {details}", stop, turn, totals)
                    break
                if stop == "pause_turn":  # a server tool (web search/fetch) hit its iteration limit; resume
                    continue

                tool_uses = [b for b in response.content if b.type == "tool_use"]
                if stop == "max_tokens":
                    if tool_uses:  # inputs may be truncated: never run them
                        messages.append({"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                             "content": "Not run: your response hit max_tokens, so this input may be "
                                        "truncated. Retry with a smaller input."} for b in tool_uses]})
                    else:
                        messages.append({"role": "user", "content": "Continue from where you stopped."})
                    continue

                if stop == "tool_use":
                    rationale = _rationale(response)
                    results = await self._run_tools(tool_uses, rationale, turn)
                    messages.append({"role": "user", "content": results})
                    continue

                result = RunResult(_text(response) or f"Stopped: {stop}", stop or "unknown", turn, totals)
                break
            else:
                result = RunResult(f"Stopped after max_turns={self.max_turns} without finishing.",
                                   "max_turns", self.max_turns, totals)

            run_span.set(final_text=result.final_text, stop_reason=result.stop_reason,
                         turns=result.turns, usage_total=totals)
        result.trace_path = str(self.tracer.path)
        return result

    async def _model_call(self, turn: int, messages: list, already_logged: int):
        req = self._request(messages)
        attrs: dict[str, Any] = {
            "turn": turn,
            "request": {k: v for k, v in req.items() if k not in ("messages", "system", "tools")},
            "input_messages_new": to_jsonable(messages[already_logged:]),
            "input_messages_total": len(messages),
        }
        if turn == 1:
            attrs["system"] = req["system"]
            attrs["tools"] = req["tools"]
        with self.tracer.span("model_call", f"messages.create #{turn}", **attrs) as sp:
            t0 = time.perf_counter()
            response = await self.client.beta.messages.create(**req)
            sp.set(
                latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                response_id=getattr(response, "id", None),
                request_id=getattr(response, "_request_id", None),
                response_model=getattr(response, "model", None),
                stop_reason=response.stop_reason,
                usage=to_jsonable(response.usage),
                output=to_jsonable(response.content),
            )
            # Server tools (web search/fetch) run inside the model call; give each its own span too.
            self._trace_server_tools(response, sp.span_id)
        return response

    def _trace_server_tools(self, response, parent_id: str) -> None:
        results = {getattr(b, "tool_use_id", None): b for b in response.content
                   if b.type.endswith("_tool_result") and b.type != "tool_result"}
        for b in response.content:
            if b.type == "server_tool_use":
                res = results.get(b.id)
                with self.tracer.span("tool_call", b.name, parent_id=parent_id, server_side=True,
                                      tool_use_id=b.id, input=to_jsonable(b.input), writes=False) as sp:
                    sp.set(output=to_jsonable(res) if res is not None else None,
                           note="Executed by Anthropic during the model call; timing is included in the model_call span.")

    # ---- tool execution ---------------------------------------------------

    async def _run_tools(self, tool_uses: list, rationale: str, turn: int) -> list[dict]:
        parent = self.tracer.current_id
        reads = [b for b in tool_uses if not (b.name in self.tools and self.tools[b.name].writes)]
        writes = [b for b in tool_uses if b not in reads]
        results: dict[str, dict] = {}

        read_results = await asyncio.gather(*(self._run_one(b, rationale, parent, turn) for b in reads))
        results.update({b.id: r for b, r in zip(reads, read_results)})
        for b in writes:  # writes go one at a time, each through the approval gate
            results[b.id] = await self._run_one(b, rationale, parent, turn)
        return [results[b.id] for b in tool_uses]  # one user message, original order

    async def _run_one(self, block, rationale: str, parent: str | None, turn: int) -> dict:
        tool = self.tools.get(block.name)
        with self.tracer.span("tool_call", block.name, parent_id=parent, turn=turn, tool_use_id=block.id,
                              input=to_jsonable(block.input), writes=bool(tool and tool.writes),
                              source=tool.source if tool else "unknown") as sp:
            def done(content: str, is_error: bool = False, status: str = "ok") -> dict:
                sp.set(output=content, is_error=is_error, status=status)
                out = {"type": "tool_result", "tool_use_id": block.id, "content": content}
                if is_error:
                    out["is_error"] = True
                return out

            if tool is None:
                return done(f"Unknown tool: {block.name}", True, "error")
            try:
                tool.validate(block.input)
            except ToolError as e:
                return done(f"Invalid input: {e}", True, "error")

            if tool.writes:
                with self.tracer.span("approval", f"approve {block.name}", parent_id=sp.span_id,
                                      tool=block.name, input=to_jsonable(block.input),
                                      rationale=rationale) as ap:
                    decision = await self.approver.decide(block.name, block.input, rationale)
                    ap.set(approved=decision.approved, reason=decision.reason, by=decision.by,
                           status="approved" if decision.approved else "declined")
                sp.set(approved=decision.approved)
                if not decision.approved:
                    return done(f"DECLINED by {decision.by}: {decision.reason}. "
                                "The action was not performed. Do not retry it unchanged.",
                                False, "declined")

            try:
                content = await tool.handler(block.input)
                return done(content if isinstance(content, str) else json.dumps(content))
            except ToolError as e:
                return done(f"Error: {e}", True, "error")
            except Exception as e:  # unexpected: still report to Claude rather than crash the run
                return done(f"Error: {type(e).__name__}: {e}", True, "error")


def _text(response) -> str:
    return "\n".join(b.text for b in response.content if b.type == "text").strip()


def _rationale(response) -> str:
    """What the model said (or summarized of its thinking) just before asking for tools."""
    parts = []
    for b in response.content:
        if b.type == "text" and b.text.strip():
            parts.append(b.text.strip())
        elif b.type == "thinking" and getattr(b, "thinking", "").strip():
            parts.append(b.thinking.strip())
    return parts[-1] if parts else ""
