"""Command line entry point.

    opsagent run "compare 5 CRM tools for a 10-person startup"
    opsagent run "triage the open issues in owner/repo" --dry-run
    opsagent traces                      # list runs
    opsagent trace <run_id> [--html]     # show one run
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from .agent import DEFAULT_MODEL, Agent
from .approval import AutoApprover, CLIApprover, DenyAllApprover
from .mcp_bridge import MCPBridge, notebook_server_config
from .tools import file_tools, github_tools
from .tracing import Tracer, load_trace
from .viewer import render_html, summarize


async def _run(args: argparse.Namespace) -> int:
    tracer = Tracer(args.trace_dir)
    if args.mock:
        from .mock_client import MockClient
        client = MockClient.from_file(args.mock)
    else:
        from anthropic import AsyncAnthropic
        client = AsyncAnthropic()  # API key, auth token or `ant auth login` profile

    approver = AutoApprover() if args.yes else DenyAllApprover() if args.dry_run else CLIApprover()

    async with MCPBridge([notebook_server_config(args.notebook)]) as mcp:
        tools = github_tools() + file_tools(args.workspace) + await mcp.tools()
        agent = Agent(client, tools, approver, tracer, model=args.model, effort=args.effort,
                      max_turns=args.max_turns, web_tools=not args.no_web,
                      server_fallbacks=not args.no_fallbacks)
        print(f"Run {tracer.run_id}: {len(tools) + (0 if args.no_web else 2)} tools, model {args.model}",
              file=sys.stderr)
        result = await agent.run(args.goal)

    print("\n" + result.final_text)
    html_path = render_html(result.trace_path)
    print(f"\n[{result.stop_reason} after {result.turns} turns] trace: {result.trace_path}  view: {html_path}",
          file=sys.stderr)
    return 0 if result.stop_reason == "end_turn" else 1


def _find_trace(trace_dir: str, run_id: str) -> Path:
    p = Path(run_id)
    if p.is_file():
        return p
    matches = sorted(Path(trace_dir).glob(f"{run_id}*.jsonl"))
    if not matches:
        sys.exit(f"No trace matching {run_id!r} in {trace_dir}/")
    return matches[-1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="opsagent", description="Goal-driven research / ops agent")
    ap.add_argument("--trace-dir", default=os.environ.get("OPSAGENT_TRACE_DIR", "traces"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Run the agent on a goal")
    r.add_argument("goal")
    r.add_argument("--model", default=os.environ.get("OPSAGENT_MODEL", DEFAULT_MODEL))
    r.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    r.add_argument("--max-turns", type=int, default=40)
    r.add_argument("--workspace", default="workspace", help="Directory the file tools may write to")
    r.add_argument("--notebook", default="notebook.db", help="SQLite file for the notebook MCP server")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--yes", action="store_true", help="Approve every write without asking (sandboxes only)")
    g.add_argument("--dry-run", action="store_true", help="Decline every write; the agent reports what it would do")
    r.add_argument("--no-web", action="store_true", help="Leave out web_search / web_fetch")
    r.add_argument("--no-fallbacks", action="store_true", help="Leave out server-side refusal fallbacks")
    r.add_argument("--mock", metavar="SCRIPT.json", help="Replay a scripted model (offline demo, no API key)")

    sub.add_parser("traces", help="List recorded runs")
    t = sub.add_parser("trace", help="Show one run")
    t.add_argument("run_id")
    t.add_argument("--html", action="store_true", help="Also write an HTML view next to the trace")

    args = ap.parse_args(argv)
    if args.cmd == "run":
        return asyncio.run(_run(args))
    if args.cmd == "traces":
        for p in sorted(Path(args.trace_dir).glob("*.jsonl")):
            run = next((s for s in load_trace(p) if s["kind"] == "run"), {"attrs": {}})
            print(f"{p.stem}  [{run.get('status')}]  {str(run['attrs'].get('goal', ''))[:80]}")
        return 0
    if args.cmd == "trace":
        path = _find_trace(args.trace_dir, args.run_id)
        print(summarize(path))
        if args.html:
            print(f"\nHTML: {render_html(path)}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
