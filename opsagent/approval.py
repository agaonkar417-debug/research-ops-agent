"""Human approval for write actions.

Before any tool marked ``writes=True`` runs, the agent asks an Approver. The
decision (and how long the human took) is recorded in the trace.
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass
from typing import Protocol


@dataclass
class Decision:
    approved: bool
    reason: str = ""
    by: str = "human"


class Approver(Protocol):
    async def decide(self, tool_name: str, args: dict, rationale: str) -> Decision: ...


class CLIApprover:
    """Ask on the terminal. Answers: y (yes), n (no, with optional reason), a (yes to all calls of this tool)."""

    def __init__(self, stream_in=None, stream_out=None):
        self.inp = stream_in or sys.stdin
        self.out = stream_out or sys.stderr
        self.always: set[str] = set()

    async def decide(self, tool_name: str, args: dict, rationale: str) -> Decision:
        if tool_name in self.always:
            return Decision(True, "approved earlier for all calls of this tool", by="human (standing)")
        o = self.out
        print("\n" + "=" * 70, file=o)
        print(f"APPROVAL NEEDED: {tool_name}", file=o)
        if rationale:
            print(f"Why: {rationale.strip()[:600]}", file=o)
        print(json.dumps(args, indent=2, ensure_ascii=False)[:4000], file=o)
        print("Approve? [y]es / [n]o / [a]lways for this tool: ", end="", file=o, flush=True)
        answer = (await asyncio.to_thread(self.inp.readline)).strip().lower()
        if answer in {"a", "always"}:
            self.always.add(tool_name)
            return Decision(True, "approved for all calls of this tool")
        if answer in {"y", "yes"}:
            return Decision(True)
        reason = ""
        if answer not in {"", "n", "no"}:
            reason = answer  # anything else is taken as the reason for declining
        else:
            print("Reason for declining (optional, sent to the agent): ", end="", file=o, flush=True)
            reason = (await asyncio.to_thread(self.inp.readline)).strip()
        return Decision(False, reason or "declined by the user")


class AutoApprover:
    """Approve everything. For trusted, sandboxed runs only (--yes)."""

    async def decide(self, tool_name, args, rationale):
        return Decision(True, "auto-approved (--yes)", by="policy")


class DenyAllApprover:
    """Decline every write: a dry run that still shows what the agent would have done (--dry-run)."""

    async def decide(self, tool_name, args, rationale):
        return Decision(False, "dry run: writes are disabled; describe the action instead", by="policy")
