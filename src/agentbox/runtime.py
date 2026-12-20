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
* Ctrl-C, or a set ``stop_event`` (checked before every turn), ends the run as ``stopped``. A failure of the runtime or the model ends
  it as ``error``. Either way a trace is still produced.

Budgets (Phase 4) and the approval handler (Phase 4) will hook into
``_handle_tool_call``.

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
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from agentbox.config import ConfigError, Policy, load_policy, load_task, unknown_policy_fields
from agentbox.executor import ToolExecutor, WorkspaceExecutor
from agentbox.model import HistoryItem, Model, ScriptedModel, TextOutput, ToolCallRequest, ToolResult
from agentbox.policy import Decision, PlaceholderPolicy, PolicyChecker, PolicyDecision
from agentbox.sandbox import DockerSandbox, SandboxError, stop_all
from agentbox.trace import TraceRecorder
from agentbox.workspace import Workspace, WorkspaceError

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
        stop_event: threading.Event | None = None,
    ) -> None:
        self.model = model
        self.policy = policy
        self.recorder = recorder
        self.executor = executor
        self.stop_event = stop_event

    def run(self) -> RunStatus:
        history: list[HistoryItem] = []
        try:
            status = RunStatus.COMPLETED
            while True:
                if self.stop_event is not None and self.stop_event.is_set():
                    self.recorder.add("error", message="run stopped by request")
                    status = RunStatus.STOPPED
                    break
                turn = self.model.next_turn(history)
                if turn is None:
                    break
                history.append(turn)
                if isinstance(turn, TextOutput):
                    self.recorder.add("llm", output=turn.text)
                else:
                    history.append(self._handle_tool_call(turn))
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


# ---------------------------------------------------------------------------
# Running agents from task/policy files
# ---------------------------------------------------------------------------

PolicyFactory = Callable[[Policy], PolicyChecker]


def _placeholder_policy(_: Policy) -> PolicyChecker:
    return PlaceholderPolicy()  # Phase 4 replaces this with the real engine.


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


def _write(recorder: TraceRecorder, outcome: AgentOutcome) -> AgentOutcome:
    try:
        recorder.write(outcome.job.out_path)
    except OSError as exc:
        outcome.trace_written = False
        outcome.error = f"cannot write trace to {outcome.job.out_path}: {exc}"
    return outcome


def _failed(recorder: TraceRecorder, job: AgentJob, message: str, warnings: list[str]) -> AgentOutcome:
    recorder.add("error", message=message)
    recorder.status = RunStatus.ERROR.value
    outcome = AgentOutcome(job, RunStatus.ERROR, len(recorder.steps), warnings, error=message)
    return _write(recorder, outcome)


def run_agent(
    job: AgentJob,
    *,
    policy_factory: PolicyFactory = _placeholder_policy,
    use_sandbox: bool = True,
    stop_event: threading.Event | None = None,
) -> AgentOutcome:
    """Run one agent end to end. Always tries to write a trace; never raises for bad input."""
    recorder = TraceRecorder()
    warnings: list[str] = []
    try:
        task_cfg = load_task(job.task_path)
        policy_cfg = load_policy(job.policy_path)
    except ConfigError as exc:
        return _failed(recorder, job, str(exc), warnings)

    warnings = [f"unknown policy field ignored: {f}" for f in unknown_policy_fields(policy_cfg)]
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
                sandbox = DockerSandbox(workspace.root)
            except SandboxError as exc:
                return _failed(recorder, job, str(exc), warnings)

        runtime = AgentRuntime(
            model=ScriptedModel(task_cfg.script),
            policy=policy_factory(policy_cfg),
            recorder=recorder,
            executor=WorkspaceExecutor(workspace, sandbox),
            stop_event=stop_event,
        )
        status = runtime.run()
    finally:
        if sandbox is not None:
            sandbox.stop()  # kills every process the agent left running
        if job.keep_workspace:
            workspace.close()
            kept = workspace.root
        else:
            workspace.cleanup()

    outcome = AgentOutcome(job, status, len(recorder.steps), warnings, workspace=kept)
    return _write(recorder, outcome)


def run_agents_concurrently(
    jobs: list[AgentJob],
    *,
    policy_factory: PolicyFactory = _placeholder_policy,
    use_sandbox: bool = True,
) -> list[AgentOutcome]:
    """Run all jobs at the same time, each in its own thread (the work is waiting on
    subprocesses, so threads overlap well). On Ctrl-C every agent is stopped and
    every container removed before the KeyboardInterrupt propagates."""
    stop_event = threading.Event()

    async def main() -> list[AgentOutcome]:
        tasks = [
            asyncio.to_thread(
                run_agent, job, policy_factory=policy_factory, use_sandbox=use_sandbox, stop_event=stop_event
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

