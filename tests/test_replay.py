"""Phase 9: replay and trace inspector (read-only)."""

import ast
import copy
import json
import random
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentbox import replay as replay_mod
from agentbox.cli import app
from agentbox.replay import ReplayError, audit, load_trace, render, safe

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "basic"
runner = CliRunner()


def make_trace(tmp_path, script, policy, *extra, name="trace.json"):
    task = tmp_path / "task.json"
    task.write_text(json.dumps({"task": "t", "workspace_files": {"a.txt": "hello"}, "script": script}))
    pol = tmp_path / "policy.yaml"
    pol.write_text(policy)
    out = tmp_path / name
    runner.invoke(app, ["run", "--task", str(task), "--policy", str(pol), "--out", str(out), *extra])
    return out


def replay(path, *extra):
    res = runner.invoke(app, ["replay", "--trace", str(path), *extra])
    return res.exit_code, res.output


@pytest.fixture
def example_trace(tmp_path):
    out = tmp_path / "trace.json"
    res = runner.invoke(app, ["run", "--task", str(EXAMPLE / "task.json"), "--policy",
                              str(EXAMPLE / "policy.yaml"), "--out", str(out)])
    assert res.exit_code == 0
    return out


# ---------------------------------------------------------------- what it shows


def test_replays_example_in_order(example_trace):
    code, out = replay(example_trace)
    assert code == 0, out
    assert "status    completed - script finished after 4 turn(s)" in out
    assert "nothing is re-executed" in out
    order = ["MODEL     I will read the notes first.",
             'TOOL CALL read_file {"path": "notes.txt"}',
             "POLICY    allowed - tool 'read_file' is in tools.allowed",
             "RESULT    ok, executed",
             "| Meeting notes: ship v1 on Friday.",
             "TOOL CALL write_file",
             "| Wrote 15 bytes to summary.md",
             "MODEL     Done."]
    positions = [out.index(o) for o in order]
    assert positions == sorted(positions)
    assert "policy    tools [read_file, write_file, shell]" in out
    assert "budget    2/20 tool calls" in out
    assert "audit     OK" in out


def test_shows_approval_denied_and_not_executed(tmp_path):
    t = make_trace(tmp_path, [{"tool_call": {"name": "read_file", "args": {"path": "a.txt"}}}],
                   "tools:\n  allowed: [read_file]\n  require_approval: [read_file]\n", "--approval", "deny")
    code, out = replay(t)
    assert code == 0, out
    assert "POLICY    NEEDS APPROVAL" in out
    assert "APPROVAL  DENIED by" in out
    assert "RESULT    FAILED, NOT executed" in out


def test_shows_blocked_and_budget(tmp_path):
    call = {"tool_call": {"name": "read_file", "args": {"path": "a.txt"}}}
    t = make_trace(tmp_path, [call, {"tool_call": {"name": "shell", "args": {"command": "ls"}}}, call],
                   "tools:\n  allowed: [read_file]\nbudget:\n  max_tool_calls: 2\n")
    code, out = replay(t)
    assert code == 0, out
    assert "status    budget_exceeded" in out
    assert "POLICY    BLOCKED - tool 'shell' is not in tools.allowed" in out
    assert "POLICY    BLOCKED (budget exceeded)" in out
    assert "BUDGET    " in out


def test_shows_error_trace(tmp_path):
    bad = tmp_path / "task.json"
    bad.write_text("{not json")
    out = tmp_path / "trace.json"
    runner.invoke(app, ["run", "--task", str(bad), "--policy", str(EXAMPLE / "policy.yaml"), "--out", str(out)])
    code, text = replay(out)
    assert code == 0, text
    assert "status    error" in text and "ERROR     " in text and "audit     OK" in text


def test_call_filter_and_full(tmp_path):
    long = "x" * 5000
    t = make_trace(tmp_path, [{"tool_call": {"name": "write_file", "args": {"path": "b.txt", "content": long}}},
                              {"tool_call": {"name": "read_file", "args": {"path": "b.txt"}}}],
                   "tools:\n  allowed: [read_file, write_file]\n")
    code, out = replay(t, "--call", "2")
    assert code == 0
    assert "steps     3 of 6 (call 2 only)" in out
    assert "write_file" not in out.split("steps ")[1]
    assert "more characters; use --full" in out and long not in out
    code, out = replay(t, "--call", "2", "--full")
    assert long in out and "use --full" not in out


def test_replays_shell_details(tmp_path):
    trace = {"status": "completed", "status_reason": "r", "steps": [
        {"step": 1, "type": "tool_call", "tool": "shell", "args": {"command": "grep -c x f"}, "turn": 1,
         "call_id": 1, "time": 0.1},
        {"step": 2, "type": "policy_decision", "decision": "allowed", "reason": "ok", "turn": 1, "call_id": 1,
         "time": 0.1},
        {"step": 3, "type": "tool_result", "result": "line1\nline2", "tool": "shell", "ok": False,
         "executed": True, "duration_seconds": 0.25, "turn": 1, "call_id": 1, "time": 0.4,
         "details": {"argv": ["grep", "-c", "x", "f"], "exit_code": 1, "timed_out": True, "truncated": True}}]}
    p = tmp_path / "t.json"
    p.write_text(json.dumps(trace))
    code, out = replay(p)
    assert code == 0, out
    assert "RESULT    FAILED, executed, 0.250 s, exit code 1, TIMED OUT, output truncated" in out
    assert 'argv ["grep", "-c", "x", "f"]' in out
    assert "| line1\n" in out and "| line2" in out


# ---------------------------------------------------------------- audit catches tampering


def tamper(example_trace, tmp_path, fn):
    trace = json.loads(example_trace.read_text())
    fn(trace)
    p = tmp_path / "tampered.json"
    p.write_text(json.dumps(trace))
    return replay(p)


def test_audit_flags_execution_without_permission(example_trace, tmp_path):
    def f(t):
        t["steps"][2]["decision"] = "blocked"
    code, out = tamper(example_trace, tmp_path, f)
    assert code == 2
    assert "audit     FAILED" in out and "call 1 was EXECUTED without permission" in out


def test_audit_flags_missing_step_and_summary(example_trace, tmp_path):
    def f(t):
        del t["steps"][2]
    code, out = tamper(example_trace, tmp_path, f)
    assert code == 2
    assert "not numbered 1..n" in out and "call 1 has no policy decision" in out


def test_audit_flags_summary_and_time(example_trace, tmp_path):
    def f(t):
        t["summary"]["blocked"] = 5
        t["steps"][5]["time"] = 0.0
    code, out = tamper(example_trace, tmp_path, f)
    assert code == 2
    assert "summary says blocked=5 but the steps show 0" in out and "step times go backwards" in out


def test_audit_flags_orphan_approval(example_trace, tmp_path):
    def f(t):
        t["steps"].insert(3, {"step": 0, "type": "approval", "approved": True, "turn": 2, "call_id": 1,
                              "time": 0.004})
        for i, s in enumerate(t["steps"], 1):
            s["step"] = i
    code, out = tamper(example_trace, tmp_path, f)
    assert code == 2 and "did not need approval" in out


# ---------------------------------------------------------------- untrusted input


def test_control_characters_are_escaped(tmp_path):
    evil = "ok\x1b[2J\x1b]0;pwned\x07\rFAKE: allowed\u202edesrever\u200b"
    trace = {"status": "completed", "status_reason": evil, "steps": [
        {"step": 1, "type": "llm", "output": evil, "time": 0, "turn": 1}], "run": {"task": evil}}
    p = tmp_path / "t.json"
    p.write_text(json.dumps(trace))
    code, out = replay(p)
    assert code == 0
    for bad in ("\x1b", "\x07", "\r", "\u202e", "\u200b"):
        assert bad not in out
    assert "\\x1b[2J" in out and "\\u202e" in out and "\\x0d" in out


def test_safe_escapes_backslash_so_escapes_cannot_be_faked():
    assert safe("a\\x1bb") == "a\\\\x1bb"
    assert safe("\x1b") == "\\x1b"


@pytest.mark.parametrize("content, msg", [
    (None, "cannot read"),
    (b"{not json", "is not valid JSON"),
    (b"\xff\xfe", "is not UTF-8"),
    (b"[1, 2]", "top level must be a JSON object"),
    (b'{"status": "completed"}', "has no 'steps' list"),
    (b"[" * 100000 + b"]" * 100000, "nested too deeply"),
])
def test_load_errors_are_one_line_messages(tmp_path, content, msg):
    p = tmp_path / "t.json"
    if content is not None:
        p.write_bytes(content)
    code, out = replay(p)
    assert code == 1
    assert msg in out and "Traceback" not in out


def test_size_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(replay_mod, "MAX_TRACE_BYTES", 100)
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"steps": [], "pad": "x" * 200}))
    with pytest.raises(ReplayError, match="larger than"):
        load_trace(p)


def test_garbage_steps_do_not_crash(tmp_path):
    trace = {"status": 7, "steps": [1, "x", None, {"type": "tool_call"}, {"type": "policy_decision", "call_id": 9},
                                    {"type": "tool_result", "call_id": [1]}, {"type": "weird", "step": "a"},
                                    {"step": 8, "type": "tool_result", "result": 5, "details": "no"}],
             "summary": "no", "run": [], "policy": {"tools": 3}, "budget": {"tool_calls": "x"}, "warnings": 4}
    p = tmp_path / "t.json"
    p.write_text(json.dumps(trace))
    code, out = replay(p)
    assert code == 2, out
    assert "audit     FAILED" in out and "Traceback" not in out


def test_random_corruption_never_raises(example_trace):
    base = json.loads(example_trace.read_text())
    values = [None, True, -1, 1.5, "", "\x1b", [], {}, [1], {"a": 1}, "allowed", "needs_approval"]
    rng = random.Random(1234)
    for _ in range(500):
        t = copy.deepcopy(base)
        for _ in range(rng.randint(1, 4)):
            step = rng.choice(t["steps"]) if t["steps"] else t
            if isinstance(step, dict) and step:
                key = rng.choice(list(step))
                if rng.random() < 0.3:
                    del step[key]
                else:
                    step[key] = rng.choice(values)
            if rng.random() < 0.1 and t["steps"]:
                t["steps"][rng.randrange(len(t["steps"]))] = rng.choice(values)
        lines, problems = render(t, "fuzz")
        assert isinstance(problems, list) and all(isinstance(line, str) for line in lines)
        assert problems == audit(t)


# ---------------------------------------------------------------- read-only


def test_replay_does_not_modify_the_trace(example_trace):
    before = (example_trace.read_bytes(), example_trace.stat().st_mtime_ns)
    replay(example_trace)
    replay(example_trace, "--full")
    assert (example_trace.read_bytes(), example_trace.stat().st_mtime_ns) == before


def test_replay_module_cannot_execute_anything():
    """replay.py imports only parsing and text modules: no tools, sandbox, subprocess or os."""
    tree = ast.parse(Path(replay_mod.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "json", "unicodedata", "pathlib", "typing"}, imported


def test_wrapper_replay_end_to_end(example_trace):
    proc = subprocess.run([ROOT / "agentbox", "replay", "--trace", example_trace], capture_output=True, text=True,
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "audit     OK" in proc.stdout
