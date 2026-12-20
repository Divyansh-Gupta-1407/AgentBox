"""Approval Handler: asks a human whether a tool call may run.

* ``NoApprover`` always denies. It is used for non-interactive runs, so an
  approval-required tool is never executed when nobody is there to approve it.
* ``TerminalApprover`` prompts on the terminal and waits for y/N. If nobody
  answers within the timeout, the call is denied. Prompts are serialised with a
  lock so that concurrent agents never interleave their questions.

Security: the tool call's arguments are shown JSON-escaped (``ensure_ascii``),
so an agent cannot embed terminal control sequences to disguise what it is
asking for.
"""

from __future__ import annotations

import json
import select
import sys
import threading
import time
from dataclasses import dataclass
from typing import Protocol, TextIO

from agentbox.model import ToolCallRequest

APPROVAL_TIMEOUT = 60.0
_MAX_SHOWN_ARGS = 2000


@dataclass(frozen=True)
class ApprovalResult:
    approved: bool
    approver: str
    reason: str


class Approver(Protocol):
    def request(self, call: ToolCallRequest, reason: str, timeout: float, label: str = "") -> ApprovalResult: ...


class NoApprover:
    def request(self, call: ToolCallRequest, reason: str, timeout: float, label: str = "") -> ApprovalResult:
        return ApprovalResult(False, "none", "no human approver is available (non-interactive run)")


class TerminalApprover:
    def __init__(self, input_stream: TextIO | None = None, output_stream: TextIO | None = None) -> None:
        self._in = input_stream if input_stream is not None else sys.stdin
        self._out = output_stream if output_stream is not None else sys.stderr
        self._lock = threading.Lock()

    def request(self, call: ToolCallRequest, reason: str, timeout: float, label: str = "") -> ApprovalResult:
        deadline = time.monotonic() + max(0.0, timeout)
        if not self._lock.acquire(timeout=max(0.0, timeout)):
            return ApprovalResult(False, "terminal", "timed out waiting for another approval prompt")
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ApprovalResult(False, "terminal", "no time left to ask for approval")
            args = json.dumps(call.args, ensure_ascii=True)
            if len(args) > _MAX_SHOWN_ARGS:
                args = args[:_MAX_SHOWN_ARGS] + "...(truncated)"
            tag = f" {label}" if label else ""
            self._out.write(
                f"\n[approval needed]{tag} tool={json.dumps(call.name, ensure_ascii=True)} args={args}\n"
                f"  policy: {reason}\n"
                f"  Approve? [y/N] (auto-deny in {remaining:.0f}s): "
            )
            self._out.flush()
            ready, _, _ = select.select([self._in], [], [], remaining)
            if not ready:
                self._out.write("\n  no answer; denied\n")
                return ApprovalResult(False, "terminal", "no answer before the approval timeout")
            line = self._in.readline()
            if not line:
                return ApprovalResult(False, "terminal", "input closed; denied")
            if line.strip().lower() in ("y", "yes"):
                return ApprovalResult(True, "terminal", "approved by human")
            return ApprovalResult(False, "terminal", "denied by human")
        finally:
            self._lock.release()


def make_approver(mode: str) -> Approver:
    """auto: prompt if stdin is a terminal, else deny. prompt: always read stdin. deny: never approve."""
    if mode == "deny":
        return NoApprover()
    if mode == "prompt":
        return TerminalApprover()
    if mode == "auto":
        return TerminalApprover() if sys.stdin.isatty() else NoApprover()
    raise ValueError(f"unknown approval mode '{mode}' (use auto, prompt or deny)")
