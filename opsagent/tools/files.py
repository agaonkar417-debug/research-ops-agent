"""Workspace file tools, confined to one output directory."""

from __future__ import annotations

import json
from pathlib import Path

from .base import Tool, ToolError


def file_tools(workdir: str | Path) -> list[Tool]:
    root = Path(workdir).resolve()
    root.mkdir(parents=True, exist_ok=True)

    def _safe(rel: str) -> Path:
        p = (root / rel).resolve()
        if root != p and root not in p.parents:
            raise ToolError(f"path escapes the workspace: {rel}")
        return p

    async def write_file(a):
        p = _safe(a["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(a["content"], encoding="utf-8")
        return json.dumps({"written": str(p.relative_to(root)), "bytes": len(a["content"].encode())})

    async def read_file(a):
        p = _safe(a["path"])
        if not p.is_file():
            raise ToolError(f"no such file: {a['path']}")
        return p.read_text(encoding="utf-8")[:100_000]

    async def list_files(a):
        return json.dumps(sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()))

    return [
        Tool("write_file",
             f"Write a text file (e.g. a Markdown report) into the agent workspace ({root.name}/). "
             "Overwrites an existing file. WRITE: needs human approval.",
             {"type": "object", "additionalProperties": False, "required": ["path", "content"],
              "properties": {"path": {"type": "string", "description": "Path relative to the workspace"},
                             "content": {"type": "string"}}},
             write_file, writes=True),
        Tool("read_file", "Read a text file from the agent workspace.",
             {"type": "object", "additionalProperties": False, "required": ["path"],
              "properties": {"path": {"type": "string"}}},
             read_file, writes=False),
        Tool("list_files", "List files in the agent workspace.",
             {"type": "object", "additionalProperties": False, "properties": {}},
             list_files, writes=False),
    ]
