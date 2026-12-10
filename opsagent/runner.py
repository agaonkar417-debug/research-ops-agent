"""Wire up tools, MCP server, model client and tracer for one run. Shared by the CLI and the web app."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .agent import DEFAULT_MODEL, Agent, RunResult
from .approval import Approver
from .mcp_bridge import MCPBridge, notebook_server_config
from .tools import file_tools, github_tools, web_tools_local
from .tracing import Tracer


def pick_provider(requested: str = "auto") -> str:
    """anthropic or gemini. auto: Claude when Anthropic credentials are set, else Gemini when a Gemini key is."""
    requested = requested or os.environ.get("OPSAGENT_PROVIDER", "auto")
    if requested != "auto":
        return requested
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "anthropic"
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    return "anthropic"  # may still work through an `ant auth login` profile


@dataclass
class RunConfig:
    provider: str = field(default_factory=lambda: os.environ.get("OPSAGENT_PROVIDER", "auto"))
    model: str | None = field(default_factory=lambda: os.environ.get("OPSAGENT_MODEL") or None)
    effort: str = "high"
    max_turns: int = 40
    workspace: str = "workspace"
    notebook: str = "notebook.db"
    web_tools: bool = True
    server_fallbacks: bool = True
    mock_script: str | None = None  # path to a scripted-model JSON file (offline demo)


def resolve(cfg: RunConfig) -> RunConfig:
    """Fill in provider-dependent defaults."""
    cfg.provider = pick_provider(cfg.provider)
    if cfg.provider == "gemini":
        from .gemini_client import DEFAULT_GEMINI_MODEL
        cfg.model = cfg.model or DEFAULT_GEMINI_MODEL
        cfg.web_tools = False  # Anthropic server tools; fetch_url stands in
        cfg.server_fallbacks = False
        if cfg.max_turns == 40:  # Gemini tends to make one tool call per turn: give it more room
            cfg.max_turns = 80
    else:
        cfg.model = cfg.model or DEFAULT_MODEL
    return cfg


def make_client(cfg: RunConfig):
    if cfg.mock_script:
        from .mock_client import MockClient
        return MockClient.from_file(cfg.mock_script)
    if cfg.provider == "gemini":
        from .gemini_client import GeminiClient
        return GeminiClient()
    from anthropic import AsyncAnthropic
    return AsyncAnthropic()  # API key, auth token or `ant auth login` profile


async def run_goal(goal: str, cfg: RunConfig, approver: Approver, tracer: Tracer,
                   on_start: Callable[[int], None] | None = None) -> RunResult:
    cfg = resolve(cfg)
    client = make_client(cfg)
    Path(cfg.workspace).mkdir(parents=True, exist_ok=True)
    async with MCPBridge([notebook_server_config(cfg.notebook)]) as mcp:
        tools = github_tools() + file_tools(cfg.workspace) + await mcp.tools()
        if not cfg.web_tools:
            tools += web_tools_local()
        agent = Agent(client, tools, approver, tracer, model=cfg.model, effort=cfg.effort,
                      max_turns=cfg.max_turns, web_tools=cfg.web_tools,
                      server_fallbacks=cfg.server_fallbacks)
        if on_start:
            on_start(len(tools) + (2 if cfg.web_tools else 0))
        return await agent.run(goal)
