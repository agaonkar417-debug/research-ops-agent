import json
import shutil
from pathlib import Path

import pytest

from opsagent.agent import Agent
from opsagent.approval import AutoApprover, DenyAllApprover, Decision
from opsagent.mcp_bridge import MCPBridge, notebook_server_config
from opsagent.mock_client import MockClient
from opsagent.tools import file_tools, github_tools
from opsagent.tools.base import ToolError
from opsagent.tracing import Tracer, load_trace
from opsagent.viewer import render_html, summarize

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fixture_repo(tmp_path, monkeypatch):
    p = tmp_path / "issues.json"
    shutil.copy(ROOT / "examples/demo_issues.json", p)
    monkeypatch.setenv("OPSAGENT_GITHUB_FIXTURE", str(p))
    return p


class ScriptedApprover:
    def __init__(self, answers):
        self.answers = list(answers)
        self.asked = []

    async def decide(self, tool_name, args, rationale):
        self.asked.append((tool_name, args, rationale))
        ok = self.answers.pop(0)
        return Decision(ok, "" if ok else "not now")


async def _agent(tmp_path, turns, approver):
    tracer = Tracer(tmp_path / "traces")
    bridge = MCPBridge([notebook_server_config(str(tmp_path / "nb.db"))])
    await bridge.__aenter__()
    tools = github_tools() + file_tools(tmp_path / "ws") + await bridge.tools()
    client = MockClient(turns, latency=0)
    return Agent(client, tools, approver, tracer, web_tools=False), client, bridge


async def test_declined_write_is_not_executed(tmp_path, fixture_repo):
    turns = [
        [{"text": "label it"}, {"tool": "github_add_labels", "input": {"repo": "acme/widgets", "number": 102, "labels": ["x"]}}],
        [{"text": "done"}],
    ]
    approver = ScriptedApprover([False])
    agent, client, bridge = await _agent(tmp_path, turns, approver)
    try:
        res = await agent.run("label 102")
    finally:
        await bridge.__aexit__(None, None, None)
    assert res.stop_reason == "end_turn"
    assert approver.asked[0][0] == "github_add_labels" and approver.asked[0][2] == "label it"
    issue = next(i for i in json.loads(fixture_repo.read_text())["acme/widgets"] if i["number"] == 102)
    assert issue["labels"] == []  # unchanged
    tool_result = client.beta.messages.requests[1]["messages"][-1]["content"][0]
    assert tool_result["content"].startswith("DECLINED")
    spans = load_trace(res.trace_path)
    assert [s["kind"] for s in spans].count("approval") == 1
    assert any(s["kind"] == "approval" and s["status"] == "declined" for s in spans)


async def test_reads_skip_approval_and_writes_apply(tmp_path, fixture_repo):
    turns = [
        [{"tool": "github_list_issues", "input": {"repo": "acme/widgets"}},
         {"tool": "notebook__add_finding", "input": {"project": "p", "entity": "#1", "attribute": "a", "value": "v"}},
         {"tool": "notebook__compare_entities", "input": {"project": "p"}}],
        [{"text": "done"}],
    ]
    approver = ScriptedApprover([True])
    agent, client, bridge = await _agent(tmp_path, turns, approver)
    try:
        res = await agent.run("go")
    finally:
        await bridge.__aexit__(None, None, None)
    assert [a[0] for a in approver.asked] == ["notebook__add_finding"]
    results = client.beta.messages.requests[1]["messages"][-1]["content"]
    assert len(results) == 3  # all results in one user message, original order
    assert isinstance(json.loads(results[0]["content"]), list)
    assert json.loads(results[1]["content"])["status"] == "saved"
    # reads in a batch ran before the write, so the compare result was computed without it
    spans = load_trace(res.trace_path)
    assert {s["kind"] for s in spans} == {"run", "model_call", "tool_call", "approval"}
    model_spans = [s for s in spans if s["kind"] == "model_call"]
    assert model_spans[0]["attrs"]["request"]["fallbacks"] == "default"
    assert "duration_ms" in model_spans[0] and model_spans[0]["attrs"]["usage"]["input_tokens"] > 0
    assert "Final answer" in summarize(res.trace_path)
    assert render_html(res.trace_path).read_text().startswith("<!DOCTYPE html>")


async def test_bad_input_and_unknown_tool_are_errors(tmp_path, fixture_repo):
    turns = [
        [{"tool": "github_get_issue", "input": {"repo": "acme/widgets"}}, {"tool": "nope", "input": {}}],
        [{"text": "ok"}],
    ]
    agent, client, bridge = await _agent(tmp_path, turns, DenyAllApprover())
    try:
        await agent.run("x")
    finally:
        await bridge.__aexit__(None, None, None)
    results = client.beta.messages.requests[1]["messages"][-1]["content"]
    assert all(r.get("is_error") for r in results)


async def test_file_tools_stay_in_workspace(tmp_path):
    tools = {t.name: t for t in file_tools(tmp_path / "ws")}
    with pytest.raises(ToolError):
        await tools["write_file"].handler({"path": "../escape.txt", "content": "x"})
    await tools["write_file"].handler({"path": "a/b.md", "content": "hi"})
    assert (tmp_path / "ws/a/b.md").read_text() == "hi"


async def test_mcp_annotations_decide_writes(tmp_path):
    async with MCPBridge([notebook_server_config(str(tmp_path / "nb.db"))]) as b:
        writes = {t.name: t.writes for t in await b.tools()}
    assert writes == {"notebook__add_finding": True, "notebook__search_findings": False,
                      "notebook__list_projects": False, "notebook__compare_entities": False,
                      "notebook__delete_finding": True}


async def test_fetch_url_refuses_private_addresses():
    from opsagent.tools import web_tools_local
    fetch = web_tools_local()[0]
    for url in ("http://127.0.0.1:8000/", "http://169.254.169.254/latest/meta-data", "file:///etc/passwd"):
        with pytest.raises(ToolError):
            await fetch.handler({"url": url})
