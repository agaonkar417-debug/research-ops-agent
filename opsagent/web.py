"""Web UI: start runs, approve or decline writes in the browser, watch the trace live.

    OPSAGENT_WEB_PASSWORD=... opsagent web --host 0.0.0.0 --port 8000

Every page needs the password above: sign in on /login (a session cookie), or
send it as HTTP Basic auth (any user name), e.g. for scripts. The app
refuses to start without a password unless OPSAGENT_WEB_INSECURE=1, because a
run can spend API credit and write to GitHub. State-changing requests must come
from the app's own JavaScript (custom header + same-origin check), which blocks
cross-site form posts that would otherwise reuse the browser's saved login.

Settings (env): OPSAGENT_DATA_DIR (traces, workspace, notebook; default ./data),
OPSAGENT_MAX_RUNS (concurrent runs, default 2), OPSAGENT_APPROVAL_TIMEOUT_S
(a write nobody answers is declined after this long, default 1800),
OPSAGENT_MOCK_SCRIPT (scripted model for demos).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from .approval import Decision
from .runner import RunConfig, pick_provider, run_goal
from .tracing import Tracer, load_trace
from .viewer import render_html
from .web_ui import index_html, login_html, run_html

EFFORTS = ["low", "medium", "high", "xhigh", "max"]


@dataclass
class Pending:
    id: str
    tool: str
    args: dict
    rationale: str
    asked_at: str
    future: asyncio.Future


@dataclass
class RunState:
    id: str
    goal: str
    effort: str
    created_at: str
    status: str = "queued"  # queued, running, waiting_approval, done, error
    final_text: str = ""
    stop_reason: str = ""
    error: str = ""
    trace_path: str = ""
    pending: dict[str, Pending] = field(default_factory=dict)
    decisions: list[dict] = field(default_factory=list)
    always: set[str] = field(default_factory=set)  # tools approved for the rest of this run

    def public(self) -> dict:
        spans = load_trace(self.trace_path) if self.trace_path and Path(self.trace_path).exists() else []
        return {"id": self.id, "goal": self.goal, "effort": self.effort, "status": self.status,
                "created_at": self.created_at, "final_text": self.final_text,
                "stop_reason": self.stop_reason, "error": self.error, "decisions": self.decisions, "always": sorted(self.always),
                "pending": [{"id": p.id, "tool": p.tool, "args": p.args, "rationale": p.rationale,
                             "asked_at": p.asked_at} for p in self.pending.values()],
                "steps": [_step(s) for s in spans if s["kind"] in ("model_call", "tool_call")]}


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + f"… [{len(text) - n} more chars in the full trace]"


def _step(s: dict) -> dict:
    """One trace span, trimmed for the live run page."""
    a = s.get("attrs", {})
    step = {"kind": s["kind"], "name": s["name"], "status": s.get("status"), "duration_ms": s.get("duration_ms")}
    if s["kind"] == "model_call":
        blocks = a.get("output") or []
        text = next((b.get("text") for b in blocks if b.get("type") == "text" and b.get("text")), "")
        thought = next((b.get("thinking") for b in blocks if b.get("type") == "thinking" and b.get("thinking")), "")
        calls = [b.get("name") for b in blocks if b.get("type") in ("tool_use", "server_tool_use")]
        step["summary"] = _clip((text or thought or "").strip(), 600)
        if not step["summary"] and calls:
            step["summary"] = "Calls " + ", ".join(calls)
        return step
    out = a.get("output")
    step.update(input=a.get("input"), writes=bool(a.get("writes")), server_side=bool(a.get("server_side")),
                approved=a.get("approved"),
                output=_clip(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False), 4000) if out is not None else None)
    return step


class WebApprover:
    """Parks each write until someone answers in the browser (or the timeout declines it)."""

    def __init__(self, run: RunState, timeout_s: float):
        self.run = run
        self.timeout_s = timeout_s

    async def decide(self, tool_name: str, args: dict, rationale: str) -> Decision:
        if tool_name in self.run.always:
            self.run.decisions.append({"tool": tool_name, "approved": True, "reason": "approved for all calls this run",
                                       "by": "web user (standing)", "at": _now()})
            return Decision(True, "approved earlier for all calls of this tool in this run", by="web user (standing)")
        p = Pending(uuid.uuid4().hex[:10], tool_name, args, rationale, _now(),
                    asyncio.get_running_loop().create_future())
        self.run.pending[p.id] = p
        self.run.status = "waiting_approval"
        try:
            decision = await asyncio.wait_for(p.future, self.timeout_s)
        except asyncio.TimeoutError:
            decision = Decision(False, f"no answer within {int(self.timeout_s)}s", by="timeout")
        finally:
            self.run.pending.pop(p.id, None)
            if not self.run.pending:
                self.run.status = "running"
        self.run.decisions.append({"tool": tool_name, "approved": decision.approved,
                                   "reason": decision.reason, "by": decision.by, "at": _now()})
        return decision


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_app() -> FastAPI:
    password = os.environ.get("OPSAGENT_WEB_PASSWORD", "")
    if not password and os.environ.get("OPSAGENT_WEB_INSECURE") != "1":
        raise RuntimeError("Set OPSAGENT_WEB_PASSWORD (or OPSAGENT_WEB_INSECURE=1 for local testing only).")
    data = Path(os.environ.get("OPSAGENT_DATA_DIR", "data")).resolve()
    (data / "traces").mkdir(parents=True, exist_ok=True)
    workspace = data / "workspace"
    max_runs = int(os.environ.get("OPSAGENT_MAX_RUNS", "2"))
    approval_timeout = float(os.environ.get("OPSAGENT_APPROVAL_TIMEOUT_S", "1800"))
    mock = os.environ.get("OPSAGENT_MOCK_SCRIPT") or None
    provider_label = _provider_label()

    app = FastAPI(title="research-ops-agent", docs_url=None, redoc_url=None, openapi_url=None)
    runs: dict[str, RunState] = {}
    tasks: set[asyncio.Task] = set()
    slots = asyncio.Semaphore(max_runs)
    basic = HTTPBasic(realm="research-ops-agent", auto_error=False)
    session_key = hashlib.sha256(b"opsagent-session:" + password.encode()).digest()
    cookie = "opsagent_session"

    def _token(expires: int) -> str:
        return f"{expires}.{hmac.new(session_key, str(expires).encode(), hashlib.sha256).hexdigest()}"

    def _cookie_ok(value: str | None) -> bool:
        try:
            exp, _ = (value or "").split(".", 1)
            return int(exp) > time.time() and hmac.compare_digest(_token(int(exp)), value)
        except ValueError:
            return False

    def _pw_ok(given: str) -> bool:
        return secrets.compare_digest(given.encode(), password.encode())

    def auth(request: Request, creds: HTTPBasicCredentials | None = Depends(basic)) -> None:
        if not password:  # OPSAGENT_WEB_INSECURE=1
            return
        if _cookie_ok(request.cookies.get(cookie)) or (creds and _pw_ok(creds.password)):
            return
        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            raise HTTPException(303, headers={"Location": "/login?next=" + request.url.path})
        raise HTTPException(401, "Not signed in")

    def same_origin(request: Request) -> None:
        if request.headers.get("x-opsagent") != "1":
            raise HTTPException(403, "Missing X-OpsAgent header")
        origin = request.headers.get("origin")
        if origin and origin.split("://", 1)[-1] != request.headers.get("host"):
            raise HTTPException(403, "Cross-origin request refused")

    def get_run(run_id: str) -> RunState:
        if run_id not in runs:
            raise HTTPException(404, "No such run")
        return runs[run_id]

    async def execute(run: RunState, cfg: RunConfig) -> None:
        async with slots:
            run.status = "running"
            tracer = Tracer(data / "traces", run_id=run.id)
            run.trace_path = str(tracer.path)
            try:
                result = await run_goal(run.goal, cfg, WebApprover(run, approval_timeout), tracer)
                run.final_text, run.stop_reason, run.status = result.final_text, result.stop_reason, "done"
            except Exception as e:  # surfaced in the UI; the trace has the details
                run.status, run.error = "error", f"{type(e).__name__}: {e}"
            finally:
                for p in list(run.pending.values()):
                    if not p.future.done():
                        p.future.cancel()

    # ---- pages ------------------------------------------------------------

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(next: str = "/"):
        dest = next if next.startswith("/") and not next.startswith("//") else "/"
        return HTMLResponse(login_html(dest))

    @app.post("/api/login", dependencies=[Depends(same_origin)])
    async def login(request: Request):
        body = await request.json()
        if not password or not _pw_ok(str(body.get("password", ""))):
            await asyncio.sleep(1.0)  # slow down guessing
            raise HTTPException(401, "Wrong password")
        exp = int(time.time()) + 7 * 24 * 3600
        resp = JSONResponse({"ok": True})
        https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        resp.set_cookie(cookie, _token(exp), max_age=7 * 24 * 3600, httponly=True, secure=https, samesite="strict")
        return resp

    @app.post("/api/logout", dependencies=[Depends(same_origin)])
    async def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(cookie)
        return resp

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
    async def index():
        return HTMLResponse(index_html(bool(mock), provider_label, web_search=not provider_label.startswith("gemini")))

    @app.get("/runs/{run_id}", response_class=HTMLResponse, dependencies=[Depends(auth)])
    async def run_page(run_id: str):
        return HTMLResponse(run_html(get_run(run_id).id))

    @app.get("/traces/{run_id}", response_class=HTMLResponse, dependencies=[Depends(auth)])
    async def trace_page(run_id: str):
        path = (data / "traces" / f"{Path(run_id).name}.jsonl")
        if not path.exists():
            raise HTTPException(404, "No such trace")
        return HTMLResponse(render_html(path).read_text(encoding="utf-8"))

    @app.get("/files/{rel:path}", dependencies=[Depends(auth)])
    async def workspace_file(rel: str):
        p = (workspace / rel).resolve()
        if workspace.resolve() not in p.parents or not p.is_file():
            raise HTTPException(404, "No such file")
        return FileResponse(p)

    # ---- JSON API ---------------------------------------------------------

    @app.get("/api/runs", dependencies=[Depends(auth)])
    async def list_runs():
        live = [{"id": r.id, "goal": r.goal, "status": r.status, "created_at": r.created_at, "live": True}
                for r in runs.values()]
        past = sorted((p for p in (data / "traces").glob("*.jsonl") if p.stem not in runs), reverse=True)[:30]
        items = live + [t for t in (_trace_summary(p) for p in past) if t]
        return sorted(items, key=lambda r: r["created_at"], reverse=True)

    @app.get("/api/files", dependencies=[Depends(auth)])
    async def list_files():
        if not workspace.exists():
            return []
        files = [p for p in workspace.rglob("*") if p.is_file()]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return [p.relative_to(workspace).as_posix() for p in files[:100]]

    @app.post("/api/runs", dependencies=[Depends(auth), Depends(same_origin)])
    async def start_run(request: Request):
        body = await request.json()
        goal = str(body.get("goal", "")).strip()
        effort = body.get("effort", "high")
        if not goal or len(goal) > 4000:
            raise HTTPException(400, "Goal must be 1 to 4000 characters")
        if effort not in EFFORTS:
            raise HTTPException(400, "Bad effort")
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        run = RunState(run_id, goal, effort, _now())
        runs[run_id] = run
        cfg = RunConfig(effort=effort, workspace=str(workspace), notebook=str(data / "notebook.db"),
                        web_tools=bool(body.get("web", True)), mock_script=mock)
        task = asyncio.create_task(execute(run, cfg))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return {"id": run_id}

    @app.get("/api/runs/{run_id}", dependencies=[Depends(auth)])
    async def run_status(run_id: str):
        return JSONResponse(get_run(run_id).public())

    @app.post("/api/runs/{run_id}/approvals/{approval_id}", dependencies=[Depends(auth), Depends(same_origin)])
    async def answer(run_id: str, approval_id: str, request: Request):
        run = get_run(run_id)
        p = run.pending.get(approval_id)
        if p is None or p.future.done():
            raise HTTPException(409, "Already answered or no longer pending")
        body = await request.json()
        ok = bool(body.get("approved"))
        reason = str(body.get("reason", ""))[:1000]
        if ok and body.get("always"):  # approve this tool for the rest of the run, including calls already waiting
            run.always.add(p.tool)
            for other in list(run.pending.values()):
                if other is not p and other.tool == p.tool and not other.future.done():
                    other.future.set_result(Decision(True, "approved for all calls of this tool in this run",
                                                     by="web user (standing)"))
        p.future.set_result(Decision(ok, reason if reason else ("" if ok else "declined in the web UI"), by="web user"))
        return {"ok": True}

    return app


def _provider_label() -> str:
    model = os.environ.get("OPSAGENT_MODEL")
    try:
        provider = pick_provider(os.environ.get("OPSAGENT_PROVIDER", "auto"))
    except Exception:
        return model or "no API key set"
    if provider == "gemini":
        from .gemini_client import DEFAULT_GEMINI_MODEL
        return model or DEFAULT_GEMINI_MODEL
    from .agent import DEFAULT_MODEL
    return model or DEFAULT_MODEL


_summaries: dict[tuple[str, float], dict | None] = {}


def _trace_summary(path: Path) -> dict | None:
    """Goal, start time and outcome of a finished trace, from its first and last lines (cached)."""
    key = (str(path), path.stat().st_mtime)
    if key in _summaries:
        return _summaries[key]
    try:
        with path.open("rb") as f:
            first = json.loads(f.readline())
            f.seek(max(0, path.stat().st_size - 262144))
            last = json.loads(f.read().splitlines()[-1])
    except (ValueError, IndexError, OSError):
        return None
    if first.get("kind") != "run":
        return None
    finished = last.get("kind") == "run" and last.get("event") == "end"
    status = ("done" if last.get("status") == "ok" else "error") if finished else "stopped"
    out = {"id": path.stem, "goal": first.get("attrs", {}).get("goal", ""), "status": status,
           "created_at": first.get("start", ""), "live": False}
    _summaries[key] = out
    return out
