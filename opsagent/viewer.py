"""View traces: a terminal tree and a self-contained HTML page."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

from .tracing import load_trace

ICON = {"run": "RUN", "model_call": "LLM", "tool_call": "TOOL", "approval": "ASK"}


def _children(spans: list[dict]) -> dict[str | None, list[dict]]:
    kids: dict[str | None, list[dict]] = {}
    ids = {s["span_id"] for s in spans}
    for s in spans:
        parent = s["parent_id"] if s["parent_id"] in ids else None
        kids.setdefault(parent, []).append(s)
    return kids


def _label(s: dict) -> str:
    a = s.get("attrs", {})
    bits = []
    if s["kind"] == "model_call":
        u = a.get("usage") or {}
        bits.append(f"stop={a.get('stop_reason')} in={u.get('input_tokens', '?')} out={u.get('output_tokens', '?')}")
    elif s["kind"] == "tool_call":
        if a.get("server_side"):
            bits.append("server-side")
        if a.get("writes"):
            bits.append("WRITE")
        bits.append(json.dumps(a.get("input"), ensure_ascii=False)[:90])
    elif s["kind"] == "approval":
        bits.append(f"{'APPROVED' if a.get('approved') else 'DECLINED'} by {a.get('by')}"
                    + (f": {a.get('reason')}" if a.get("reason") else ""))
    return " ".join(bits)


def summarize(path: str | Path) -> str:
    spans = load_trace(path)
    kids = _children(spans)
    lines: list[str] = []

    def walk(s: dict, depth: int) -> None:
        dur = s.get("duration_ms")
        status = s.get("status", "")
        flag = "" if status in ("ok", "approved") else f" [{status}]"
        lines.append(f"{'  ' * depth}{ICON.get(s['kind'], s['kind'])} {s['name']}"
                     f" ({dur:.0f} ms){flag}  {_label(s)}" if dur is not None else
                     f"{'  ' * depth}{s['name']} (unfinished)")
        for c in kids.get(s["span_id"], []):
            walk(c, depth + 1)

    for root in kids.get(None, []):
        walk(root, 0)
    run = next((s for s in spans if s["kind"] == "run"), None)
    if run:
        a = run["attrs"]
        n_llm = sum(1 for s in spans if s["kind"] == "model_call")
        n_tool = sum(1 for s in spans if s["kind"] == "tool_call")
        n_ask = [s for s in spans if s["kind"] == "approval"]
        lines += ["", f"Goal: {a.get('goal')}",
                  f"Model calls: {n_llm}  Tool calls: {n_tool}  Approvals: "
                  f"{sum(1 for s in n_ask if s['attrs'].get('approved'))} approved, "
                  f"{sum(1 for s in n_ask if not s['attrs'].get('approved'))} declined",
                  f"Tokens: {a.get('usage_total')}", "", "Final answer:", a.get("final_text") or "(none)"]
    return "\n".join(lines)


def _ts(s: str) -> float:
    return datetime.fromisoformat(s).timestamp()


def render_html(path: str | Path, out: str | Path | None = None) -> Path:
    spans = load_trace(path)
    kids = _children(spans)
    t0 = min(_ts(s["start"]) for s in spans)
    t_end = max(_ts(s.get("end", s["start"])) for s in spans)
    total = max(t_end - t0, 1e-3)
    run = next((s for s in spans if s["kind"] == "run"), {"attrs": {}})

    def node(s: dict, depth: int) -> str:
        left = (_ts(s["start"]) - t0) / total * 100
        width = max(((s.get("duration_ms") or 0) / 1000) / total * 100, 0.4)
        detail = html.escape(json.dumps(s.get("attrs", {}), indent=2, ensure_ascii=False))
        err = f"<div class='err'>{html.escape(s['error'])}</div>" if s.get("error") else ""
        children = "".join(node(c, depth + 1) for c in kids.get(s["span_id"], []))
        status = s.get("status", "")
        return (
            f"<details class='span {s['kind']} st-{html.escape(status)}' {'open' if depth == 0 else ''}>"
            f"<summary><span class='kind'>{ICON.get(s['kind'], s['kind'])}</span>"
            f"<span class='name'>{html.escape(s['name'])}</span>"
            f"<span class='lbl'>{html.escape(_label(s))}</span>"
            f"<span class='dur'>{(s.get('duration_ms') or 0):.0f} ms</span>"
            f"<span class='bar'><i style='left:{left:.2f}%;width:{width:.2f}%'></i></span></summary>"
            f"{err}<pre>{detail}</pre>{children}</details>"
        )

    body = "".join(node(r, 0) for r in kids.get(None, []))
    a = run.get("attrs", {})
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Trace {html.escape(Path(path).stem)}</title>
<style>
body{{font:14px/1.45 system-ui,sans-serif;margin:24px;color:#1d1d1f;background:#fafafa}}
h1{{font-size:18px;margin:0 0 4px}} .meta{{color:#555;margin-bottom:16px}}
.final{{white-space:pre-wrap;background:#fff;border:1px solid #ddd;border-radius:8px;padding:12px;margin-bottom:16px}}
details.span{{margin-left:18px;border-left:2px solid #e3e3e3;padding-left:6px}}
details.span>summary{{cursor:pointer;display:grid;grid-template-columns:48px 220px 1fr 70px 220px;gap:8px;align-items:center;padding:3px 0}}
.kind{{font:11px monospace;border-radius:4px;padding:1px 4px;text-align:center;color:#fff;background:#888}}
.model_call>summary .kind{{background:#6b4fbb}} .tool_call>summary .kind{{background:#1f7a5a}}
.approval>summary .kind{{background:#c77700}} .run>summary .kind{{background:#333}}
.st-declined>summary .name,.st-error>summary .name{{color:#b00020;font-weight:600}}
.name{{font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.lbl{{color:#555;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}} .dur{{text-align:right;font-family:monospace}}
.bar{{position:relative;height:10px;background:#eee;border-radius:3px}} .bar i{{position:absolute;top:0;bottom:0;background:#6b9bd1;border-radius:3px}}
pre{{background:#fff;border:1px solid #e3e3e3;border-radius:6px;padding:8px;max-height:420px;overflow:auto;font-size:12px}}
.err{{color:#b00020;font-family:monospace}}
</style></head><body>
<h1>Run {html.escape(Path(path).stem)}</h1>
<div class="meta">Goal: <b>{html.escape(str(a.get('goal', '')))}</b> · model {html.escape(str(a.get('model', '')))}
 · {a.get('turns', '?')} turns · {total:.1f}s · tokens {html.escape(json.dumps(a.get('usage_total', {})))}</div>
<div class="final">{html.escape(str(a.get('final_text', '')))}</div>
{body}
</body></html>"""
    out_path = Path(out) if out else Path(path).with_suffix(".html")
    out_path.write_text(page, encoding="utf-8")
    return out_path
