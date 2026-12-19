from agentbox.config import Turn
from agentbox.model import Model, ScriptedModel, ToolResult
from agentbox.policy import Decision, PlaceholderPolicy, PolicyDecision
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


def types(rec):
    return [s["type"] for s in rec.steps]


def test_text_turns_and_completion():
    status, rec = run(script({"text": "a"}, {"text": "b"}), PlaceholderPolicy())
    assert status is RunStatus.COMPLETED and rec.status == "completed"
    assert rec.steps == [
        {"step": 1, "type": "llm", "output": "a"},
        {"step": 2, "type": "llm", "output": "b"},
    ]


def test_empty_script_completes():
    status, rec = run(script(), PlaceholderPolicy())
    assert status is RunStatus.COMPLETED and rec.steps == []


def test_blocked_call_continues_run():
    ex = RecordingExecutor()
    status, rec = run(script(call(path="x"), {"text": "after"}), PlaceholderPolicy(), ex)
    assert status is RunStatus.COMPLETED
    assert types(rec) == ["tool_call", "policy_decision", "tool_result", "llm"]
    assert rec.steps[0] == {"step": 1, "type": "tool_call", "tool": "read_file", "args": {"path": "x"}}
    assert rec.steps[1]["decision"] == "blocked" and rec.steps[1]["reason"]
    assert rec.steps[2]["ok"] is False and "blocked by policy" in rec.steps[2]["result"]
    assert ex.calls == []  # never executed


def test_allowed_call_executes():
    ex = RecordingExecutor()
    status, rec = run(script(call(path="x")), FixedPolicy(Decision.ALLOWED), ex)
    assert len(ex.calls) == 1
    assert rec.steps[1]["decision"] == "allowed"
    assert rec.steps[2] == {"step": 3, "type": "tool_result", "tool": "read_file",
                            "ok": True, "result": "ran read_file"}


def test_needs_approval_not_executed():
    ex = RecordingExecutor()
    _, rec = run(script(call("shell", command="ls")), FixedPolicy(Decision.NEEDS_APPROVAL), ex)
    assert ex.calls == []
    assert rec.steps[1]["decision"] == "needs_approval"
    assert "requires human approval" in rec.steps[2]["result"]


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

    status, rec = run(Interrupting(), PlaceholderPolicy())
    assert status is RunStatus.STOPPED and rec.status == "stopped"


def test_model_crash_is_error():
    class Crashing(Model):
        def next_turn(self, history):
            raise ValueError("bad")

    status, rec = run(Crashing(), PlaceholderPolicy())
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

    run(Spy(), PlaceholderPolicy())
    assert isinstance(seen[1][-1], ToolResult) and seen[1][-1].ok is False
