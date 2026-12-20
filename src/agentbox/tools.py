"""Tool Registry: the three tools, their arguments, and argument validation.

``validate_call`` checks a model's tool call against the registry: the tool must
exist, every argument must be present and a string, and no unknown arguments
are allowed.

``parse_command`` turns a ``shell`` command string into an argument list
(argv). AgentBox runs that argv directly, WITHOUT a shell, so ``;``, ``|``,
``&&``, ``>``, ``$(...)`` and the like can never chain or redirect commands.
Unquoted shell operators are rejected outright with a clear message, so an
agent is told why instead of getting confusing results. The allowlist check on
argv[0] belongs to the policy engine (Phase 4).
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Any

READ_FILE = "read_file"
WRITE_FILE = "write_file"
SHELL = "shell"

MAX_COMMAND_LENGTH = 4096
SHELL_OPERATORS = frozenset("();<>|&")


@dataclass(frozen=True)
class ToolSpec:
    name: str
    params: tuple[str, ...]
    description: str


TOOLS: dict[str, ToolSpec] = {
    READ_FILE: ToolSpec(READ_FILE, ("path",), "Read a text file in the workspace."),
    WRITE_FILE: ToolSpec(WRITE_FILE, ("path", "content"), "Create or overwrite a text file in the workspace."),
    SHELL: ToolSpec(SHELL, ("command",), "Run a command with the workspace as working directory."),
}


class ToolArgumentError(ValueError):
    """A tool call is malformed. The message is safe to show the agent."""


def validate_call(name: str, args: Any) -> dict[str, str]:
    """Return the call's arguments if they match the tool's spec; raise otherwise."""
    spec = TOOLS.get(name)
    if spec is None:
        raise ToolArgumentError(f"unknown tool '{name}'; available tools: {', '.join(TOOLS)}")
    if not isinstance(args, dict):
        raise ToolArgumentError(f"{name}: arguments must be an object")
    missing = [p for p in spec.params if p not in args]
    if missing:
        raise ToolArgumentError(f"{name}: missing argument(s): {', '.join(missing)}")
    extra = sorted(set(args) - set(spec.params))
    if extra:
        raise ToolArgumentError(f"{name}: unexpected argument(s): {', '.join(map(str, extra))}")
    wrong = [p for p in spec.params if not isinstance(args[p], str)]
    if wrong:
        raise ToolArgumentError(f"{name}: argument(s) must be strings: {', '.join(wrong)}")
    return {p: args[p] for p in spec.params}


def _unquoted_operator(command: str) -> str | None:
    """Return the first shell operator outside quotes, following POSIX quoting rules."""
    quote: str | None = None
    i = 0
    while i < len(command):
        c = command[i]
        if quote == "'":
            if c == "'":
                quote = None
        elif quote == '"':
            if c == "\\":
                i += 1
            elif c == '"':
                quote = None
        elif c == "\\":
            i += 1
        elif c in ("'", '"'):
            quote = c
        elif c in SHELL_OPERATORS:
            return c
        i += 1
    return None


def parse_command(command: str) -> list[str]:
    """Split a command string into argv, refusing shell syntax that implies a shell."""
    if len(command) > MAX_COMMAND_LENGTH:
        raise ToolArgumentError(f"shell: command too long (limit {MAX_COMMAND_LENGTH} characters)")
    if "\x00" in command:
        raise ToolArgumentError("shell: command contains a NUL byte")
    op = _unquoted_operator(command)
    if op is not None:
        raise ToolArgumentError(
            f"shell: operator '{op}' is not supported; commands run without a shell, "
            "so chaining, pipes and redirection are unavailable"
        )
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ToolArgumentError(f"shell: cannot parse command: {exc}") from None
    if not argv:
        raise ToolArgumentError("shell: command is empty")
    return argv
