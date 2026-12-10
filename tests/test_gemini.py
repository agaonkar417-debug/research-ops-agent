"""Gemini backend: request/response translation, checked against a fake genai client (no network)."""

from google.genai import types

from opsagent.agent import Agent
from opsagent.approval import AutoApprover
from opsagent.gemini_client import GeminiClient
from opsagent.tools import file_tools
from opsagent.tracing import Tracer


def _resp(parts, finish="STOP"):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts), finish_reason=finish)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=100, candidates_token_count=20),
    )


async def test_gemini_tool_loop(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    client = GeminiClient()
    calls = []
    replies = [
        _resp([types.Part(text="Writing it.", thought_signature=b"sig1"),
               types.Part(function_call=types.FunctionCall(name="write_file", args={"path": "a.md", "content": "hi"}))]),
        _resp([types.Part(text="Done.")]),
    ]

    async def fake_generate(*, model, contents, config):
        calls.append({"model": model, "contents": list(contents), "config": config})
        return replies[len(calls) - 1]

    monkeypatch.setattr(client._genai.aio.models, "generate_content", fake_generate)
    agent = Agent(client, file_tools(tmp_path / "ws"), AutoApprover(), Tracer(tmp_path / "t"),
                  model="gemini-3.5-flash-lite", web_tools=False, server_fallbacks=False)
    res = await agent.run("write a.md")

    assert res.final_text == "Done." and res.stop_reason == "end_turn"
    assert (tmp_path / "ws/a.md").read_text() == "hi"
    first, second = calls
    names = [d.name for d in first["config"].tools[0].function_declarations]
    assert names == ["write_file", "read_file", "list_files"]
    assert first["config"].system_instruction.startswith("You are a research and operations agent")
    model_turn, tool_turn = second["contents"][1], second["contents"][2]
    assert model_turn.role == "model" and model_turn.parts[0].thought_signature == b"sig1"  # replayed as-is
    fr = tool_turn.parts[0].function_response
    assert fr.name == "write_file" and "written" in fr.response["result"]
    assert fr.id == model_turn.parts[1].function_call.id
    assert res.usage["input_tokens"] == 200


async def test_gemini_stop_reasons(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    client = GeminiClient()

    async def fake(*, model, contents, config):
        return _resp([types.Part(text="cut")], finish="MAX_TOKENS")

    monkeypatch.setattr(client._genai.aio.models, "generate_content", fake)
    msg = await client.beta.messages.create(model="m", max_tokens=10, messages=[{"role": "user", "content": "x"}], tools=[])
    assert msg.stop_reason == "max_tokens"
