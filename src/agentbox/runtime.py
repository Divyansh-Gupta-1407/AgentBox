"""Agent Runtime: drives the loop of model turn -> policy -> execute -> trace.

For each turn the model produces:

* text      -> one ``llm`` step
* tool call -> ``tool_call``, ``policy_decision`` and ``tool_result`` steps.
  The call only reaches the executor if the decision is ``allowed``.

Robustness rules:

* A blocked, refused or failed tool call becomes an error ``ToolResult``. The
  run continues.
* If the policy check itself raises, the call is BLOCKED (fail closed).
* If the executor raises, the call becomes an error result. The run continues.
* Ctrl-C ends the run as ``stopped``. A failure of the runtime or the model ends
  it as ``error``. Either way a trace is still produced.

Budgets (Phase 4) and the approval handler (Phase 4) will hook into
``_handle_tool_call``.
"""

from __future__ import annotations

import copy
import logging
from enum import StrEnum

from agentbox.executor import ToolExecutor
from agentbox.model import HistoryItem, Model, TextOutput, ToolCallRequest, ToolResult
from agentbox.policy import Decision, PolicyChecker, PolicyDecision
from agentbox.trace import TraceRecorder

log = logging.getLogger(__name__)


class RunStatus(StrEnum):
    COMPLETED = "completed"
    BUDGET_EXCEEDED = "budget_exceeded"
    STOPPED = "stopped"
    ERROR = "error"

    
class AgentRuntime:
    def __init__(
        self,
        model: Model,
        policy: PolicyChecker,
        recorder: TraceRecorder,
        executor: ToolExecutor | None = None,
    ) -> None:
        self.model = model
        self.policy = policy
        self.recorder = recorder
        self.executor = executor

    def run(self) -> RunStatus:
        history: list[HistoryItem] = []
        try:
            while (turn := self.model.next_turn(history)) is not None:
                history.append(turn)
                if isinstance(turn, TextOutput):
                    self.recorder.add("llm", output=turn.text)
                else:
                    history.append(self._handle_tool_call(turn))
            status = RunStatus.COMPLETED
        except KeyboardInterrupt:
            self.recorder.add("error", message="run interrupted by user")
            status = RunStatus.STOPPED
        except Exception as exc:
            log.exception("run failed")
            self.recorder.add("error", message=f"internal error: {type(exc).__name__}: {exc}")
            status = RunStatus.ERROR
        self.recorder.status = status.value
        return status

    def _handle_tool_call(self, call: ToolCallRequest) -> ToolResult:
        self.recorder.add("tool_call", tool=call.name, args=copy.deepcopy(call.args))

        decision = self._decide(call)
        self.recorder.add(
            "policy_decision", decision=decision.decision.value, reason=decision.reason
        )

        if decision.decision is Decision.ALLOWED:
            result = self._execute(call)
        elif decision.decision is Decision.NEEDS_APPROVAL:
            result = ToolResult.error(
                f"not executed: '{call.name}' requires human approval and no approver is available"
            )
        else:
            result = ToolResult.error(f"blocked by policy: {decision.reason}")

        self.recorder.add("tool_result", tool=call.name, ok=result.ok, result=result.output)
        return result

    def _decide(self, call: ToolCallRequest) -> PolicyDecision:
        try:
            decision = self.policy.check(call)
        except Exception as exc:
            log.exception("policy check failed")
            return PolicyDecision(
                Decision.BLOCKED, f"policy check failed ({type(exc).__name__}); blocked (fail closed)"
            )
        if not isinstance(decision, PolicyDecision):
            return PolicyDecision(Decision.BLOCKED, "policy returned no valid decision; blocked")
        return decision

    def _execute(self, call: ToolCallRequest) -> ToolResult:
        if self.executor is None:
            return ToolResult.error("no tool executor is configured")
        try:
            return self.executor.execute(call)
        except Exception as exc:
            log.exception("tool execution failed")
            return ToolResult.error(f"tool '{call.name}' failed: {type(exc).__name__}")
