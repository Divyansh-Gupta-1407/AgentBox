"""Budget Manager: enforces max_tool_calls and wall-clock max_seconds.

* ``count_tool_call`` is called for EVERY tool call the model makes, before the
  policy check, so blocked and failing calls count too. With max_tool_calls=N,
  calls 1..N proceed and call N+1 ends the run as ``budget_exceeded``.
* Time is measured with a monotonic clock (immune to system clock changes)
  from the start of the run. ``time_left`` bounds every blocking step: shell
  timeouts, container start-up and approval waits. The runtime also checks
  ``time_exceeded`` before every turn and after every tool call.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any


class Budget:
    def __init__(
        self,
        max_tool_calls: int,
        max_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        started_at: float | None = None,
    ) -> None:
        self.max_tool_calls = max_tool_calls
        self.max_seconds = float(max_seconds)
        self._clock = clock
        self._start = clock() if started_at is None else started_at
        self.tool_calls = 0

    def elapsed(self) -> float:
        return self._clock() - self._start

    def time_left(self) -> float:
        return max(0.0, self.max_seconds - self.elapsed())

    def time_exceeded(self) -> bool:
        return self.elapsed() >= self.max_seconds

    def count_tool_call(self) -> bool:
        """Count one tool call. Return False if it goes over max_tool_calls."""
        self.tool_calls += 1
        return self.tool_calls <= self.max_tool_calls

    def summary(self) -> dict[str, Any]:
        return {
            "max_tool_calls": self.max_tool_calls,
            "tool_calls": self.tool_calls,
            "max_seconds": self.max_seconds,
            "elapsed_seconds": round(self.elapsed(), 3),
        }
