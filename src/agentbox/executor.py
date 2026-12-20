"""Tool Executor: carries out an approved tool call.

``WorkspaceExecutor`` validates the call against the registry, then:

* read_file / write_file -> the agent's ``Workspace`` (safe, race-free path handling)
* shell                  -> parsed into argv, but NOT run: shell execution belongs
                            inside the Docker sandbox (Phase 3) and never on the host.

All refusals and failures come back as error ``ToolResult``s; nothing raises.
"""

from __future__ import annotations

from typing import Protocol

from agentbox.model import ToolCallRequest, ToolResult
from agentbox.tools import READ_FILE, SHELL, WRITE_FILE, ToolArgumentError, parse_command, validate_call
from agentbox.workspace import Workspace, WorkspaceError


class ToolExecutor(Protocol):
    def execute(self, call: ToolCallRequest) -> ToolResult:
        """Run an already-approved call. Should return errors, not raise."""
        ...


class WorkspaceExecutor:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def execute(self, call: ToolCallRequest) -> ToolResult:
        try:
            args = validate_call(call.name, call.args)
            if call.name == READ_FILE:
                return ToolResult(self.workspace.read_text(args["path"]), ok=True)
            if call.name == WRITE_FILE:
                n = self.workspace.write_text(args["path"], args["content"])
                return ToolResult(f"Wrote {n} bytes to {args['path']}", ok=True)
            if call.name == SHELL:
                parse_command(args["command"])
                return ToolResult.error("shell is not available yet: the sandbox is not implemented")
        except (ToolArgumentError, WorkspaceError) as exc:
            return ToolResult.error(str(exc))
        return ToolResult.error(f"tool '{call.name}' has no implementation")
