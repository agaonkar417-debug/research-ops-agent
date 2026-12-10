"""A scripted stand-in for the Anthropic client, for offline demos and tests.

It replays a fixed list of assistant turns as real SDK ``BetaMessage`` objects,
so the agent loop, approval gate, MCP server, tools and tracer all run exactly
as they would against the API. Only the model's decisions are canned.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from anthropic.types.beta import BetaMessage


def _block(spec: dict) -> dict:
    if "tool" in spec:
        return {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:20],
                "name": spec["tool"], "input": spec.get("input", {})}
    if "thinking" in spec:
        return {"type": "thinking", "thinking": spec["thinking"], "signature": "mock"}
    return {"type": "text", "text": spec["text"]}


class _Messages:
    def __init__(self, turns: list[list[dict]], latency: float):
        self.turns = list(turns)
        self.latency = latency
        self.requests: list[dict] = []

    async def create(self, **req: Any) -> BetaMessage:
        self.requests.append({**req, "messages": list(req.get("messages", []))})  # snapshot
        if not self.turns:
            raise RuntimeError("mock script exhausted")
        await asyncio.sleep(self.latency)
        blocks = [_block(s) for s in self.turns.pop(0)]
        stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
        prompt_chars = len(json.dumps(req.get("messages", []), default=str))
        return BetaMessage.model_validate({
            "id": "msg_mock_" + uuid.uuid4().hex[:12], "type": "message", "role": "assistant",
            "model": req["model"] + " (mock)", "content": blocks, "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 1200 + prompt_chars // 4, "output_tokens": 40 + len(json.dumps(blocks)) // 4,
                      "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
        })


class _Beta:
    def __init__(self, messages: _Messages):
        self.messages = messages


class MockClient:
    def __init__(self, turns: list[list[dict]], latency: float = 0.05):
        self.beta = _Beta(_Messages(turns, latency))

    @classmethod
    def from_file(cls, path: str | Path, latency: float = 0.05) -> "MockClient":
        return cls(json.loads(Path(path).read_text())["turns"], latency)
