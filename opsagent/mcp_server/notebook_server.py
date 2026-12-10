"""Research Notebook: the project's own MCP server.

A small SQLite-backed store where the agent records structured findings while it
works (one finding = one claim about one entity, with a source). It then reads
them back to build comparison matrices and triage summaries.

Every tool declares MCP annotations. The agent treats any tool that is not
``read_only_hint=True`` as a write and asks a human before running it.

Run standalone (stdio transport):
    python -m opsagent.mcp_server.notebook_server
The database path comes from ``NOTEBOOK_DB`` (default ``./notebook.db``).
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)

server = MCPServer(
    name="research-notebook",
    instructions=(
        "A notebook of findings. Record one claim per finding with its source, "
        "then use compare_entities or search_findings to read them back."
    ),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    entity TEXT NOT NULL,
    attribute TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT,
    confidence TEXT NOT NULL DEFAULT 'medium',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_findings_project ON findings(project);
"""


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(os.environ.get("NOTEBOOK_DB", "notebook.db"))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _rows(cur: sqlite3.Cursor) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


@server.tool(annotations=WRITE)
def add_finding(
    project: str,
    entity: str,
    attribute: str,
    value: str,
    source: str = "",
    confidence: str = "medium",
) -> str:
    """Record one finding: a single fact (value) about one attribute of one entity.

    project: short slug grouping related findings, e.g. "crm-competitors" or "repo-triage".
    entity: the thing the fact is about, e.g. "HubSpot" or "issue #42".
    attribute: what the fact describes, e.g. "pricing", "severity", "category".
    value: the fact itself, concise.
    source: URL or reference the fact came from.
    confidence: low, medium or high.
    """
    if confidence not in {"low", "medium", "high"}:
        raise ToolError("confidence must be low, medium or high")
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO findings (project, entity, attribute, value, source, confidence, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (project, entity, attribute, value, source, confidence,
             datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        return json.dumps({"id": cur.lastrowid, "status": "saved"})


@server.tool(annotations=READ)
def search_findings(project: str, query: str = "", entity: str = "") -> str:
    """Search findings in a project. Filters by substring in entity/attribute/value, and by exact entity."""
    sql = "SELECT * FROM findings WHERE project = ?"
    args: list = [project]
    if entity:
        sql += " AND entity = ?"
        args.append(entity)
    if query:
        sql += " AND (entity LIKE ? OR attribute LIKE ? OR value LIKE ?)"
        args += [f"%{query}%"] * 3
    sql += " ORDER BY id"
    with _db() as conn:
        return json.dumps(_rows(conn.execute(sql, args)))


@server.tool(annotations=READ)
def list_projects() -> str:
    """List notebook projects with their finding and entity counts."""
    with _db() as conn:
        return json.dumps(_rows(conn.execute(
            "SELECT project, COUNT(*) AS findings, COUNT(DISTINCT entity) AS entities"
            " FROM findings GROUP BY project ORDER BY project"
        )))


@server.tool(annotations=READ)
def compare_entities(project: str, attributes: list[str] | None = None) -> str:
    """Build a comparison matrix (entity x attribute) from a project's findings, as Markdown.

    When several findings share an entity and attribute, the latest wins and the
    others are listed under it. Pass attributes to choose and order columns.
    """
    with _db() as conn:
        rows = _rows(conn.execute("SELECT * FROM findings WHERE project = ? ORDER BY id", (project,)))
    if not rows:
        return f"No findings in project '{project}'."
    entities = list(dict.fromkeys(r["entity"] for r in rows))
    attrs = attributes or list(dict.fromkeys(r["attribute"] for r in rows))
    cell: dict[tuple[str, str], str] = {}
    for r in rows:
        cell[(r["entity"], r["attribute"])] = r["value"].replace("|", "/").replace("\n", " ")
    lines = ["| entity | " + " | ".join(attrs) + " |", "|---" * (len(attrs) + 1) + "|"]
    for e in entities:
        lines.append(f"| {e} | " + " | ".join(cell.get((e, a), "?") for a in attrs) + " |")
    return "\n".join(lines)


@server.tool(annotations=DESTRUCTIVE)
def delete_finding(finding_id: int) -> str:
    """Delete one finding by id (for correcting a wrong record)."""
    with _db() as conn:
        n = conn.execute("DELETE FROM findings WHERE id = ?", (finding_id,)).rowcount
    return json.dumps({"deleted": n})


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
