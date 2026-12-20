"""Policy Engine: decides allowed / blocked / needs_approval for every tool call.

Runs on the host, outside the agent's sandbox. ``PolicyEngine.check`` applies
these checks in order. The first failure BLOCKS the call, with a specific reason:

1. the tool exists in the registry
2. the tool is listed in ``tools.allowed``
3. the arguments match the tool's spec
4. read_file / write_file: the path passes the workspace path rules
   (no absolute paths, no ``..``). The workspace re-checks when it opens the file.
5. shell: the command parses (no shell operators); argv[0] is a bare name
   listed in ``tools.shell.allowed_commands``; and it is not a program that
   launches other programs (which would bypass the allowlist)

Only when every check has passed is the decision ``needs_approval`` (the tool
is in ``tools.require_approval``) or ``allowed``. "Allowed" is never recorded
before the checks run.

Known limit, by design: allowlisting an interpreter (python3, sh, awk, ...)
grants arbitrary code execution INSIDE the sandbox. The container, not the
policy, is the boundary that protects the host.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from agentbox.config import Policy, unknown_policy_fields
from agentbox.model import ToolCallRequest
from agentbox.tools import READ_FILE, SHELL, TOOLS, WRITE_FILE, ToolArgumentError, parse_command, validate_call
from agentbox.workspace import WorkspaceError, split_path

# Programs whose purpose is to run another program given in their arguments.
COMMAND_LAUNCHERS = frozenset({
    "env", "xargs", "nice", "nohup", "timeout", "stdbuf", "setsid", "time", "ionice", "chrt",
    "taskset", "flock", "watch", "sudo", "su", "doas", "runuser", "busybox", "chroot", "unshare",
    "nsenter", "strace", "ltrace", "script", "parallel", "exec", "command", "builtin",
})
FIND_EXEC_OPTIONS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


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


def _blocked(reason: str) -> PolicyDecision:
    return PolicyDecision(Decision.BLOCKED, reason)


class PolicyEngine:
    def __init__(self, policy: Policy) -> None:
        self.allowed_tools = frozenset(policy.tools.allowed)
        self.approval_tools = frozenset(policy.tools.require_approval)
        self.allowed_commands = frozenset(policy.tools.shell.allowed_commands)

    def check(self, call: ToolCallRequest) -> PolicyDecision:
        name = call.name
        if name not in TOOLS:
            return _blocked(f"unknown tool '{name}'; available tools: {', '.join(TOOLS)}")
        if name not in self.allowed_tools:
            return _blocked(f"tool '{name}' is not in tools.allowed")
        try:
            args = validate_call(name, call.args)
        except ToolArgumentError as exc:
            return _blocked(f"invalid arguments: {exc}")

        detail = ""
        if name in (READ_FILE, WRITE_FILE):
            try:
                split_path(args["path"])
            except WorkspaceError as exc:
                return _blocked(f"path rejected: {exc}")
        elif name == SHELL:
            problem, program = self._check_command(args["command"])
            if problem:
                return _blocked(problem)
            detail = f"; command '{program}' is in tools.shell.allowed_commands"

        if name in self.approval_tools:
            return PolicyDecision(
                Decision.NEEDS_APPROVAL,
                f"all checks passed{detail}; '{name}' is listed in tools.require_approval",
            )
        return PolicyDecision(Decision.ALLOWED, f"tool '{name}' is in tools.allowed{detail}")

    def _check_command(self, command: str) -> tuple[str | None, str]:
        """Return (reason it is blocked or None, program name)."""
        try:
            argv = parse_command(command)
        except ToolArgumentError as exc:
            return str(exc), ""
        program = argv[0]
        if "/" in program:
            return (
                f"command '{program}' is a path; only bare command names from "
                "tools.shell.allowed_commands may be run",
                program,
            )
        if program not in self.allowed_commands:
            allowed = ", ".join(sorted(self.allowed_commands)) or "none"
            return f"command '{program}' is not in tools.shell.allowed_commands (allowed: {allowed})", program
        if program in COMMAND_LAUNCHERS:
            return f"command '{program}' runs other programs, which would bypass allowed_commands", program
        if program == "find" and FIND_EXEC_OPTIONS.intersection(argv[1:]):
            return "find with -exec/-execdir/-ok/-okdir runs other programs, which would bypass allowed_commands", program
        return None, program


def policy_warnings(policy: Policy) -> list[str]:
    """Things in a policy that are probably mistakes. They never grant anything."""
    warnings = [f"unknown policy field ignored: {f}" for f in unknown_policy_fields(policy)]
    for field_name, tools in (("tools.allowed", policy.tools.allowed),
                              ("tools.require_approval", policy.tools.require_approval)):
        warnings += [f"{field_name} lists unknown tool '{t}'" for t in tools if t not in TOOLS]
    warnings += [
        f"'{t}' is in tools.require_approval but not tools.allowed, so it is always blocked"
        for t in policy.tools.require_approval
        if t in TOOLS and t not in policy.tools.allowed
    ]
    return warnings
