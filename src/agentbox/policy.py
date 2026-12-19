"""Policy Engine: decides allowed / blocked / needs_approval for every tool call.

Runs on the host, outside the agent's sandbox.

Phase 1 defines only the contract (``Decision``, ``PolicyDecision``,
``PolicyChecker``) and a placeholder that blocks every call. The real engine,
driven by policy.yaml, replaces the placeholder in Phase 4.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from agentbox.model import ToolCallRequest


class Decision(StrEnum):
    ALLOWED = "allowed"
    BLOCKED = "blocked"
    NEEDS_APPROVAL = "needs_approval"


@dataclass(frozen=True)
class PolicyDecision:
    decision: Decision
    reason: str


class PolicyChecker(Protocol):
    def check(self, call: ToolCallRequest) -> PolicyDecision: ...


class PlaceholderPolicy:
    """Blocks everything. Safe default until the real engine exists (Phase 4)."""

    def check(self, call: ToolCallRequest) -> PolicyDecision:
        return PolicyDecision(
            Decision.BLOCKED,
            "tool execution is not implemented yet (Phase 1 placeholder policy blocks all calls)",
        )
