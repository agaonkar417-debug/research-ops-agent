"""Local tool definition shared by every tool source (built-ins and MCP)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

Handler = Callable[[dict[str, Any]], Awaitable[str]]


class ToolError(Exception):
    """Raised by a handler for a failure Claude should see as an error result."""


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Handler
    writes: bool  # True: a human must approve every call
    source: str = "builtin"  # "builtin", "mcp:<server>"

    def to_api(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}

    def validate(self, args: Any) -> None:
        """Light schema check: object with the required keys and no unknown keys when closed."""
        if not isinstance(args, dict):
            raise ToolError(f"input must be an object, got {type(args).__name__}")
        missing = [k for k in self.input_schema.get("required", []) if k not in args]
        if missing:
            raise ToolError(f"missing required field(s): {', '.join(missing)}")
        if self.input_schema.get("additionalProperties") is False:
            extra = set(args) - set(self.input_schema.get("properties", {}))
            if extra:
                raise ToolError(f"unknown field(s): {', '.join(sorted(extra))}")
