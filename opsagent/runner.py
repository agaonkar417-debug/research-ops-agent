"""Wire up tools, MCP server, model client and tracer for one run. Shared by the CLI and the web app."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .agent import DEFAULT_MODEL, Agent, RunResult
from .approval import Approver
from .mcp_bridge import MCPBridge, notebook_server_config
from .tools import file_tools, github_tools
from .tracing import Tracer


@dataclass
class RunConfig:
    model: str = field(default_factory=lambda: os.environ.get("OPSAGENT_MODEL", DEFAULT_MODEL))
    effort: str = "high"
    max_turns: int = 40
    workspace: str = "workspace"
    notebook: str = "notebook.db"
    web_tools: bool = True
    server_fallbacks: bool = True
    mock_script: str | None = None  # path to a scripted-model JSON file (offline demo)


def make_client(cfg: RunConfig):
    if cfg.mock_script:
        from .mock_client import MockClient
        return MockClient.from_file(cfg.mock_script)
    from anthropic import AsyncAnthropic
    return AsyncAnthropic()  # API key, auth token or `ant auth login` profile


async def run_goal(goal: str, cfg: RunConfig, approver: Approver, tracer: Tracer,
                   on_start: Callable[[int], None] | None = None) -> RunResult:
    client = make_client(cfg)
    Path(cfg.workspace).mkdir(parents=True, exist_ok=True)
    async with MCPBridge([notebook_server_config(cfg.notebook)]) as mcp:
        tools = github_tools() + file_tools(cfg.workspace) + await mcp.tools()
        agent = Agent(client, tools, approver, tracer, model=cfg.model, effort=cfg.effort,
                      max_turns=cfg.max_turns, web_tools=cfg.web_tools,
                      server_fallbacks=cfg.server_fallbacks)
        if on_start:
            on_start(len(tools) + (2 if cfg.web_tools else 0))
        return await agent.run(goal)
