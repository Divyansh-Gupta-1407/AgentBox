"""Tool Executor: carries out an approved tool call inside the agent's sandbox.

Phase 1 defines only the interface the runtime calls. The implementation
arrives in Phase 2 (tools, workspace) and Phase 3 (Docker).
"""

from __future__ import annotations

from typing import Protocol

from agentbox.model import ToolCallRequest, ToolResult


class ToolExecutor(Protocol):
    def execute(self, call: ToolCallRequest) -> ToolResult:
        """Run an already-approved call. Should return errors, not raise."""
        ...
