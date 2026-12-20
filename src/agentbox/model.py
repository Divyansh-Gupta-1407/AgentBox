"""Scripted Model, behind a generic Model interface.

The runtime only ever asks one question: ``model.next_turn(history)``, meaning
"given everything so far, what do you do next?". The answer is a text output, a
tool call request, or ``None`` (finished).

``ScriptedModel`` answers from the task file and ignores ``history``: the
assignment says the script does not react to tool results. A real LLM would
implement the same method by turning ``history`` (including the ``ToolResult``
entries) into chat messages, calling its API, and mapping the reply back to a
``TextOutput`` or ``ToolCallRequest``. The runtime would not change.
"""

from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from agentbox.config import Turn


@dataclass(frozen=True)
class TextOutput:
    """The model said something."""

    text: str


@dataclass(frozen=True)
class ToolCallRequest:
    """The model asked to call a tool. Name and args are untrusted."""

    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolResult:
    """What the agent is told after a tool call (success, block or failure).

    ``details`` is structured information for the trace only (exit code,
    timeout, bytes written...). It is not part of what the model sees.
    """

    output: str
    ok: bool
    details: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def error(cls, message: str) -> ToolResult:
        return cls(output=f"ERROR: {message}", ok=False)


ModelTurn = TextOutput | ToolCallRequest
HistoryItem = TextOutput | ToolCallRequest | ToolResult


class Model(ABC):
    @abstractmethod
    def next_turn(self, history: Sequence[HistoryItem]) -> ModelTurn | None:
        """Return the next turn, or None when the model is done."""


class ScriptedModel(Model):
    def __init__(self, script: Sequence[Turn]) -> None:
        self._script = list(script)
        self._position = 0

    def next_turn(self, history: Sequence[HistoryItem]) -> ModelTurn | None:
        if self._position >= len(self._script):
            return None
        turn = self._script[self._position] 
        self._position += 1
        if turn.tool_call is not None:
            # Deep copy so nothing downstream can mutate the script's data.
            return ToolCallRequest(turn.tool_call.name, copy.deepcopy(turn.tool_call.args))
        return TextOutput(turn.text or "")
