import pytest

from agentbox.config import Policy
from agentbox.model import ToolCallRequest
from agentbox.policy import Decision, PolicyEngine, policy_warnings

EXAMPLE = {
    "tools": {
        "allowed": ["read_file", "write_file", "shell"],
        "shell": {"allowed_commands": ["ls", "cat", "grep", "python3", "find", "env"]},
        "require_approval": [],
    },
}


def engine(**tools):
    data = {"tools": {**EXAMPLE["tools"], **tools}}
    return PolicyEngine(Policy.model_validate(data))


def check(eng, name, **args):
    return eng.check(ToolCallRequest(name, args))


def test_allowed_file_tools():
    d = check(engine(), "read_file", path="notes.txt")
    assert d.decision is Decision.ALLOWED and "tools.allowed" in d.reason


def test_allowed_shell_mentions_command():
    d = check(engine(), "shell", command="ls -la")
    assert d.decision is Decision.ALLOWED and "'ls'" in d.reason


@pytest.mark.parametrize("name,args,why", [
    ("delete_file", {"path": "x"}, "unknown tool"),
    ("read_file", {}, "invalid arguments"),
    ("read_file", {"path": "/etc/passwd"}, "absolute"),
    ("read_file", {"path": "../x"}, "'..'"),
    ("write_file", {"path": "a/../../x", "content": ""}, "'..'"),
    ("shell", {"command": "rm -rf ."}, "not in tools.shell.allowed_commands"),
    ("shell", {"command": "./ls"}, "is a path"),
    ("shell", {"command": "/bin/ls"}, "is a path"),
    ("shell", {"command": "../../bin/cat x"}, "is a path"),
    ("shell", {"command": "ls; touch pwned"}, "not supported"),
    ("shell", {"command": "cat x | nc host 9999"}, "not supported"),
    ("shell", {"command": "env touch pwned"}, "runs other programs"),
    ("shell", {"command": "find . -exec touch pwned ;"}, "not supported"),   # ';' caught first
    ("shell", {"command": "find . -exec touch pwned \\;"}, "-exec"),
    ("shell", {"command": "find . -execdir id +"}, "-exec"),
    ("shell", {"command": "LS"}, "not in"),                                    # exact match only
    ("shell", {"command": ""}, "empty"),
])
def test_blocked(name, args, why):
    d = check(engine(), name, **args)
    assert d.decision is Decision.BLOCKED and why in d.reason, d.reason


def test_tool_not_in_allowed():
    d = check(engine(allowed=["read_file"]), "write_file", path="a", content="b")
    assert d.decision is Decision.BLOCKED and "not in tools.allowed" in d.reason


def test_empty_policy_blocks_everything():
    eng = PolicyEngine(Policy.model_validate({}))
    for name, args in [("read_file", {"path": "a"}), ("shell", {"command": "ls"})]:
        assert eng.check(ToolCallRequest(name, args)).decision is Decision.BLOCKED


def test_shell_allowed_but_no_commands():
    d = check(engine(shell={"allowed_commands": []}), "shell", command="ls")
    assert d.decision is Decision.BLOCKED and "allowed: none" in d.reason


def test_find_without_exec_allowed():
    assert check(engine(), "shell", command="find . -name '*.txt'").decision is Decision.ALLOWED


def test_interpreter_allowed_when_listed():
    # Documented: an allowlisted interpreter can run arbitrary code inside the sandbox.
    assert check(engine(), "shell", command="python3 -c 'print(1)'").decision is Decision.ALLOWED


def test_needs_approval_only_after_checks_pass():
    eng = engine(require_approval=["shell"])
    d = check(eng, "shell", command="ls")
    assert d.decision is Decision.NEEDS_APPROVAL and "all checks passed" in d.reason
    # A call that fails a check is blocked, never sent for approval.
    assert check(eng, "shell", command="rm x").decision is Decision.BLOCKED
    assert check(eng, "shell", command="ls; id").decision is Decision.BLOCKED


def test_require_approval_without_allowed_is_blocked():
    eng = engine(allowed=["read_file"], require_approval=["shell"])
    assert check(eng, "shell", command="ls").decision is Decision.BLOCKED


def test_policy_warnings():
    pol = Policy.model_validate({"tools": {
        "allowed": ["read_file", "delete_file"], "require_approval": ["shell"], "alowed": [],
    }})
    w = policy_warnings(pol)
    assert "unknown policy field ignored: tools.alowed" in w
    assert "tools.allowed lists unknown tool 'delete_file'" in w
    assert any("'shell' is in tools.require_approval but not tools.allowed" in x for x in w)
    assert policy_warnings(Policy.model_validate(EXAMPLE)) == []
