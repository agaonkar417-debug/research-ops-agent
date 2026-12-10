"""Connect to MCP servers over stdio and expose their tools as local Tools.

A tool counts as a write (needs approval) unless the server marks it
``readOnlyHint: true``. Unannotated tools are treated as writes, the safe default.
"""

from __future__ import annotations

import os
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from .tools.base import Tool, ToolError


@dataclass
class MCPServerConfig:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


def notebook_server_config(db_path: str) -> MCPServerConfig:
    return MCPServerConfig(
        name="notebook",
        command=sys.executable,
        args=["-m", "opsagent.mcp_server.notebook_server"],
        env={"NOTEBOOK_DB": os.path.abspath(db_path)},
    )


def _result_text(result) -> str:
    parts = []
    for c in getattr(result, "content", None) or []:
        parts.append(c.text if getattr(c, "type", "") == "text" else f"[{getattr(c, 'type', '?')} content]")
    return "\n".join(parts)


class MCPBridge:
    def __init__(self, servers: list[MCPServerConfig]):
        self.servers = servers
        self._stack = AsyncExitStack()
        self.sessions: dict[str, ClientSession] = {}

    async def __aenter__(self) -> "MCPBridge":
        for cfg in self.servers:
            params = StdioServerParameters(command=cfg.command, args=cfg.args,
                                           env={**os.environ, **cfg.env})
            read, write = await self._stack.enter_async_context(stdio_client(params))
            session = await self._stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self.sessions[cfg.name] = session
        return self

    async def __aexit__(self, *exc) -> None:
        await self._stack.aclose()

    async def tools(self) -> list[Tool]:
        out: list[Tool] = []
        for server_name, session in self.sessions.items():
            listed = await session.list_tools()
            for t in listed.tools:
                ann = t.annotations
                read_only = bool(ann and ann.read_only_hint)
                destructive = bool(ann and ann.destructive_hint)
                desc = (t.description or "").strip()
                if not read_only:
                    desc += " WRITE: needs human approval." + (" Destructive." if destructive else "")
                out.append(Tool(
                    name=f"{server_name}__{t.name}",
                    description=desc,
                    input_schema=t.input_schema or {"type": "object", "properties": {}},
                    handler=self._make_handler(session, t.name),
                    writes=not read_only,
                    source=f"mcp:{server_name}",
                ))
        return out

    @staticmethod
    def _make_handler(session: ClientSession, tool_name: str):
        async def call(args: dict) -> str:
            result = await session.call_tool(tool_name, args)
            text = _result_text(result)
            if getattr(result, "is_error", False):
                raise ToolError(text or "MCP tool returned an error")
            return text
        return call
