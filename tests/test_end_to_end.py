"""The real ./agentbox command with the real policy engine, budgets and approval."""

import json
import subprocess
import time
from pathlib import Path

import pytest

from trace_checks import assert_valid_trace

ROOT = Path(__file__).resolve().parent.parent


def agentbox(tmp_path, task, policy, *extra, stdin=None, timeout=120):
    (tmp_path / "task.json").write_text(json.dumps(task))
    (tmp_path / "policy.yaml").write_text(policy)
    out = tmp_path / "trace.json"
    start = time.monotonic()
    proc = subprocess.run(
        [ROOT / "agentbox", "run", "--task", tmp_path / "task.json", "--policy", tmp_path / "policy.yaml",
         "--out", out, *extra],
        input=stdin, capture_output=True, text=True, timeout=timeout, cwd=tmp_path,
    )
    trace = json.loads(out.read_text())
    assert_valid_trace(trace)  # every end-to-end trace must satisfy the invariants
    return proc, trace, time.monotonic() - start


def containers():
    return subprocess.run(["docker", "ps", "-aq", "--filter", "label=agentbox=1"],
                          capture_output=True, text=True).stdout.split()


def test_example_files_work(tmp_path):
    proc, trace, _ = agentbox(tmp_path, json.loads((ROOT / "examples/basic/task.json").read_text()),
                              (ROOT / "examples/basic/policy.yaml").read_text())
    assert proc.returncode == 0, proc.stderr
    results = [s for s in trace["steps"] if s["type"] == "tool_result"]
    assert results[0]["result"] == "Meeting notes: ship v1 on Friday."
    assert results[1]["result"] == "Wrote 15 bytes to summary.md"
    assert trace["budget"]["tool_calls"] == 2


def test_tool_call_budget(tmp_path):
    task = {"script": [{"tool_call": {"name": "delete_file", "args": {}}}] * 25}
    _, trace, _ = agentbox(tmp_path, task, "tools: {allowed: []}\nbudget: {max_tool_calls: 20}\n")
    assert trace["status"] == "budget_exceeded"
    assert sum(s["type"] == "tool_call" for s in trace["steps"]) == 21


def test_approval_required_not_executed_without_human(tmp_path):
    task = {"script": [
        {"tool_call": {"name": "shell", "args": {"command": "python3 -c \"open('marker','w')\""}}},
        {"tool_call": {"name": "read_file", "args": {"path": "marker"}}},
    ]}
    policy = "tools:\n  allowed: [shell, read_file]\n  shell: {allowed_commands: [python3]}\n  require_approval: [shell]\n"
    proc, trace, _ = agentbox(tmp_path, task, policy)  # stdin is not a TTY -> auto = deny
    assert trace["status"] == "completed"
    types = [s["type"] for s in trace["steps"]]
    assert types[:4] == ["tool_call", "policy_decision", "approval", "tool_result"]
    assert trace["steps"][1]["decision"] == "needs_approval"
    assert trace["steps"][2]["approved"] is False
    assert "no such file" in trace["steps"][-1]["result"]  # the shell never ran


@pytest.mark.docker
def test_approval_prompt_mode_executes_when_approved(tmp_path):
    task = {"script": [{"tool_call": {"name": "shell", "args": {"command": "ls"}}}]}
    policy = "tools:\n  allowed: [shell]\n  shell: {allowed_commands: [ls]}\n  require_approval: [shell]\n"
    proc, trace, _ = agentbox(tmp_path, task, policy, "--approval", "prompt", stdin="y\n")
    assert trace["steps"][2]["approved"] is True
    assert trace["steps"][3]["ok"] is True, trace
    assert "[approval needed]" in proc.stderr


@pytest.mark.docker
def test_time_budget_kills_long_command(tmp_path):
    task = {"script": [
        {"tool_call": {"name": "shell", "args": {"command": "sleep 120"}}},
        {"text": "never reached"},
    ]}
    policy = "tools:\n  allowed: [shell]\n  shell: {allowed_commands: [sleep]}\nbudget: {max_seconds: 3}\n"
    proc, trace, elapsed = agentbox(tmp_path, task, policy)
    assert trace["status"] == "budget_exceeded", trace
    assert elapsed < 3 + 5, f"run took {elapsed:.1f}s"
    assert "timed out" in trace["steps"][2]["result"]
    assert trace["steps"][-1]["budget"] == "max_seconds"
    assert containers() == []  # the container and its processes are gone


@pytest.mark.docker
def test_shell_allowlist_enforced_end_to_end(tmp_path):
    task = {"script": [
        {"tool_call": {"name": "shell", "args": {"command": "ls"}}},
        {"tool_call": {"name": "shell", "args": {"command": "touch pwned"}}},
        {"tool_call": {"name": "shell", "args": {"command": "ls; touch pwned"}}},
    ]}
    policy = "tools:\n  allowed: [shell]\n  shell: {allowed_commands: [ls]}\n"
    _, trace, _ = agentbox(tmp_path, task, policy)
    decisions = [s["decision"] for s in trace["steps"] if s["type"] == "policy_decision"]
    assert decisions == ["allowed", "blocked", "blocked"]
