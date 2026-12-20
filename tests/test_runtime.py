from agentbox.config import Turn
from agentbox.model import Model, ScriptedModel, ToolResult
from agentbox.policy import Decision, PolicyDecision
from agentbox.runtime import AgentRuntime, RunStatus
from agentbox.trace import TraceRecorder


def script(*turns):
    return ScriptedModel([Turn.model_validate(t) for t in turns])


def call(name="read_file", **args):
    return {"tool_call": {"name": name, "args": args}}


class FixedPolicy:
    def __init__(self, decision):
        self.decision = decision

    def check(self, call):
        return PolicyDecision(self.decision, f"test says {self.decision}")


class RecordingExecutor:
    def __init__(self):
        self.calls = []

    def execute(self, call):
        self.calls.append(call)
        return ToolResult(f"ran {call.name}", ok=True)


def run(model, policy, executor=None):
    rec = TraceRecorder()
    status = AgentRuntime(model, policy, rec, executor).run()
    return status, rec


def no_time(step):
    """A step without its timing field, for exact comparisons."""
    return {k: v for k, v in step.items() if k != "time"}


def types(rec):
    return [s["type"] for s in rec.steps]


def test_text_turns_and_completion():
    status, rec = run(script({"text": "a"}, {"text": "b"}), FixedPolicy(Decision.BLOCKED))
    assert status is RunStatus.COMPLETED and rec.status == "completed"
    assert [no_time(s) for s in rec.steps] == [
        {"step": 1, "type": "llm", "output": "a", "turn": 1},
        {"step": 2, "type": "llm", "output": "b", "turn": 2},
    ]
    assert rec.status_reason == "script finished after 2 turn(s)"


def test_empty_script_completes():
    status, rec = run(script(), FixedPolicy(Decision.BLOCKED))
    assert status is RunStatus.COMPLETED and rec.steps == []


def test_blocked_call_continues_run():
    ex = RecordingExecutor()
    status, rec = run(script(call(path="x"), {"text": "after"}), FixedPolicy(Decision.BLOCKED), ex)
    assert status is RunStatus.COMPLETED
    assert types(rec) == ["tool_call", "policy_decision", "tool_result", "llm"]
    assert no_time(rec.steps[0]) == {"step": 1, "type": "tool_call", "tool": "read_file",
                                     "args": {"path": "x"}, "turn": 1, "call_id": 1}
    assert rec.steps[2]["executed"] is False and "duration_seconds" not in rec.steps[2]
    assert rec.steps[1]["decision"] == "blocked" and rec.steps[1]["reason"]
    assert rec.steps[2]["ok"] is False and "blocked by policy" in rec.steps[2]["result"]
    assert ex.calls == []  # never executed


def test_allowed_call_executes():
    ex = RecordingExecutor()
    status, rec = run(script(call(path="x")), FixedPolicy(Decision.ALLOWED), ex)
    assert len(ex.calls) == 1
    assert rec.steps[1]["decision"] == "allowed"
    step = no_time(rec.steps[2])
    duration = step.pop("duration_seconds")
    assert step == {"step": 3, "type": "tool_result", "result": "ran read_file", "tool": "read_file",
                    "ok": True, "executed": True, "turn": 1, "call_id": 1}
    assert duration >= 0


def test_needs_approval_not_executed():
    ex = RecordingExecutor()
    _, rec = run(script(call("shell", command="ls")), FixedPolicy(Decision.NEEDS_APPROVAL), ex)
    assert ex.calls == []
    assert rec.steps[1]["decision"] == "needs_approval"
    assert rec.steps[2]["type"] == "approval" and rec.steps[2]["approved"] is False
    assert "approval denied" in rec.steps[3]["result"]


def test_policy_exception_fails_closed():
    class Broken:
        def check(self, call):
            raise RuntimeError("boom")

    ex = RecordingExecutor()
    status, rec = run(script(call()), Broken(), ex)
    assert status is RunStatus.COMPLETED and ex.calls == []
    assert rec.steps[1]["decision"] == "blocked" and "fail closed" in rec.steps[1]["reason"]


def test_policy_returning_garbage_blocks():
    class Garbage:
        def check(self, call):
            return "allowed"

    ex = RecordingExecutor()
    _, rec = run(script(call()), Garbage(), ex)
    assert ex.calls == [] and rec.steps[1]["decision"] == "blocked"


def test_executor_exception_becomes_error_result():
    class Crashing:
        def execute(self, call):
            raise OSError("disk on fire")

    status, rec = run(script(call(), {"text": "still here"}), FixedPolicy(Decision.ALLOWED), Crashing())
    assert status is RunStatus.COMPLETED
    assert rec.steps[2]["ok"] is False and "failed" in rec.steps[2]["result"]
    assert rec.steps[3]["output"] == "still here"


def test_allowed_without_executor_is_error_result():
    _, rec = run(script(call()), FixedPolicy(Decision.ALLOWED))
    assert rec.steps[2]["ok"] is False


def test_keyboard_interrupt_stops():
    class Interrupting(Model):
        def next_turn(self, history):
            raise KeyboardInterrupt

    status, rec = run(Interrupting(), FixedPolicy(Decision.BLOCKED))
    assert status is RunStatus.STOPPED and rec.status == "stopped"


def test_model_crash_is_error():
    class Crashing(Model):
        def next_turn(self, history):
            raise ValueError("bad")

    status, rec = run(Crashing(), FixedPolicy(Decision.BLOCKED))
    assert status is RunStatus.ERROR and rec.steps[-1]["type"] == "error"


def test_tool_results_passed_to_model_history():
    seen = []

    class Spy(Model):
        def __init__(self):
            self.n = 0

        def next_turn(self, history):
            seen.append(list(history))
            self.n += 1
            return script(call()).next_turn([]) if self.n == 1 else None

    run(Spy(), FixedPolicy(Decision.BLOCKED))
    assert isinstance(seen[1][-1], ToolResult) and seen[1][-1].ok is False


# ------------------------------------------------------------------ budgets

from agentbox.approval import ApprovalResult  # noqa: E402
from agentbox.budget import Budget  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def run_with(model, policy, executor=None, budget=None, approver=None):
    rec = TraceRecorder()
    status = AgentRuntime(model, policy, rec, executor, budget=budget, approver=approver).run()
    return status, rec


def test_tool_call_budget_stops_run():
    ex = RecordingExecutor()
    status, rec = run_with(script(call(), call(), call(), {"text": "never"}),
                           FixedPolicy(Decision.ALLOWED), ex, Budget(2, 60))
    assert status is RunStatus.BUDGET_EXCEEDED and rec.status == "budget_exceeded"
    assert len(ex.calls) == 2  # the third call never ran
    assert [s["type"] for s in rec.steps][-4:] == ["tool_call", "policy_decision", "tool_result", "budget_exceeded"]
    assert rec.steps[-3]["decision"] == "blocked" and "max_tool_calls is 2" in rec.steps[-3]["reason"]
    assert rec.steps[-1]["budget"] == "max_tool_calls"
    assert all(s.get("output") != "never" for s in rec.steps)


def test_blocked_calls_count_toward_budget():
    status, rec = run_with(script(call(), call()), FixedPolicy(Decision.BLOCKED), budget=Budget(1, 60))
    assert status is RunStatus.BUDGET_EXCEEDED
    assert sum(s["type"] == "tool_call" for s in rec.steps) == 2


def test_exactly_at_budget_completes():
    status, _ = run_with(script(call(), call(), {"text": "end"}), FixedPolicy(Decision.BLOCKED), budget=Budget(2, 60))
    assert status is RunStatus.COMPLETED


def test_zero_budget_blocks_first_call():
    ex = RecordingExecutor()
    status, _ = run_with(script(call()), FixedPolicy(Decision.ALLOWED), ex, Budget(0, 60))
    assert status is RunStatus.BUDGET_EXCEEDED and ex.calls == []


def test_time_budget_checked_after_tool_call():
    clock = Clock()

    class SlowExecutor:
        def execute(self, call):
            clock.t += 10
            return ToolResult("done", ok=True)

    status, rec = run_with(script(call(), {"text": "never"}), FixedPolicy(Decision.ALLOWED),
                           SlowExecutor(), Budget(20, 5, clock=clock))
    assert status is RunStatus.BUDGET_EXCEEDED
    assert rec.steps[-1]["type"] == "budget_exceeded" and rec.steps[-1]["budget"] == "max_seconds"
    assert rec.steps[-2]["type"] == "tool_result"  # the slow call's result is still recorded


def test_time_budget_checked_before_turns():
    clock = Clock()
    clock.t = 100
    budget = Budget(20, 5, clock=clock, started_at=0)
    status, rec = run_with(script({"text": "never"}), FixedPolicy(Decision.ALLOWED), budget=budget)
    assert status is RunStatus.BUDGET_EXCEEDED and rec.steps[0]["type"] == "budget_exceeded"


# ------------------------------------------------------------------ approval

class FixedApprover:
    def __init__(self, approved):
        self.approved = approved
        self.timeouts = []

    def request(self, call, reason, timeout, label=""):
        self.timeouts.append(timeout)
        return ApprovalResult(self.approved, "test", "yes" if self.approved else "no")


def test_approved_call_executes():
    ex = RecordingExecutor()
    _, rec = run_with(script(call("shell", command="ls")), FixedPolicy(Decision.NEEDS_APPROVAL), ex,
                      approver=FixedApprover(True))
    assert len(ex.calls) == 1
    assert [s["type"] for s in rec.steps] == ["tool_call", "policy_decision", "approval", "tool_result"]
    assert rec.steps[2]["approved"] is True and rec.steps[3]["ok"] is True


def test_denied_call_not_executed():
    ex = RecordingExecutor()
    _, rec = run_with(script(call("shell", command="ls")), FixedPolicy(Decision.NEEDS_APPROVAL), ex,
                      approver=FixedApprover(False))
    assert ex.calls == [] and "approval denied" in rec.steps[3]["result"]


def test_approval_timeout_bounded_by_budget():
    clock = Clock()
    ap = FixedApprover(False)
    run_with(script(call()), FixedPolicy(Decision.NEEDS_APPROVAL), budget=Budget(5, 7, clock=clock), approver=ap)
    assert ap.timeouts == [7]


def test_crashing_approver_denies():
    class Boom:
        def request(self, *a, **k):
            raise RuntimeError("x")

    ex = RecordingExecutor()
    _, rec = run_with(script(call()), FixedPolicy(Decision.NEEDS_APPROVAL), ex, approver=Boom())
    assert ex.calls == [] and rec.steps[2]["approved"] is False
