import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from agentbox import runtime as runtime_mod
from agentbox.policy import Decision, PolicyDecision
from agentbox.runtime import AgentJob, RunStatus, run_agent
from agentbox.trace import TraceRecorder
from trace_checks import assert_valid_trace

ROOT = Path(__file__).resolve().parent.parent


class Clock:
    def __init__(self):
        self.t = 50.0

    def __call__(self):
        return self.t


# ------------------------------------------------------------------ recorder

def test_recorder_numbers_and_times_steps():
    c = Clock()
    rec = TraceRecorder(clock=c)
    rec.add("llm", output="a")
    c.t += 1.5
    rec.add("llm", output="b")
    assert [(s["step"], s["time"]) for s in rec.steps] == [(1, 0.0), (2, 1.5)]


def test_to_dict_puts_required_keys_first():
    rec = TraceRecorder()
    rec.metadata["run"] = {"x": 1}
    rec.finish("completed", "done")
    d = rec.to_dict()
    assert list(d)[:3] == ["status", "status_reason", "steps"]
    assert d["summary"]["tool_calls"] == 0


def test_write_is_valid_json(tmp_path):
    rec = TraceRecorder()
    rec.add("llm", output="ünïcode \x00 ok")
    rec.finish("completed", "done")
    rec.write(tmp_path / "t.json")
    assert json.loads((tmp_path / "t.json").read_text())["steps"][0]["output"] == "ünïcode \x00 ok"
    assert [p.name for p in tmp_path.iterdir()] == ["t.json"]  # no temp files left


# ------------------------------------------------------------- full traces

MIXED_TASK = {
    "task": "Exercise every kind of step",
    "workspace_files": {"notes.txt": "héllo"},
    "script": [
        {"text": "Reading notes."},
        {"tool_call": {"name": "read_file", "args": {"path": "notes.txt"}}},
        {"tool_call": {"name": "write_file", "args": {"path": "../escape", "content": "x"}}},
        {"tool_call": {"name": "delete_file", "args": {"path": "notes.txt"}}},
        {"tool_call": {"name": "write_file", "args": {"path": "out.md", "content": "summary"}}},
        {"text": "Done."},
    ],
}
MIXED_POLICY = "tools:\n  allowed: [read_file, write_file]\n  require_approval: [write_file]\nbudget:\n  max_tool_calls: 10\n"


def run_files(tmp_path, task, policy, **kw):
    (tmp_path / "task.json").write_text(json.dumps(task))
    (tmp_path / "policy.yaml").write_text(policy)
    job = AgentJob(tmp_path / "task.json", tmp_path / "policy.yaml", tmp_path / "trace.json")
    outcome = run_agent(job, use_sandbox=False, **kw)
    return outcome, json.loads(job.out_path.read_text())


def test_mixed_trace_explains_every_step(tmp_path):
    outcome, trace = run_files(tmp_path, MIXED_TASK, MIXED_POLICY)
    assert_valid_trace(trace)
    assert trace["status"] == "completed" and trace["status_reason"] == "script finished after 6 turn(s)"

    by_call = {}
    for s in trace["steps"]:
        if "call_id" in s:
            by_call.setdefault(s["call_id"], []).append(s["type"])
    assert by_call == {
        1: ["tool_call", "policy_decision", "tool_result"],               # read: allowed
        2: ["tool_call", "policy_decision", "tool_result"],               # ../escape: blocked
        3: ["tool_call", "policy_decision", "tool_result"],               # unknown tool: blocked
        4: ["tool_call", "policy_decision", "approval", "tool_result"],   # needs approval: denied
    }
    results = [s for s in trace["steps"] if s["type"] == "tool_result"]
    assert [r["executed"] for r in results] == [True, False, False, False]
    assert results[0]["turn"] == 2  # caused by the second script turn

    run = trace["run"]
    assert run["task"] == "Exercise every kind of step"
    assert run["workspace_files"] == {"notes.txt": 6}
    assert run["started_at"] <= run["finished_at"] and run["duration_seconds"] >= 0
    assert trace["policy"]["tools"]["require_approval"] == ["write_file"]
    assert trace["policy"]["budget"]["max_seconds"] == 120  # defaults are shown too
    assert trace["summary"] == {
        "llm_outputs": 2, "tool_calls": 4, "allowed": 1, "blocked": 2, "needs_approval": 1,
        "approved": 0, "executed": 1, "failed_results": 3,
    }
    assert outcome.summary == trace["summary"]


def test_error_trace_is_valid(tmp_path):
    (tmp_path / "policy.yaml").write_text("tools: {}\n")
    (tmp_path / "task.json").write_text("{broken")
    job = AgentJob(tmp_path / "task.json", tmp_path / "policy.yaml", tmp_path / "trace.json")
    run_agent(job, use_sandbox=False)
    trace = json.loads(job.out_path.read_text())
    assert_valid_trace(trace)
    assert trace["status"] == "error" and "not valid JSON" in trace["status_reason"]
    assert "finished_at" in trace["run"]


def test_budget_trace_is_valid(tmp_path):
    task = {"script": [{"tool_call": {"name": "read_file", "args": {"path": "x"}}}] * 3}
    _, trace = run_files(tmp_path, task, "tools: {allowed: [read_file]}\nbudget: {max_tool_calls: 2}\n")
    assert_valid_trace(trace)
    assert trace["status"] == "budget_exceeded" and "max_tool_calls is 2" in trace["status_reason"]
    assert trace["budget"]["tool_calls"] == 3


def test_interrupt_during_setup_still_writes_trace(tmp_path, monkeypatch):
    def interrupted(self, files):
        raise KeyboardInterrupt

    monkeypatch.setattr(runtime_mod.Workspace, "populate", interrupted)
    outcome, trace = run_files(tmp_path, MIXED_TASK, MIXED_POLICY)
    assert outcome.status is RunStatus.STOPPED
    assert_valid_trace(trace)
    assert trace["status"] == "stopped" and "setup" in trace["status_reason"]


def test_verbose_logs_steps_live(tmp_path):
    (tmp_path / "task.json").write_text(json.dumps({"script": [{"text": "hi\x1b[2J"}]}))
    (tmp_path / "policy.yaml").write_text("tools: {}\n")
    proc = subprocess.run(
        [ROOT / "agentbox", "-v", "run", "--task", tmp_path / "task.json", "--policy",
         tmp_path / "policy.yaml", "--out", tmp_path / "t.json"],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "[step 1] llm output=hi" in proc.stderr
    assert "\x1b" not in proc.stderr  # control characters escaped in logs
    assert "tool calls: 0" in proc.stdout


# ----------------------------------------------------------------- Docker

@pytest.mark.docker
def test_shell_details_and_sandbox_in_trace(tmp_path):
    task = {"script": [{"tool_call": {"name": "shell", "args": {"command": "ls missing"}}}]}
    policy = "tools:\n  allowed: [shell]\n  shell: {allowed_commands: [ls]}\n"
    (tmp_path / "task.json").write_text(json.dumps(task))
    (tmp_path / "policy.yaml").write_text(policy)
    job = AgentJob(tmp_path / "task.json", tmp_path / "policy.yaml", tmp_path / "trace.json")
    run_agent(job)
    trace = json.loads(job.out_path.read_text())
    assert_valid_trace(trace)
    result = trace["steps"][2]
    assert result["executed"] is True and result["ok"] is False
    assert result["details"]["argv"] == ["ls", "missing"] and result["details"]["exit_code"] == 2
    assert trace["run"]["sandbox"]["container"].startswith("agentbox-")
    assert trace["run"]["sandbox"]["network"] == "none"


@pytest.mark.docker
def test_sigterm_stops_run_cleanly(tmp_path):
    task = {"script": [{"tool_call": {"name": "shell", "args": {"command": "sleep 60"}}}, {"text": "never"}]}
    (tmp_path / "task.json").write_text(json.dumps(task))
    (tmp_path / "policy.yaml").write_text("tools:\n  allowed: [shell]\n  shell: {allowed_commands: [sleep]}\n")
    out = tmp_path / "trace.json"
    proc = subprocess.Popen(
        [ROOT / "agentbox", "run", "--task", tmp_path / "task.json", "--policy", tmp_path / "policy.yaml",
         "--out", out], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not subprocess.run(
            ["docker", "ps", "-q", "--filter", "label=agentbox=1"], capture_output=True, text=True).stdout.strip():
        time.sleep(0.2)
    time.sleep(0.5)
    start = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=20)
    assert time.monotonic() - start < 5
    trace = json.loads(out.read_text())
    assert_valid_trace(trace)
    assert trace["status"] == "stopped" and "SIGTERM" in trace["status_reason"]
    assert subprocess.run(["docker", "ps", "-aq", "--filter", "label=agentbox=1"],
                          capture_output=True, text=True).stdout.strip() == ""


def test_unencodable_text_does_not_break_trace_writing(tmp_path):
    rec = TraceRecorder()
    rec.add("llm", output="lone \ud800 surrogate")
    rec.finish("completed", "done")
    rec.write(tmp_path / "t.json")
    assert json.loads((tmp_path / "t.json").read_text())["steps"][0]["output"] == "lone \ud800 surrogate"
