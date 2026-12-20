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
* Ctrl-C, or a set ``stop_event`` (checked before every turn), ends the run
  as ``stopped``. A failure of the runtime or the model ends it as ``error``.
  Either way a trace is still produced.

Budgets: every tool call is counted BEFORE the policy check (blocked calls
count). The call that goes over ``max_tool_calls`` is recorded as blocked and
the run ends as ``budget_exceeded``. Wall-clock time is checked before every
turn and after every tool call. Blocking work (shell, approval waits) is
bounded by the time left, so the run cannot overrun by more than clean-up time.

Approval: a ``needs_approval`` decision goes to the approver, and the answer is
recorded as an ``approval`` step. The call runs only if it was approved. If the
approver fails, the call is denied (fail closed).

Below the runtime class:

* ``run_agent`` does everything for one agent: load the files, create the
  workspace and sandbox, run, clean up, write the trace.
* ``run_agents_concurrently`` runs several agents at once. Agents share no
  state: each has its own workspace, container, model, recorder and trace file.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path

from agentbox import __version__
from agentbox.approval import APPROVAL_TIMEOUT, ApprovalResult, Approver, NoApprover
from agentbox.budget import Budget
from agentbox.config import ConfigError, Policy, load_policy, load_task
from agentbox.executor import ToolExecutor, WorkspaceExecutor
from agentbox.model import HistoryItem, Model, ScriptedModel, TextOutput, ToolCallRequest, ToolResult
from agentbox.policy import Decision, PolicyChecker, PolicyDecision, PolicyEngine, policy_warnings
from agentbox.sandbox import DockerSandbox, SandboxError, stop_all
from agentbox.trace import TraceRecorder
from agentbox.workspace import Workspace, WorkspaceError

log = logging.getLogger(__name__)


class RunStatus(StrEnum):
    COMPLETED = "completed"
    BUDGET_EXCEEDED = "budget_exceeded"
    STOPPED = "stopped"
    ERROR = "error"


class _BudgetExceeded(Exception):
    def __init__(self, limit: str, reason: str) -> None:
        super().__init__(reason)
        self.limit = limit

    
class AgentRuntime:
    def __init__(
        self,
        model: Model,
        policy: PolicyChecker,
        recorder: TraceRecorder,
        executor: ToolExecutor | None = None,
        stop_event: threading.Event | None = None,
        budget: Budget | None = None,
        approver: Approver | None = None,
        label: str = "",
    ) -> None:
        self.model = model
        self.policy = policy
        self.recorder = recorder
        self.executor = executor
        self.stop_event = stop_event
        self.budget = budget
        self.approver = approver if approver is not None else NoApprover()
        self.label = label
        self._turn = 0  # script turn currently being handled (1-based)
        self._call_id = 0

    def run(self) -> RunStatus:
        history: list[HistoryItem] = []
        try:
            status = RunStatus.COMPLETED
            reason = ""
            while True:
                if self.stop_event is not None and self.stop_event.is_set():
                    status, reason = RunStatus.STOPPED, "run stopped by request"
                    self.recorder.add("error", message=reason)
                    break
                self._check_time()
                turn = self.model.next_turn(history)
                if turn is None:
                    reason = f"script finished after {self._turn} turn(s)"
                    break
                self._turn += 1
                history.append(turn)
                if isinstance(turn, TextOutput):
                    self.recorder.add("llm", output=turn.text, turn=self._turn)
                else:
                    history.append(self._handle_tool_call(turn))
        except _BudgetExceeded as exc:
            status, reason = RunStatus.BUDGET_EXCEEDED, str(exc)
            self.recorder.add("budget_exceeded", budget=exc.limit, reason=reason, turn=self._turn)
        except KeyboardInterrupt:
            status, reason = RunStatus.STOPPED, "run interrupted (Ctrl-C or SIGTERM)"
            self.recorder.add("error", message=reason)
        except Exception as exc:
            log.exception("run failed")
            status, reason = RunStatus.ERROR, f"internal error: {type(exc).__name__}: {exc}"
            self.recorder.add("error", message=reason)
        self.recorder.finish(status.value, reason)
        return status

    def _check_time(self) -> None:
        if self.budget is not None and self.budget.time_exceeded():
            raise _BudgetExceeded(
                "max_seconds",
                f"wall-clock budget of {self.budget.max_seconds:g}s used up "
                f"(elapsed {self.budget.elapsed():.1f}s)",
            )

    def _handle_tool_call(self, call: ToolCallRequest) -> ToolResult:
        self._call_id += 1
        link = {"turn": self._turn, "call_id": self._call_id}  # ties this call's steps together
        self.recorder.add("tool_call", tool=call.name, args=copy.deepcopy(call.args), **link)

        # Count first: every model-issued call uses budget, whatever happens to it.
        if self.budget is not None and not self.budget.count_tool_call():
            reason = (
                f"tool call budget exhausted: this is call {self.budget.tool_calls}, "
                f"max_tool_calls is {self.budget.max_tool_calls}"
            )
            self.recorder.add(
                "policy_decision", decision=Decision.BLOCKED.value, reason=reason, budget_exceeded=True, **link
            )
            self._record_result(call, ToolResult.error(reason), None, link)
            raise _BudgetExceeded("max_tool_calls", reason)

        decision = self._decide(call)
        self.recorder.add(
            "policy_decision", decision=decision.decision.value, reason=decision.reason, **link
        )

        duration: float | None = None  # set only when the tool actually ran
        if decision.decision is Decision.ALLOWED:
            result, duration = self._timed_execute(call)
        elif decision.decision is Decision.NEEDS_APPROVAL:
            approval = self._ask_approval(call, decision.reason)
            self.recorder.add(
                "approval", approved=approval.approved, approver=approval.approver, reason=approval.reason, **link
            )
            if approval.approved:
                result, duration = self._timed_execute(call)
            else:
                result = ToolResult.error(f"not executed: approval denied ({approval.reason})")
        else:
            result = ToolResult.error(f"blocked by policy: {decision.reason}")

        self._record_result(call, result, duration, link)
        self._check_time()
        return result

    def _record_result(
        self, call: ToolCallRequest, result: ToolResult, duration: float | None, link: dict[str, int]
    ) -> None:
        extra: dict[str, object] = {"executed": duration is not None}
        if duration is not None:
            extra["duration_seconds"] = round(duration, 3)
        if result.details:
            extra["details"] = copy.deepcopy(result.details)
        self.recorder.add("tool_result", result=result.output, tool=call.name, ok=result.ok, **extra, **link)

    def _timed_execute(self, call: ToolCallRequest) -> tuple[ToolResult, float]:
        start = time.monotonic()
        result = self._execute(call)
        return result, time.monotonic() - start

    def _ask_approval(self, call: ToolCallRequest, reason: str) -> ApprovalResult:
        timeout = APPROVAL_TIMEOUT
        if self.budget is not None:
            timeout = min(timeout, self.budget.time_left())
        try:
            result = self.approver.request(call, reason, timeout=timeout, label=self.label)
        except Exception as exc:
            log.exception("approver failed")
            return ApprovalResult(False, "error", f"approver failed ({type(exc).__name__}); denied")
        if not isinstance(result, ApprovalResult):
            return ApprovalResult(False, "error", "approver returned no valid answer; denied")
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


# ---------------------------------------------------------------------------
# Running agents from task/policy files
# ---------------------------------------------------------------------------

PolicyFactory = Callable[[Policy], PolicyChecker]
CONTAINER_LIFETIME_MARGIN = 60  # seconds a container may outlive max_seconds if AgentBox dies


@dataclass(frozen=True)
class AgentJob:
    task_path: Path
    policy_path: Path
    out_path: Path
    keep_workspace: bool = False


@dataclass
class AgentOutcome:
    job: AgentJob
    status: RunStatus
    steps: int
    warnings: list[str] = field(default_factory=list)
    error: str | None = None  # a problem that prevented or broke the run
    trace_written: bool = True
    workspace: Path | None = None  # set when the workspace was kept
    summary: dict[str, int] = field(default_factory=dict)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _write(recorder: TraceRecorder, outcome: AgentOutcome) -> AgentOutcome:
    run_info = recorder.metadata.setdefault("run", {})
    run_info["finished_at"] = _utc_now()
    run_info["duration_seconds"] = round(recorder.elapsed(), 3)
    try:
        recorder.write(outcome.job.out_path)
    except OSError as exc:
        outcome.trace_written = False
        outcome.error = f"cannot write trace to {outcome.job.out_path}: {exc}"
    outcome.summary = recorder.summary()
    return outcome


def _failed(recorder: TraceRecorder, job: AgentJob, message: str, warnings: list[str]) -> AgentOutcome:
    recorder.add("error", message=message)
    recorder.finish(RunStatus.ERROR.value, message)
    outcome = AgentOutcome(job, RunStatus.ERROR, len(recorder.steps), warnings, error=message)
    return _write(recorder, outcome)


def run_agent(
    job: AgentJob,
    *,
    policy_factory: PolicyFactory = PolicyEngine,
    use_sandbox: bool = True,
    stop_event: threading.Event | None = None,
    approver: Approver | None = None,
) -> AgentOutcome:
    """Run one agent end to end. Always tries to write a trace; never raises for bad input.

    Ctrl-C/SIGTERM during setup still produces a ``stopped`` trace; during the
    run the runtime handles it. Containers are removed either way.
    """
    started = time.monotonic()  # max_seconds counts from here
    recorder = TraceRecorder(started_at=started, label=f"[{job.task_path.name}]")
    recorder.metadata["run"] = {
        "agentbox_version": __version__,
        "task_file": str(job.task_path),
        "policy_file": str(job.policy_path),
        "started_at": _utc_now(),
    }
    try:
        return _run_agent(job, recorder, started, policy_factory, use_sandbox, stop_event, approver)
    except KeyboardInterrupt:
        message = "run interrupted during setup (Ctrl-C or SIGTERM)"
        recorder.add("error", message=message)
        recorder.finish(RunStatus.STOPPED.value, message)
        return _write(recorder, AgentOutcome(job, RunStatus.STOPPED, len(recorder.steps), error=message))


def _run_agent(
    job: AgentJob,
    recorder: TraceRecorder,
    started: float,
    policy_factory: PolicyFactory,
    use_sandbox: bool,
    stop_event: threading.Event | None,
    approver: Approver | None,
) -> AgentOutcome:
    warnings: list[str] = []
    try:
        task_cfg = load_task(job.task_path)
        policy_cfg = load_policy(job.policy_path)
    except ConfigError as exc:
        return _failed(recorder, job, str(exc), warnings)

    recorder.metadata["run"]["task"] = task_cfg.task
    recorder.metadata["run"]["workspace_files"] = {
        path: len(content.encode("utf-8", errors="replace")) for path, content in task_cfg.workspace_files.items()
    }
    recorder.metadata["policy"] = policy_cfg.model_dump()

    budget = Budget(policy_cfg.budget.max_tool_calls, policy_cfg.budget.max_seconds, started_at=started)
    warnings = policy_warnings(policy_cfg)
    if warnings:
        recorder.metadata["warnings"] = warnings

    workspace = Workspace.create()
    sandbox: DockerSandbox | None = None
    kept: Path | None = None
    try:
        try:
            workspace.populate(task_cfg.workspace_files)
        except WorkspaceError as exc:
            return _failed(recorder, job, f"invalid workspace_files: {exc}", warnings)
        if use_sandbox:
            try:
                sandbox = DockerSandbox(
                    workspace.root,
                    lifetime_seconds=int(budget.max_seconds) + CONTAINER_LIFETIME_MARGIN,
                )
            except SandboxError as exc:
                return _failed(recorder, job, str(exc), warnings)

        runtime = AgentRuntime(
            model=ScriptedModel(task_cfg.script),
            policy=policy_factory(policy_cfg),
            recorder=recorder,
            executor=WorkspaceExecutor(workspace, sandbox, time_left=budget.time_left),
            stop_event=stop_event,
            budget=budget,
            approver=approver,
            label=f"[{job.task_path.name}]",
        )
        status = runtime.run()
    finally:
        if sandbox is not None:
            sandbox.stop()  # kills every process the agent left running
            recorder.metadata["run"]["sandbox"] = sandbox.describe()
        if job.keep_workspace:
            workspace.close()
            kept = workspace.root
        else:
            workspace.cleanup()

    recorder.metadata["budget"] = budget.summary()
    outcome = AgentOutcome(job, status, len(recorder.steps), warnings, workspace=kept)
    return _write(recorder, outcome)


def run_agents_concurrently(
    jobs: list[AgentJob],
    *,
    policy_factory: PolicyFactory = PolicyEngine,
    use_sandbox: bool = True,
    approver: Approver | None = None,
) -> list[AgentOutcome]:
    """Run all jobs at the same time, each in its own thread (the work is waiting on
    subprocesses, so threads overlap well). On Ctrl-C every agent is stopped and
    every container removed before the KeyboardInterrupt propagates."""
    stop_event = threading.Event()

    async def main() -> list[AgentOutcome]:
        tasks = [
            asyncio.to_thread(
                run_agent, job, policy_factory=policy_factory, use_sandbox=use_sandbox,
                stop_event=stop_event, approver=approver,
            )
            for job in jobs
        ]
        try:
            return list(await asyncio.gather(*tasks))
        except asyncio.CancelledError:
            stop_event.set()
            stop_all()
            raise

    return asyncio.run(main())

