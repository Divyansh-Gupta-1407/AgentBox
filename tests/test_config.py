import json

import pytest

from agentbox.config import ConfigError, load_policy, load_task, unknown_policy_fields


def write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return p


# ---- task

def test_valid_task(tmp_path):
    p = write(tmp_path, "task.json", json.dumps({
        "task": "t",
        "workspace_files": {"a.txt": "hi"},
        "script": [{"text": "x"}, {"tool_call": {"name": "read_file", "args": {"path": "a.txt"}}}],
    }))
    task = load_task(p)
    assert task.workspace_files == {"a.txt": "hi"}
    assert task.script[0].text == "x"
    assert task.script[1].tool_call.name == "read_file"


def test_unknown_tool_and_odd_args_are_accepted(tmp_path):
    # These must reach the runtime so they are counted, blocked and traced.
    p = write(tmp_path, "t.json", json.dumps(
        {"script": [{"tool_call": {"name": "rm_rf", "args": {"x": [1, 2]}}}]}))
    assert load_task(p).script[0].tool_call.name == "rm_rf"


def test_missing_fields_default(tmp_path):
    task = load_task(write(tmp_path, "t.json", "{}"))
    assert task.script == [] and task.workspace_files == {}


@pytest.mark.parametrize("turn", [
    {},
    {"text": "a", "tool_call": {"name": "shell", "args": {}}},
    {"text": 5},
    {"tool_call": {"args": {}}},
])
def test_invalid_turns_rejected(tmp_path, turn):
    with pytest.raises(ConfigError):
        load_task(write(tmp_path, "t.json", json.dumps({"script": [turn]})))


def test_bad_json(tmp_path):
    with pytest.raises(ConfigError, match="not valid JSON"):
        load_task(write(tmp_path, "t.json", "{nope"))


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load_task(tmp_path / "missing.json")


# ---- policy

EXAMPLE = """
tools:
  allowed: [read_file, write_file, shell]
  shell:
    allowed_commands: [ls, cat, grep, python3]
  require_approval: [shell]
budget:
  max_tool_calls: 20
  max_seconds: 120
"""


def test_example_policy(tmp_path):
    pol = load_policy(write(tmp_path, "p.yaml", EXAMPLE))
    assert pol.tools.allowed == ["read_file", "write_file", "shell"]
    assert pol.tools.shell.allowed_commands == ["ls", "cat", "grep", "python3"]
    assert pol.tools.require_approval == ["shell"]
    assert pol.budget.max_tool_calls == 20 and pol.budget.max_seconds == 120
    assert unknown_policy_fields(pol) == []


def test_policy_defaults_deny(tmp_path):
    pol = load_policy(write(tmp_path, "p.yaml", "tools: {}\n"))
    assert pol.tools.allowed == [] and pol.tools.shell.allowed_commands == []


def test_unknown_policy_fields_reported(tmp_path):
    pol = load_policy(write(tmp_path, "p.yaml", "tools:\n  alowed: [shell]\nextra: 1\n"))
    assert sorted(unknown_policy_fields(pol)) == ["extra", "tools.alowed"]
    assert pol.tools.allowed == []  # the typo grants nothing


@pytest.mark.parametrize("text", [
    "budget:\n  max_tool_calls: -1\n",
    "budget:\n  max_seconds: 0\n",
    "budget:\n  max_tool_calls: '5'\n",
    "budget:\n  max_tool_calls: true\n",
    "tools:\n  allowed: shell\n",
    "- just\n- a list\n",
    "",
])
def test_invalid_policies(tmp_path, text):
    with pytest.raises(ConfigError):
        load_policy(write(tmp_path, "p.yaml", text))


def test_yaml_python_tags_refused(tmp_path):
    # safe_load must refuse tags that would construct Python objects.
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_policy(write(tmp_path, "p.yaml", "tools: !!python/object/apply:os.system ['true']\n"))
