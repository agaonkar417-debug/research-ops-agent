"""Gemini backend behind the same interface the agent uses for Claude.

``GeminiClient().beta.messages.create(**request)`` takes the agent's
Messages-API-shaped request, calls the Gemini API with function calling, and
returns an Anthropic SDK ``BetaMessage``. That keeps one agent loop, one approval
gate and one trace format for both providers.

Key: ``GEMINI_API_KEY`` (or ``GOOGLE_API_KEY``), free from Google AI Studio.
Default model: ``gemini-3.5-flash-lite`` (on the free tier at the time of writing);
override with ``--model`` or ``OPSAGENT_MODEL``.

Differences from the Claude backend: no Anthropic server tools (web search and
web fetch), so the agent gets the local ``fetch_url`` tool instead; Claude-only
request fields (thinking, effort, fallbacks, cache_control) are ignored.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from typing import Any

from anthropic.types.beta import BetaMessage

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class _Messages:
    def __init__(self, client: "GeminiClient"):
        self._c = client

    async def create(self, **req: Any) -> BetaMessage:
        return await self._c._create(req)


class _Beta:
    def __init__(self, client: "GeminiClient"):
        self.messages = _Messages(client)


class GeminiClient:
    def __init__(self, api_key: str | None = None, max_retries: int = 6):
        from google import genai  # imported lazily: only needed for this provider

        key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise RuntimeError("Set GEMINI_API_KEY (free from https://aistudio.google.com/apikey).")
        self._genai = genai.Client(api_key=key)
        self.max_retries = max_retries
        self.beta = _Beta(self)
        self._raw: dict[int, Any] = {}  # id(assistant content list) -> Gemini Content, replayed as-is
        self._names: dict[str, str] = {}  # tool_use_id -> function name

    # ---- request translation ---------------------------------------------

    def _config(self, req: dict):
        from google.genai import types

        decls = [types.FunctionDeclaration(name=t["name"], description=t.get("description", ""),
                                           parameters_json_schema=t["input_schema"])
                 for t in req.get("tools", []) if "input_schema" in t]
        return types.GenerateContentConfig(
            system_instruction=req.get("system"),
            max_output_tokens=req.get("max_tokens"),
            tools=[types.Tool(function_declarations=decls)] if decls else None,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    def _contents(self, messages: list[dict]) -> list:
        from google.genai import types

        out = []
        for m in messages:
            content = m["content"]
            if m["role"] == "assistant":
                raw = self._raw.get(id(content))
                if raw is None:  # not produced by this client (e.g. a resumed run): rebuild it
                    parts = []
                    for b in content:
                        d = b.model_dump() if hasattr(b, "model_dump") else b
                        if d["type"] == "text":
                            parts.append(types.Part(text=d["text"]))
                        elif d["type"] == "tool_use":
                            parts.append(types.Part(function_call=types.FunctionCall(
                                id=d["id"], name=d["name"], args=d["input"])))
                    raw = types.Content(role="model", parts=parts)
                out.append(raw)
                continue
            if isinstance(content, str):
                out.append(types.Content(role="user", parts=[types.Part(text=content)]))
                continue
            parts = []
            for b in content:
                if b.get("type") == "tool_result":
                    text = b["content"] if isinstance(b["content"], str) else json.dumps(b["content"])
                    key = "error" if b.get("is_error") else "result"
                    parts.append(types.Part(function_response=types.FunctionResponse(
                        id=b["tool_use_id"], name=self._names.get(b["tool_use_id"], "unknown"),
                        response={key: text})))
                elif b.get("type") == "text":
                    parts.append(types.Part(text=b["text"]))
            out.append(types.Content(role="user", parts=parts))
        return out

    # ---- call + response translation --------------------------------------

    async def _create(self, req: dict) -> BetaMessage:
        from google.genai import errors

        model = req["model"]
        contents = self._contents(req["messages"])
        config = self._config(req)
        for attempt in range(self.max_retries + 1):
            try:
                resp = await self._genai.aio.models.generate_content(model=model, contents=contents, config=config)
                break
            except errors.APIError as e:
                retryable = e.code in (429, 500, 502, 503, 504)
                if not retryable or attempt == self.max_retries:
                    raise
                # free-tier rate limits are per minute; honor the server's suggested delay when given
                m = re.search(r"retry in ([\d.]+)s|retryDelay['\"]?: ?['\"]?(\d+)", str(e))
                delay = float(next(g for g in m.groups() if g)) if m else min(60, 5 * 2 ** attempt)
                await asyncio.sleep(delay + 1)

        cand = (resp.candidates or [None])[0]
        parts = (cand.content.parts if cand and cand.content and cand.content.parts else []) or []
        blocks: list[dict] = []
        for p in parts:
            if p.function_call:
                fc = p.function_call
                tid = fc.id or "toolu_" + uuid.uuid4().hex[:20]
                fc.id = tid  # keep ids consistent with what we replay
                self._names[tid] = fc.name
                blocks.append({"type": "tool_use", "id": tid, "name": fc.name, "input": dict(fc.args or {})})
            elif p.text and p.thought:
                blocks.append({"type": "thinking", "thinking": p.text, "signature": ""})
            elif p.text:
                blocks.append({"type": "text", "text": p.text})

        finish = str(getattr(cand, "finish_reason", "") or "")
        if any(b["type"] == "tool_use" for b in blocks):
            stop = "tool_use"
        elif "MAX_TOKENS" in finish:
            stop = "max_tokens"
        elif any(k in finish for k in ("SAFETY", "PROHIBITED", "BLOCKLIST", "SPII", "RECITATION")):
            stop = "refusal"
        else:
            stop = "end_turn"
        if not blocks:
            blocks.append({"type": "text", "text": f"(Gemini returned no content; finish_reason={finish or 'none'})"})

        u = resp.usage_metadata
        msg = BetaMessage.model_validate({
            "id": getattr(resp, "response_id", None) or "gemini_" + uuid.uuid4().hex[:12],
            "type": "message", "role": "assistant", "model": getattr(resp, "model_version", None) or model,
            "content": blocks, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": (u.prompt_token_count or 0) if u else 0,
                      "output_tokens": ((u.candidates_token_count or 0) + (u.thoughts_token_count or 0)) if u else 0,
                      "cache_read_input_tokens": (u.cached_content_token_count or 0) if u else 0,
                      "cache_creation_input_tokens": 0},
        })
        if cand and cand.content:
            self._raw[id(msg.content)] = cand.content  # replay with thought signatures intact
        return msg
