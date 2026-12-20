"""Tool Executor: carries out an approved tool call.

``WorkspaceExecutor`` validates the call against the registry, then:

* read_file / write_file -> the agent's ``Workspace`` on the host (safe,
  race-free path handling)
* shell                  -> parsed into argv and run inside the agent's Docker
                            sandbox. Never on the host: with no sandbox, shell
                            is refused.

All refusals and failures come back as error ``ToolResult``s; nothing raises.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from agentbox.model import ToolCallRequest, ToolResult
from agentbox.sandbox import MAX_OUTPUT_BYTES, DockerSandbox, SandboxError
from agentbox.tools import READ_FILE, SHELL, WRITE_FILE, ToolArgumentError, parse_command, validate_call
from agentbox.workspace import Workspace, WorkspaceError

DEFAULT_SHELL_TIMEOUT = 30.0  # only used when no run budget is supplied


class ToolExecutor(Protocol):
    def execute(self, call: ToolCallRequest) -> ToolResult:
        """Run an already-approved call. Should return errors, not raise."""
        ...


class WorkspaceExecutor:
    def __init__(
        self,
        workspace: Workspace,
        sandbox: DockerSandbox | None = None,
        shell_timeout: float = DEFAULT_SHELL_TIMEOUT,
        time_left: Callable[[], float] | None = None,
    ) -> None:
        self.workspace = workspace
        self.sandbox = sandbox
        self.shell_timeout = shell_timeout
        self.time_left = time_left  # remaining run budget; bounds every shell call

    def execute(self, call: ToolCallRequest) -> ToolResult:
        try:
            args = validate_call(call.name, call.args)
            if call.name == READ_FILE:
                return ToolResult(self.workspace.read_text(args["path"]), ok=True)
            if call.name == WRITE_FILE:
                n = self.workspace.write_text(args["path"], args["content"])
                return ToolResult(f"Wrote {n} bytes to {args['path']}", ok=True, details={"bytes_written": n})
            if call.name == SHELL:
                return self._shell(parse_command(args["command"]))
        except (ToolArgumentError, WorkspaceError) as exc:
            return ToolResult.error(str(exc))
        return ToolResult.error(f"tool '{call.name}' has no implementation")

    def _shell(self, argv: list[str]) -> ToolResult:
        if self.sandbox is None:
            return ToolResult.error("shell is not available: no sandbox is configured")
        timeout = self.shell_timeout if self.time_left is None else self.time_left()
        if timeout <= 0:
            return ToolResult.error("not run: the time budget is used up")
        try:
            res = self.sandbox.run(argv, timeout=timeout)
        except SandboxError as exc:
            return ToolResult.error(f"shell failed: {exc}")
        details = {
            "argv": argv,
            "exit_code": res.exit_code,
            "timed_out": res.timed_out,
            "truncated": res.truncated,
            "timeout_seconds": round(timeout, 3),
        }
        text = res.output
        if res.truncated:
            text += f"\n[output truncated to {MAX_OUTPUT_BYTES} bytes]"
        if res.timed_out:
            return ToolResult(text + f"\n[timed out after {timeout:.1f}s; process killed]", ok=False, details=details)
        if res.exit_code != 0:
            return ToolResult(text + f"\n[exit code {res.exit_code}]", ok=False, details=details)
        return ToolResult(text, ok=True, details=details)
