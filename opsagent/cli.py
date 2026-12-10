"""Command line entry point.

    opsagent run "compare 5 CRM tools for a 10-person startup"
    opsagent run "triage the open issues in owner/repo" --dry-run
    opsagent traces                      # list runs
    opsagent trace <run_id> [--html]     # show one run
    opsagent web                         # web UI (see opsagent/web.py)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from .agent import DEFAULT_MODEL
from .approval import AutoApprover, CLIApprover, DenyAllApprover
from .runner import RunConfig, run_goal
from .tracing import Tracer, load_trace
from .viewer import render_html, summarize


async def _run(args: argparse.Namespace) -> int:
    tracer = Tracer(args.trace_dir)
    approver = AutoApprover() if args.yes else DenyAllApprover() if args.dry_run else CLIApprover()
    cfg = RunConfig(provider=args.provider, model=args.model, effort=args.effort, max_turns=args.max_turns,
                    workspace=args.workspace, notebook=args.notebook, web_tools=not args.no_web,
                    server_fallbacks=not args.no_fallbacks, mock_script=args.mock)
    result = await run_goal(
        args.goal, cfg, approver, tracer,
        on_start=lambda n: print(f"Run {tracer.run_id}: {n} tools, {cfg.provider} model {cfg.model}",
                                 file=sys.stderr))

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


def load_dotenv(path: str = ".env") -> None:
    """Load KEY=VALUE lines from ./.env into the environment (never overriding what is already set)."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(prog="opsagent", description="Goal-driven research / ops agent")
    ap.add_argument("--trace-dir", default=os.environ.get("OPSAGENT_TRACE_DIR", "traces"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Run the agent on a goal")
    r.add_argument("goal")
    r.add_argument("--provider", default=os.environ.get("OPSAGENT_PROVIDER", "auto"),
                   choices=["auto", "anthropic", "gemini"],
                   help="auto: Claude if ANTHROPIC_API_KEY is set, else Gemini if GEMINI_API_KEY is set")
    r.add_argument("--model", default=os.environ.get("OPSAGENT_MODEL"),
                   help=f"default: {DEFAULT_MODEL} (anthropic) or gemini-3.5-flash-lite (gemini)")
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

    w = sub.add_parser("web", help="Serve the web UI")
    w.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    w.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))

    args = ap.parse_args(argv)
    if args.cmd == "web":
        import uvicorn
        from .web import create_app
        uvicorn.run(create_app(), host=args.host, port=args.port)
        return 0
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
