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
import html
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
from .runner import RunConfig, run_goal
from .tracing import Tracer, load_trace
from .viewer import render_html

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

    def public(self) -> dict:
        spans = load_trace(self.trace_path) if self.trace_path and Path(self.trace_path).exists() else []
        steps = [{"kind": s["kind"], "name": s["name"], "status": s.get("status"),
                  "duration_ms": s.get("duration_ms"),
                  "input": s["attrs"].get("input") if s["kind"] == "tool_call" else None}
                 for s in spans if s["kind"] in ("model_call", "tool_call")]
        return {"id": self.id, "goal": self.goal, "effort": self.effort, "status": self.status,
                "created_at": self.created_at, "final_text": self.final_text,
                "stop_reason": self.stop_reason, "error": self.error, "decisions": self.decisions,
                "pending": [{"id": p.id, "tool": p.tool, "args": p.args, "rationale": p.rationale,
                             "asked_at": p.asked_at} for p in self.pending.values()],
                "steps": steps}


class WebApprover:
    """Parks each write until someone answers in the browser (or the timeout declines it)."""

    def __init__(self, run: RunState, timeout_s: float):
        self.run = run
        self.timeout_s = timeout_s

    async def decide(self, tool_name: str, args: dict, rationale: str) -> Decision:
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
        return _page("Sign in", f"""
<h1>research-ops-agent</h1><p>Enter the app password (OPSAGENT_WEB_PASSWORD).</p>
<form id="lf"><input type="password" id="pw" autocomplete="current-password" placeholder="Password" required autofocus>
<div class="row"><button>Sign in</button><span id="msg" class="mock"></span></div></form>
<script>
document.getElementById('lf').onsubmit = async (e) => {{
  e.preventDefault();
  const r = await post('/api/login', {{password: document.getElementById('pw').value}});
  if (r.ok) location = {json.dumps(dest)}; else document.getElementById('msg').textContent = r.detail || 'Wrong password';
}};
</script>""")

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
        rows = "".join(
            f"<tr><td><a href='/runs/{r.id}'>{html.escape(r.goal[:110])}</a></td>"
            f"<td class='st {r.status}'>{r.status}{' (' + str(len(r.pending)) + ' to approve)' if r.pending else ''}</td>"
            f"<td>{r.created_at[11:16]} UTC</td></tr>"
            for r in sorted(runs.values(), key=lambda r: r.created_at, reverse=True))
        past = sorted((p for p in (data / "traces").glob("*.jsonl") if p.stem not in runs), reverse=True)[:20]
        past_rows = "".join(f"<li><a href='/traces/{p.stem}'>{p.stem}</a></li>" for p in past)
        return _page("research-ops-agent", f"""
<form id="f"><textarea name="goal" rows="3" required placeholder="A goal, e.g. Triage the open issues in owner/repo, or Compare 5 CRM tools for a 10-person startup"></textarea>
<div class="row">Effort <select name="effort">{''.join(f'<option {"selected" if e == "high" else ""}>{e}</option>' for e in EFFORTS)}</select>
<label><input type="checkbox" name="web" checked> web search</label>
<button>Start run</button>{' <span class="mock">scripted model (demo mode)</span>' if mock else ''}</div></form>
<p class="row"><a href="#" id="out">Sign out</a></p>
<h2>Runs</h2><table>{rows or '<tr><td>No runs yet.</td></tr>'}</table>
{f'<h2>Earlier traces</h2><ul>{past_rows}</ul>' if past_rows else ''}
<script>
document.getElementById('out').onclick = async (e) => {{ e.preventDefault(); await post('/api/logout', {{}}); location = '/login'; }};
document.getElementById('f').onsubmit = async (e) => {{
  e.preventDefault(); const fd = new FormData(e.target);
  const r = await post('/api/runs', {{goal: fd.get('goal'), effort: fd.get('effort'), web: fd.get('web') === 'on'}});
  if (r.id) location = '/runs/' + r.id; else alert(r.detail || 'failed');
}};
</script>""")

    @app.get("/runs/{run_id}", response_class=HTMLResponse, dependencies=[Depends(auth)])
    async def run_page(run_id: str):
        run = get_run(run_id)
        return _page(f"Run {run.id}", f"""
<p><a href="/">&larr; all runs</a> · <a href="/traces/{run.id}" target="_blank">full trace</a></p>
<h1 id="goal">{html.escape(run.goal)}</h1>
<p>Status: <b id="status"></b></p>
<div id="pending"></div>
<div id="final"></div>
<h2>Steps</h2><ol id="steps"></ol>
<script>
let shown = '';
async function refresh() {{
  const r = await (await fetch('/api/runs/{run.id}')).json();
  document.getElementById('status').textContent = r.status + (r.error ? ': ' + r.error : '');
  const ids = r.pending.map(p => p.id).join();
  if (ids !== shown) {{
    shown = ids;
    document.getElementById('pending').innerHTML = r.pending.map(p => `
      <div class="ask"><b>Approval needed: ${{esc(p.tool)}}</b>
      ${{p.rationale ? `<div class="why">Why: ${{esc(p.rationale)}}</div>` : ''}}
      <pre>${{esc(JSON.stringify(p.args, null, 2))}}</pre>
      <input id="why-${{p.id}}" placeholder="Reason if declining (sent to the agent)">
      <button onclick="answer('${{p.id}}', true)">Approve</button>
      <button class="no" onclick="answer('${{p.id}}', false)">Decline</button></div>`).join('');
  }}
  document.getElementById('final').innerHTML = r.final_text ? `<h2>Result</h2><div class="final">${{esc(r.final_text)}}</div>` : '';
  document.getElementById('steps').innerHTML = r.steps.map(s =>
    `<li class="${{s.kind}} ${{s.status}}">${{s.kind === 'model_call' ? 'Claude' : esc(s.name)}}
     <span class="dur">${{s.duration_ms ? Math.round(s.duration_ms) + ' ms' : ''}}</span>
     ${{s.status && s.status !== 'ok' ? '<b>' + s.status + '</b>' : ''}}
     ${{s.input ? '<code>' + esc(JSON.stringify(s.input).slice(0, 160)) + '</code>' : ''}}</li>`).join('');
  if (!['done', 'error'].includes(r.status)) setTimeout(refresh, 1500);
}}
async function answer(id, ok) {{
  const reason = document.getElementById('why-' + id).value;
  await post('/api/runs/{run.id}/approvals/' + id, {{approved: ok, reason}});
  shown = ''; refresh();
}}
refresh();
</script>""")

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
        p.future.set_result(Decision(ok, reason if reason else ("" if ok else "declined in the web UI"), by="web user"))
        return {"ok": True}

    return app


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>
<style>
body{{font:15px/1.5 system-ui,sans-serif;max-width:920px;margin:24px auto;padding:0 16px;color:#1d1d1f}}
h1{{font-size:20px}} h2{{font-size:16px;margin-top:28px}}
textarea,input{{width:100%;box-sizing:border-box;font:inherit;padding:8px;border:1px solid #ccc;border-radius:6px}}
.row{{display:flex;gap:14px;align-items:center;margin-top:8px}} .row label{{display:flex;gap:4px}} .row input{{width:auto}}
button{{font:inherit;padding:6px 14px;border:0;border-radius:6px;background:#1f6feb;color:#fff;cursor:pointer}}
button.no{{background:#b42318}} table{{width:100%;border-collapse:collapse}} td{{padding:6px;border-bottom:1px solid #eee}}
.st.done{{color:#1a7f37}} .st.error{{color:#b42318}} .st.waiting_approval{{color:#b35900;font-weight:600}}
.ask{{border:2px solid #f0a020;border-radius:8px;padding:12px;margin:12px 0;background:#fffaf0}}
.ask button{{margin-top:8px;margin-right:6px}} .why{{color:#555;margin:4px 0}}
pre{{background:#f6f8fa;padding:8px;border-radius:6px;overflow:auto;max-height:320px;font-size:13px}}
.final{{white-space:pre-wrap;background:#f6f8fa;border-radius:8px;padding:12px}}
#steps li{{margin:2px 0}} #steps .model_call{{color:#6b4fbb}} #steps .declined,#steps .error{{color:#b42318}}
.dur{{color:#888;font-size:12px}} code{{font-size:12px;color:#555}} .mock{{color:#b35900}}
</style></head><body>{body}
<script>
function esc(s){{return String(s).replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]))}}
async function post(url, body){{const r = await fetch(url,{{method:'POST',headers:{{'Content-Type':'application/json','X-OpsAgent':'1'}},body:JSON.stringify(body)}});return r.json()}}
</script></body></html>""")
