"""HTML for the web UI. Pages are static shells; their script reads the JSON API and renders.
Everything that comes from runs, tools or the model is escaped before it reaches the DOM."""

from __future__ import annotations

import html
import json

CSS = """
:root{color-scheme:light dark;--bg:light-dark(#f6f7fb,#0b0e1a);--card:light-dark(#fff,#121729);--ink:light-dark(#0d1020,#e7eaf6);
--mute:light-dark(#5d6478,#9aa3bd);--line:light-dark(#e2e6f2,#232a45);--zone:light-dark(#eef2ff,#171e3a);--brand:#1240e0;
--brand-ink:light-dark(#1240e0,#8aa5ff);--ok:light-dark(#0b7a43,#4fd18b);--bad:light-dark(#c0271b,#ff7a70);--warn:light-dark(#9a5b00,#ffbd5c);
--warnbg:light-dark(#fff7e8,#271f0f);--llm:light-dark(#6b3fd6,#b49cff)}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 Inter,system-ui,-apple-system,"Segoe UI",sans-serif}
a{color:var(--brand-ink)}h1,h2,h3{font-family:"Space Grotesk",Inter,sans-serif;font-weight:600;margin:0;letter-spacing:-.01em}
.top{background:var(--brand);color:#fff}.top .in{display:flex;align-items:center;gap:14px;padding:14px max(4vw,16px);max-width:1280px;margin:auto}
.logo{width:34px;height:34px;border-radius:9px;background:#fff2;display:grid;place-items:center;font:700 16px "Space Grotesk"}
.top h1{font-size:19px}.top h1 a{font-size:inherit;opacity:1}.top .sp{flex:1}.top a,.top button.link{color:#fff;opacity:.9;font-size:14px}
.wrap{max-width:1280px;margin:auto;padding:22px max(4vw,16px) 60px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px}
.grid{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:22px;align-items:start}
@media(max-width:900px){.grid{grid-template-columns:minmax(0,1fr)}}
textarea,input[type=text],input[type=password],select{font:inherit;font-size:16px;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:10px;padding:11px 13px;width:100%}
textarea{resize:vertical;min-height:92px}textarea:focus,input:focus,select:focus,button:focus-visible{outline:2px solid var(--brand);outline-offset:1px}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}.row.end{justify-content:flex-end}
button{font:600 15px Inter,sans-serif;min-height:42px;padding:0 18px;border-radius:10px;border:0;background:var(--brand);color:#fff;cursor:pointer}
button:disabled{opacity:.55;cursor:default}button.ghost{background:transparent;color:var(--brand-ink);border:1px solid var(--line)}
button.no{background:var(--bad)}button.all{background:var(--good,#1a7f37)}button.link{all:unset;cursor:pointer;text-decoration:underline}
label.opt{display:flex;align-items:center;gap:6px;color:var(--mute);font-size:14px}label.opt select{width:auto;padding:7px 10px}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}.chip{min-height:34px;padding:0 12px;font-weight:500;font-size:13.5px;background:var(--zone);color:var(--ink);border:1px solid var(--line);border-radius:99px}
.muted{color:var(--mute)}.small{font-size:13px}
.pill{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:600;padding:2px 10px;border-radius:99px;background:var(--zone);color:var(--mute);white-space:nowrap}
.pill::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.pill.done{color:var(--ok)}.pill.error{color:var(--bad)}.pill.running,.pill.queued{color:var(--brand-ink)}.pill.waiting_approval{color:var(--warn)}
.runs{list-style:none;margin:0;padding:0}.runs li+li{border-top:1px solid var(--line)}
.runs a{display:block;padding:11px 2px;text-decoration:none;color:inherit}.runs a:hover .g{color:var(--brand-ink)}
.runs .g{font-weight:500;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.runs .m{display:flex;gap:8px;align-items:center;margin-top:3px;font-size:12.5px;color:var(--mute)}
.head{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start;justify-content:space-between}
.head h2{font-size:clamp(20px,2.6vw,26px);line-height:1.2;text-wrap:balance;max-width:60ch}
.stats{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin:16px 0 4px}
@media(max-width:600px){.stats{grid-template-columns:repeat(3,minmax(0,1fr))}}
.stat{background:var(--zone);border-radius:10px;padding:9px 12px}.stat b{display:block;font:600 20px "Space Grotesk";font-variant-numeric:tabular-nums}.stat span{font-size:12.5px;color:var(--mute)}
.ask{border:2px solid var(--warn);background:var(--warnbg);border-radius:14px;padding:16px;margin:16px 0}
.ask h3{font-size:17px;display:flex;gap:8px;align-items:center}.ask .why{margin:6px 0 8px}
.ask input{margin:10px 0}
.steps{list-style:none;margin:14px 0 0;padding:0;position:relative}
.steps::before{content:"";position:absolute;left:15px;top:6px;bottom:6px;width:2px;background:var(--line)}
.step{position:relative;padding:0 0 14px 44px}
.dot{position:absolute;left:4px;top:2px;width:24px;height:24px;border-radius:50%;display:grid;place-items:center;font:700 11px Inter;color:#fff;background:var(--brand)}
.step.llm .dot{background:var(--llm)}.step.write .dot{background:var(--warn)}.step.bad .dot{background:var(--bad)}
.step .t{display:flex;flex-wrap:wrap;gap:8px;align-items:baseline}.step .t b{font-weight:600}
.step .dur{margin-left:auto;font:12.5px "Space Grotesk";color:var(--mute);font-variant-numeric:tabular-nums}
.step .sum{color:var(--mute);margin-top:2px}
.tag{font-size:11.5px;font-weight:600;padding:1px 7px;border-radius:6px;background:var(--zone);color:var(--mute)}
.tag.w{color:var(--warn)}.tag.x{color:var(--bad)}.tag.ok{color:var(--ok)}
details summary{cursor:pointer;color:var(--brand-ink);font-size:13px;margin-top:3px}
pre{background:var(--zone);border:1px solid var(--line);border-radius:8px;padding:9px 11px;font:12.5px/1.5 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere;max-height:340px;overflow:auto;margin:6px 0 0}
.result{border-top:3px solid var(--ok)}.result h3{font-size:18px;margin-bottom:6px}
.md h1,.md h2,.md h3,.md h4{font-size:16.5px;margin:16px 0 6px}.md p{margin:6px 0}.md ul{padding-left:22px;margin:6px 0}
.md table{border-collapse:collapse;width:100%;font-size:14px;margin:8px 0}.md th,.md td{border:1px solid var(--line);padding:6px 9px;text-align:left;vertical-align:top}
.md th{background:var(--zone)}.md .scroll{overflow-x:auto}.md code{background:var(--zone);padding:1px 5px;border-radius:5px;font-size:13px}
.side h3{font-size:15px;margin-bottom:8px}#dec{max-height:360px;overflow:auto}.side .card+.card{margin-top:16px}.files a{display:block;padding:4px 0;overflow-wrap:anywhere}
.empty{text-align:center;padding:30px 10px;color:var(--mute)}
.login{max-width:420px;margin:12vh auto;padding:0 16px}.login .card{padding:26px}.login h2{font-size:22px;margin-bottom:4px}
.err{color:var(--bad);font-size:14px;min-height:20px}
@media(prefers-reduced-motion:no-preference){.pill.running::before,.pill.waiting_approval::before{animation:b 1.1s infinite}@keyframes b{50%{opacity:.3}}}
"""

JS_COMMON = r"""
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
async function post(url, body) {
  const r = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json", "X-OpsAgent": "1"}, body: JSON.stringify(body)});
  let j = {}; try { j = await r.json(); } catch {}
  if (r.status === 401 && !url.includes("login")) location = "/login?next=" + encodeURIComponent(location.pathname);
  return {ok: r.ok, ...j};
}
async function getJSON(url) {
  const r = await fetch(url);
  if (r.status === 401) { location = "/login?next=" + encodeURIComponent(location.pathname); throw new Error("signed out"); }
  return r.json();
}
const LABEL = {queued: "queued", running: "running", waiting_approval: "needs approval", done: "done", error: "error", stopped: "stopped"};
const pill = (s) => `<span class="pill ${esc(s)}">${esc(LABEL[s] || s)}</span>`;
const ago = (iso) => { const s = (Date.now() - new Date(iso)) / 1000; return s < 60 ? "just now" : s < 3600 ? Math.round(s / 60) + " min ago" : s < 86400 ? Math.round(s / 3600) + " h ago" : new Date(iso).toLocaleDateString(); };
function md(src) {
  const lines = esc(src).split("\n"); let out = "", i = 0;
  const inline = (s) => s.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\[([^\]]+)\]\((https:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  while (i < lines.length) {
    const l = lines[i];
    if (/^\s*\|/.test(l)) { const rows = []; while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(lines[i++]);
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      const body = rows.filter((r) => !/^\s*\|?\s*:?-{2,}/.test(r)); if (!body.length) continue;
      out += `<div class="scroll"><table><thead><tr>${cells(body[0]).map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${body.slice(1).map((r) => `<tr>${cells(r).map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`; continue; }
    if (/^#{1,6} /.test(l)) { out += `<h3>${inline(l.replace(/^#+ /, ""))}</h3>`; i++; continue; }
    if (/^\s*([-*]|\d+\.) /.test(l)) { out += "<ul>"; while (i < lines.length && /^\s*([-*]|\d+\.) /.test(lines[i])) out += `<li>${inline(lines[i++].replace(/^\s*([-*]|\d+\.) /, ""))}</li>`; out += "</ul>"; continue; }
    out += l.trim() ? `<p>${inline(l)}</p>` : ""; i++;
  }
  return out;
}
"""

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=Space+Grotesk:wght@600;700&display=swap" rel="stylesheet">')


def page(title: str, body: str, script: str = "", top: bool = True) -> str:
    bar = ("""<header class="top"><div class="in"><div class="logo">R</div><h1><a href="/" style="color:#fff;text-decoration:none">Research ops agent</a></h1>
<span class="sp"></span><button class="link" id="signout" type="button">Sign out</button></div></header>""" if top else "")
    signout = ("document.getElementById('signout').onclick=async()=>{await post('/api/logout',{});location='/login'};" if top else "")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>{FONTS}
<style>{CSS}</style></head><body>{bar}{body}
<script>{JS_COMMON}{signout}{script}</script></body></html>"""


def login_html(dest: str) -> str:
    return page("Sign in · Research ops agent", """
<div class="login"><div class="row" style="margin-bottom:18px"><div class="logo" style="background:var(--brand);color:#fff">R</div>
<h1 style="font-size:20px">Research ops agent</h1></div>
<form class="card" id="lf"><h2>Sign in</h2><p class="muted small">Use the app password (OPSAGENT_WEB_PASSWORD in your host's environment settings).</p>
<input type="password" id="pw" autocomplete="current-password" placeholder="Password" required autofocus>
<div class="err" id="msg"></div><button style="width:100%">Sign in</button></form></div>""", """
document.getElementById('lf').onsubmit = async (e) => {
  e.preventDefault(); const b = e.target.querySelector('button'); b.disabled = true;
  const r = await post('/api/login', {password: document.getElementById('pw').value});
  if (r.ok) location = __DEST__; else { document.getElementById('msg').textContent = r.detail || 'Wrong password'; b.disabled = false; }
};""".replace("__DEST__", json.dumps(dest)), top=False)


EXAMPLES = [
    ("Compare tools", "Compare Linear, Jira, Asana, ClickUp and Shortcut for a 10-person software startup: price per user, free tier, GitHub integration and one standout strength each. Save a report as compare.md."),
    ("Triage issues", "Triage the open issues in owner/repo: categorize, set severity, suggest labels, flag duplicates, and write triage.md. Don't change anything on GitHub."),
    ("Market scan", "Research the top 5 open-source vector databases: license, hosting options, GitHub stars and best use case. Save the comparison as vectordb.md."),
]


def index_html(mock: bool, provider: str, web_search: bool = True) -> str:
    chips = "".join(f'<button type="button" class="chip" data-g="{html.escape(g, quote=True)}">{html.escape(t)}</button>' for t, g in EXAMPLES)
    return page("Research ops agent", f"""
<main class="wrap grid">
<section>
  <form class="card" id="f">
    <h2 style="font-size:22px">What should the agent do?</h2>
    <p class="muted small" style="margin:4px 0 12px">It plans, uses its tools, and stops for your approval before any write. Every step is traced.</p>
    <textarea name="goal" id="goal" required placeholder="Describe a research or ops goal…"></textarea>
    <div class="chips">{chips}</div>
    <div class="row">
      <button id="go">Start run</button>
      <label class="opt">Effort <select name="effort"><option>low</option><option>medium</option><option selected>high</option><option>xhigh</option></select></label>
      {'<label class="opt"><input type="checkbox" name="web" checked> Web search</label>' if web_search else ''}
      <span class="sp" style="flex:1"></span><span class="muted small">Model: {html.escape(provider)}{" · scripted demo" if mock else ""}</span>
    </div>
  </form>
  <div class="card" style="margin-top:22px"><h3 style="font-size:16px;margin-bottom:6px">How approvals work</h3>
  <p class="muted small" style="margin:0">Reads (search, fetch, notebook lookups) run on their own. Writes (labels, comments, files, notebook entries) show a card on the run page with Approve and Decline. A write nobody answers is declined after 30 minutes.</p></div>
</section>
<aside class="side">
  <div class="card"><h3>Runs</h3><ul class="runs" id="runs"><li class="empty">No runs yet.</li></ul></div>
  <div class="card"><h3>Files</h3><div class="files small" id="files"><span class="muted">Reports the agent writes appear here.</span></div></div>
</aside>
</main>""", """
document.querySelectorAll('.chip').forEach((c) => c.onclick = () => { document.getElementById('goal').value = c.dataset.g; document.getElementById('goal').focus(); });
document.getElementById('f').onsubmit = async (e) => {
  e.preventDefault(); const fd = new FormData(e.target), b = document.getElementById('go'); b.disabled = true; b.textContent = 'Starting…';
  const r = await post('/api/runs', {goal: fd.get('goal'), effort: fd.get('effort'), web: fd.get('web') === 'on'});
  if (r.id) location = '/runs/' + r.id; else { b.disabled = false; b.textContent = 'Start run'; alert(r.detail || 'Could not start'); }
};
async function refresh() {
  const [runs, files] = await Promise.all([getJSON('/api/runs'), getJSON('/api/files')]);
  document.getElementById('runs').innerHTML = runs.length ? runs.map((r) => `<li><a href="${r.live ? '/runs/' : '/traces/'}${esc(r.id)}">
    <span class="g">${esc(r.goal || r.id)}</span><span class="m">${pill(r.status)}<span>${esc(ago(r.created_at))}</span></span></a></li>`).join('')
    : '<li class="empty">No runs yet.</li>';
  document.getElementById('files').innerHTML = files.length ? files.map((f) => `<a href="/files/${encodeURI(f)}" target="_blank">${esc(f)}</a>`).join('')
    : '<span class="muted">Reports the agent writes appear here.</span>';
  setTimeout(refresh, runs.some((r) => !['done', 'error'].includes(r.status)) ? 3000 : 15000);
}
refresh();""")


def run_html(run_id: str) -> str:
    return page("Run · Research ops agent", """
<main class="wrap grid">
<section>
  <div class="card">
    <div class="head"><h2 id="goal">Loading…</h2><div class="row"><span id="st"></span><a class="small" id="trace" target="_blank">Full trace</a></div></div>
    <div class="stats" id="stats"></div>
  </div>
  <div id="asks"></div>
  <div class="card result" id="result" hidden><h3>Result</h3><div class="md" id="final"></div>
    <div class="row end"><button class="ghost" id="copy" type="button">Copy</button></div></div>
  <div class="card" style="margin-top:22px"><h3 style="font-size:16px">Steps</h3><ol class="steps" id="steps"><li class="empty">Waiting for the first step…</li></ol></div>
</section>
<aside class="side">
  <div class="card"><h3>Decisions</h3><div id="dec" class="small muted">None yet.</div></div>
  <div class="card"><a href="/">← New run</a></div>
</aside>
</main>""", """
const RUN = __RUN__;
document.getElementById('trace').href = '/traces/' + RUN;
let shown = null, final = '', timer = 0;
const fmt = (ms) => ms == null ? '…' : ms < 1000 ? Math.round(ms) + ' ms' : (ms / 1000).toFixed(1) + ' s';
function stepHTML(s, i) {
  const llm = s.kind === 'model_call', bad = s.status === 'error' || s.status === 'declined';
  const cls = 'step ' + (llm ? 'llm' : s.writes ? 'write' : '') + (bad ? ' bad' : '');
  const title = llm ? 'Agent thinks' : esc(s.name);
  const tags = (s.writes ? '<span class="tag w">write</span>' : '') + (s.server_side ? '<span class="tag">server</span>' : '')
    + (s.status === 'declined' ? '<span class="tag x">declined</span>' : s.status === 'error' ? '<span class="tag x">error</span>' : s.approved ? '<span class="tag ok">approved</span>' : '');
  const sum = llm ? (s.summary || '') : s.input ? JSON.stringify(s.input) : '';
  const det = (s.input && !llm ? `<pre>${esc(JSON.stringify(s.input, null, 2))}</pre>` : '') + (s.output ? `<pre>${esc(s.output)}</pre>` : '');
  return `<li class="${cls}"><span class="dot">${i + 1}</span><div class="t"><b>${title}</b>${tags}<span class="dur">${fmt(s.duration_ms)}</span></div>
    ${sum ? `<div class="sum small">${esc(sum.length > 220 ? sum.slice(0, 220) + '…' : sum)}</div>` : ''}
    ${det ? `<details><summary>Details</summary>${det}</details>` : ''}</li>`;
}
async function refresh() {
  let r; try { r = await getJSON('/api/runs/' + RUN); } catch { clearTimeout(timer); timer = setTimeout(refresh, 4000); return; }
  document.getElementById('goal').textContent = r.goal;
  document.getElementById('st').innerHTML = pill(r.status);
  const n = (k) => r.steps.filter((s) => s.kind === k).length, ap = r.decisions.filter((d) => d.approved).length;
  const secs = r.steps.reduce((a, s) => a + (s.duration_ms || 0), 0) / 1000;
  document.getElementById('stats').innerHTML = [[n('model_call'), 'model calls'], [n('tool_call'), 'tool calls'], [ap, 'approved'],
    [r.decisions.length - ap, 'declined'], [secs.toFixed(0) + 's', 'busy time']].map(([v, l]) => `<div class="stat"><b>${esc(v)}</b><span>${l}</span></div>`).join('');
  const ids = r.pending.map((p) => p.id).join();
  if (ids !== shown) {
    shown = ids;
    document.getElementById('asks').innerHTML = r.pending.map((p) => `<div class="ask" id="ask-${esc(p.id)}"><h3>⚠ Approve <code>${esc(p.tool)}</code>?</h3>
      ${p.rationale ? `<div class="why">${esc(p.rationale)}</div>` : ''}<pre>${esc(JSON.stringify(p.args, null, 2))}</pre>
      <input type="text" id="why-${esc(p.id)}" placeholder="Reason if you decline (the agent sees it)">
      <div class="row"><button onclick="answer('${esc(p.id)}', true)">Approve</button><button class="all" title="Approve this call and every later ${esc(p.tool)} call in this run" onclick="answer('${esc(p.id)}', true, true)">Approve all ${esc(p.tool)} this run</button><button class="no" onclick="answer('${esc(p.id)}', false)">Decline</button></div></div>`).join('');
    if (r.pending.length) document.getElementById('asks').scrollIntoView({behavior: 'smooth', block: 'center'});
  }
  document.getElementById('steps').innerHTML = r.steps.length ? r.steps.map(stepHTML).join('') : '<li class="empty">Waiting for the first step…</li>';
  document.getElementById('dec').innerHTML = r.decisions.length ? r.decisions.map((d) => `<div style="margin:4px 0">${d.approved ? '✓' : '✗'} <b>${esc(d.tool)}</b>${d.reason ? ' · ' + esc(d.reason) : ''}</div>`).join('') : 'None yet.';
  final = r.final_text || (r.error ? 'Run failed: ' + r.error : '');
  const res = document.getElementById('result'); res.hidden = !final;
  if (final) document.getElementById('final').innerHTML = md(final);
  clearTimeout(timer); if (!['done', 'error'].includes(r.status)) timer = setTimeout(refresh, 1500);
}
async function answer(id, ok, always = false) {
  const card = document.getElementById('ask-' + id); if (!card) return;
  card.querySelectorAll('button').forEach((b) => b.disabled = true);
  const reason = (document.getElementById('why-' + id) || {}).value || '';
  const r = await post('/api/runs/' + RUN + '/approvals/' + id, {approved: ok, reason, always});
  if (r.ok || r.detail) card.remove();
  shown = null; refresh();
}
document.getElementById('copy').onclick = (e) => navigator.clipboard.writeText(final).then(() => e.target.textContent = 'Copied', () => {});
refresh();""".replace("__RUN__", json.dumps(run_id)))
