from agentbox.config import Turn
from agentbox.model import ScriptedModel, TextOutput, ToolCallRequest, ToolResult


def make(*turns):
    return ScriptedModel([Turn.model_validate(t) for t in turns])


def test_turns_in_order_then_none():
    m = make({"text": "hi"}, {"tool_call": {"name": "shell", "args": {"command": "ls"}}})
    assert m.next_turn([]) == TextOutput("hi")
    assert m.next_turn([]) == ToolCallRequest("shell", {"command": "ls"})
    assert m.next_turn([]) is None
    assert m.next_turn([]) is None


def test_ignores_tool_results():
    m = make({"text": "a"}, {"text": "b"})
    m.next_turn([])
    assert m.next_turn([ToolResult.error("blocked")]) == TextOutput("b")


def test_args_are_copied():
    m = make({"tool_call": {"name": "x", "args": {"k": ["v"]}}}, )
    call = m.next_turn([])
    call.args["k"].append("mutated")
    assert m._script[0].tool_call.args == {"k": ["v"]}
