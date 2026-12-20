"""Trace Recorder: records every step and writes trace.json.

Trace layout (required fields first; everything else is extra and allowed):

    {
      "status": "completed | budget_exceeded | stopped | error",
      "status_reason": "why the run ended",
      "steps": [
        {"step": 1, "type": "llm", "output": "...", "turn": 1, "time": 0.004},
        {"step": 2, "type": "tool_call", "tool": "...", "args": {...}, "turn": 2, "call_id": 1, "time": ...},
        {"step": 3, "type": "policy_decision", "decision": "...", "reason": "...", "turn": 2, "call_id": 1, ...},
        {"step": 4, "type": "approval", "approved": false, "approver": "none", "reason": "...", ...},   # only for needs_approval
        {"step": 5, "type": "tool_result", "result": "...", "tool": "...", "ok": true, "executed": true,
         "duration_seconds": 0.2, "details": {...}, "turn": 2, "call_id": 1, ...},
        {"step": 6, "type": "budget_exceeded" | "error", ...}
      ],
      "run": {...}, "policy": {...}, "budget": {...}, "warnings": [...], "summary": {...}
    }

* ``turn``: the script turn (1-based) that produced the step. This links an
  action back to the model output that caused it.
* ``call_id``: shared by every step of one tool call.
* ``time``: seconds since the run started (monotonic clock).
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)
_LOG_FIELD_CHARS = 160


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=True)
    text = text.encode("unicode_escape").decode("ascii")  # keep log lines on one line, no control chars
    return text if len(text) <= _LOG_FIELD_CHARS else text[:_LOG_FIELD_CHARS] + "..."


class TraceRecorder:
    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        started_at: float | None = None,
        label: str = "",
    ) -> None:
        self.status: str | None = None
        self.status_reason: str | None = None
        self.steps: list[dict[str, Any]] = []
        self.metadata: dict[str, Any] = {}
        self._clock = clock
        self._start = clock() if started_at is None else started_at
        self._label = label

    def elapsed(self) -> float:
        return self._clock() - self._start

    def add(self, step_type: str, **fields: Any) -> dict[str, Any]:
        step = {"step": len(self.steps) + 1, "type": step_type, **fields, "time": round(self.elapsed(), 3)}
        self.steps.append(step)
        if log.isEnabledFor(logging.DEBUG):
            shown = " ".join(f"{k}={_short(v)}" for k, v in fields.items())
            log.debug("%s[step %d] %s %s", f"{self._label} " if self._label else "", step["step"], step_type, shown)
        return step

    def finish(self, status: str, reason: str) -> None:
        self.status = status
        self.status_reason = reason

    def summary(self) -> dict[str, int]:
        def count(step_type: str, **match: Any) -> int:
            return sum(
                1 for s in self.steps
                if s["type"] == step_type and all(s.get(k) == v for k, v in match.items())
            )

        return {
            "llm_outputs": count("llm"),
            "tool_calls": count("tool_call"),
            "allowed": count("policy_decision", decision="allowed"),
            "blocked": count("policy_decision", decision="blocked"),
            "needs_approval": count("policy_decision", decision="needs_approval"),
            "approved": count("approval", approved=True),
            "executed": count("tool_result", executed=True),
            "failed_results": count("tool_result", ok=False),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "status_reason": self.status_reason,
            "steps": self.steps,
            **self.metadata,
            "summary": self.summary(),
        }

    def write(self, path: Path) -> None:
        """Write via a temp file + rename, so a crash never leaves half a trace."""
        path = Path(path)
        fd, tmp = tempfile.mkstemp(dir=path.parent or ".", prefix=".trace-", suffix=".tmp")
        try:
            # backslashreplace: a character UTF-8 cannot encode becomes a \uXXXX
            # JSON escape instead of crashing the write (defence in depth).
            with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as fh:
                json.dump(self.to_dict(), fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
