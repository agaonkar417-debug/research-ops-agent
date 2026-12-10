"""Run tracing.

Each run writes one JSON Lines file, ``traces/<run_id>.jsonl``. Every line is a
span: ``run``, ``model_call``, ``tool_call`` or ``approval``, with ids, parent
ids, start/end timestamps, duration, inputs, outputs and errors. Spans are
written when they end (and the run span is also written when it starts), so a
crashed run still leaves everything up to the crash on disk.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

MAX_FIELD_CHARS = int(os.environ.get("OPSAGENT_TRACE_MAX_CHARS", "50000"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def to_jsonable(obj: Any) -> Any:
    """Convert SDK objects (pydantic models), dataclasses and the like into plain JSON."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json", exclude_none=True)
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return repr(obj)


def _clip(value: Any) -> Any:
    """Keep trace files bounded: clip any very long string."""
    if isinstance(value, str) and len(value) > MAX_FIELD_CHARS:
        return value[:MAX_FIELD_CHARS] + f"... [clipped {len(value) - MAX_FIELD_CHARS} chars]"
    if isinstance(value, dict):
        return {k: _clip(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip(v) for v in value]
    return value


@dataclass
class Span:
    kind: str
    name: str
    trace_id: str
    parent_id: str | None
    span_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    start: str = field(default_factory=_now_iso)
    attrs: dict[str, Any] = field(default_factory=dict)
    _t0: float = field(default_factory=time.perf_counter, repr=False)

    def set(self, **attrs: Any) -> None:
        self.attrs.update(attrs)


class Tracer:
    def __init__(self, trace_dir: str | Path = "traces", run_id: str | None = None):
        self.run_id = run_id or datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.dir = Path(trace_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{self.run_id}.jsonl"
        self._stack: list[Span] = []

    def _write(self, record: dict) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(_clip(to_jsonable(record)), ensure_ascii=False) + "\n")

    @property
    def current_id(self) -> str | None:
        return self._stack[-1].span_id if self._stack else None

    @contextmanager
    def span(self, kind: str, name: str, parent_id: str | None = None, **attrs: Any) -> Iterator[Span]:
        """Open a span. Pass parent_id explicitly for spans run concurrently."""
        sp = Span(kind=kind, name=name, trace_id=self.run_id,
                  parent_id=parent_id if parent_id is not None else self.current_id, attrs=dict(attrs))
        if kind == "run":
            self._write({"event": "start", **self._record(sp, status="running")})
        self._stack.append(sp)
        status, error = "ok", None
        try:
            yield sp
        except BaseException as e:  # record and re-raise
            status, error = "error", f"{type(e).__name__}: {e}"
            raise
        finally:
            self._stack.remove(sp)
            rec = self._record(sp, status=sp.attrs.pop("status", status))
            rec["end"] = _now_iso()
            rec["duration_ms"] = round((time.perf_counter() - sp._t0) * 1000, 1)
            if error:
                rec["error"] = error
            self._write({"event": "end", **rec})

    @staticmethod
    def _record(sp: Span, status: str) -> dict:
        return {"kind": sp.kind, "name": sp.name, "trace_id": sp.trace_id, "span_id": sp.span_id,
                "parent_id": sp.parent_id, "start": sp.start, "status": status, "attrs": sp.attrs}


def load_trace(path: str | Path) -> list[dict]:
    """Read a trace file and return finished spans (falling back to start records for unfinished ones)."""
    spans: dict[str, dict] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("event") == "end" or rec["span_id"] not in spans:
            spans[rec["span_id"]] = rec
    return sorted(spans.values(), key=lambda r: r["start"])
