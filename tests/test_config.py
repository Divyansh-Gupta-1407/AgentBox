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


# ---- Phase 7: bounded, hostile input (each case was a real crash, hang or overrun)

from agentbox import config as config_mod  # noqa: E402


def test_lone_surrogate_rejected(tmp_path):
    p = write(tmp_path, "t.json", '{"script":[{"text":"bad \\ud800"}]}')
    with pytest.raises(ConfigError, match="not valid Unicode"):
        load_task(p)


def test_deep_nesting_rejected(tmp_path):
    deep = '{"script":[{"tool_call":{"name":"x","args":{"a":' + "[" * 50 + "]" * 50 + "}}}]}"
    with pytest.raises(ConfigError, match="nested"):
        load_task(write(tmp_path, "t.json", deep))
    very_deep = '{"a":' + "[" * 100000 + "]" * 100000 + "}"
    with pytest.raises(ConfigError, match="nested"):
        load_task(write(tmp_path, "t2.json", very_deep))


def test_value_count_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "MAX_JSON_VALUES", 100)
    p = write(tmp_path, "t.json", json.dumps({"script": [{"tool_call": {"name": "x", "args": {"a": [{}] * 200}}}]}))
    with pytest.raises(ConfigError, match="more than 100 values"):
        load_task(p)


def test_turn_and_file_counts_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "MAX_SCRIPT_TURNS", 5)
    monkeypatch.setattr(config_mod, "MAX_WORKSPACE_FILES", 2)
    with pytest.raises(ConfigError, match="script turns"):
        load_task(write(tmp_path, "a.json", json.dumps({"script": [{"text": "x"}] * 6})))
    with pytest.raises(ConfigError, match="workspace_files"):
        load_task(write(tmp_path, "b.json", json.dumps({"workspace_files": {"a": "", "b": "", "c": ""}})))


def test_file_size_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "MAX_TASK_BYTES", 50)
    monkeypatch.setattr(config_mod, "MAX_POLICY_BYTES", 50)
    with pytest.raises(ConfigError, match="larger than"):
        load_task(write(tmp_path, "t.json", json.dumps({"task": "x" * 100})))
    with pytest.raises(ConfigError, match="larger than"):
        load_policy(write(tmp_path, "p.yaml", "tools: {}\n" + "#" * 100))


def test_yaml_bomb_rejected_quickly(tmp_path):
    lines = ["a0: &a0 [x,x,x,x,x,x,x,x,x,x]"] + [
        f"a{i}: &a{i} [" + ",".join([f"*a{i-1}"] * 10) + "]" for i in range(1, 9)]
    bomb = "tools: {}\nextra:\n" + "\n".join("  " + l for l in lines) + "\n"
    import time
    start = time.monotonic()
    with pytest.raises(ConfigError, match="anchors/aliases"):
        load_policy(write(tmp_path, "p.yaml", bomb))
    assert time.monotonic() - start < 1


def test_yaml_single_anchor_rejected(tmp_path):
    with pytest.raises(ConfigError, match="anchors"):
        load_policy(write(tmp_path, "p.yaml", "tools:\n  allowed: &x [shell]\n  require_approval: *x\n"))


def test_yaml_deep_nesting_rejected(tmp_path):
    with pytest.raises(ConfigError, match="nested"):
        load_policy(write(tmp_path, "p.yaml", "a: " + "[" * 40 + "]" * 40 + "\n"))


@pytest.mark.parametrize("text", [
    "tools:\n  allowed: [read_file]\n  require_approval:\n",
    "tools:\n  allowed: [read_file]\n  shell:\n",
    "tools:\n  allowed: [read_file]\nbudget:\n",
    "tools:\n  allowed: [read_file]\nbudget:\n  max_seconds:\n",
])
def test_empty_values_mean_default(tmp_path, text):
    pol = load_policy(write(tmp_path, "p.yaml", text))
    assert pol.tools.allowed == ["read_file"]
    assert pol.tools.require_approval == [] and pol.tools.shell.allowed_commands == []
    assert pol.budget.max_seconds == 120 and pol.budget.max_tool_calls == 20


def test_null_task_fields_mean_default(tmp_path):
    task = load_task(write(tmp_path, "t.json", '{"task": null, "workspace_files": null, "script": null}'))
    assert task.script == [] and task.workspace_files == {} and task.task == ""
