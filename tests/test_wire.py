"""Run the agent through the real Anthropic SDK against a local stub server,
to check what goes over the wire (headers, body, replayed assistant content)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from anthropic import AsyncAnthropic

from opsagent.agent import Agent
from opsagent.approval import AutoApprover
from opsagent.tools import file_tools
from opsagent.tracing import Tracer, load_trace

REPLIES = [
    {"content": [
        {"type": "thinking", "thinking": "summary of reasoning", "signature": "sig"},
        {"type": "text", "text": "Writing the file."},
        {"type": "tool_use", "id": "toolu_1", "name": "write_file", "input": {"path": "r.md", "content": "# hi"}}],
     "stop_reason": "tool_use"},
    {"content": [{"type": "text", "text": "Done: wrote r.md"}], "stop_reason": "end_turn"},
]


def _server(captured):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            captured.append({"path": self.path, "headers": dict(self.headers), "body": body})
            r = REPLIES[len(captured) - 1]
            out = json.dumps({"id": f"msg_{len(captured)}", "type": "message", "role": "assistant",
                              "model": body["model"], "stop_sequence": None,
                              "usage": {"input_tokens": 10, "output_tokens": 5}, **r}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("request-id", f"req_{len(captured)}")
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def test_request_shape_over_the_wire(tmp_path):
    captured = []
    srv = _server(captured)
    try:
        client = AsyncAnthropic(api_key="test", base_url=f"http://127.0.0.1:{srv.server_port}", max_retries=0)
        agent = Agent(client, file_tools(tmp_path / "ws"), AutoApprover(), Tracer(tmp_path / "t"))
        res = await agent.run("write a file")
    finally:
        srv.shutdown()

    assert res.final_text == "Done: wrote r.md"
    assert (tmp_path / "ws/r.md").read_text() == "# hi"
    first, second = captured
    assert first["path"].startswith("/v1/messages")
    assert "server-side-fallback-2026-07-01" in first["headers"].get("anthropic-beta", "")
    b = first["body"]
    assert b["model"] == "claude-opus-5-5" and b["fallbacks"] == "default"
    assert b["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert b["output_config"] == {"effort": "high"}
    assert {t.get("type") for t in b["tools"]} >= {"web_search_20260318", "web_fetch_20260318"}
    # the assistant turn (thinking block included, unchanged) is replayed, then the tool result
    msgs = second["body"]["messages"]
    assert msgs[1]["role"] == "assistant" and msgs[1]["content"][0]["type"] == "thinking"
    assert msgs[1]["content"][0]["signature"] == "sig"
    assert msgs[2]["content"][0]["type"] == "tool_result" and msgs[2]["content"][0]["tool_use_id"] == "toolu_1"
    spans = load_trace(res.trace_path)
    assert next(s for s in spans if s["kind"] == "model_call")["attrs"]["request_id"] == "req_1"
