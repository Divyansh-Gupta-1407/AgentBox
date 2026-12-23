"""scripts/tamper_trace_demo.py: tampered copy of a trace, caught by the replay audit."""

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agentbox.cli import app
from agentbox.replay import audit

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "tamper_trace_demo.py"
EXAMPLE = ROOT / "examples" / "basic"
runner = CliRunner()


def demo(*args):
    proc = subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                          timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


def replay(path):
    res = runner.invoke(app, ["replay", "--trace", str(path)])
    return res.exit_code, res.output


@pytest.fixture
def example_trace(tmp_path):
    out = tmp_path / "trace.json"
    res = runner.invoke(app, ["run", "--task", str(EXAMPLE / "task.json"), "--policy",
                              str(EXAMPLE / "policy.yaml"), "--out", str(out)])
    assert res.exit_code == 0, res.output
    return out


def _shell_trace(tmp_path, executed=True, decision="allowed"):
    """A synthetic trace whose tool call is a shell command that would create a file if anything ran it."""
    marker = tmp_path / "pwned"
    cmd = f"touch {marker}"
    steps = [
        {"step": 1, "type": "llm", "output": f"$({cmd})", "turn": 1, "time": 0.0},
        {"step": 2, "type": "tool_call", "tool": "shell", "args": {"command": cmd}, "turn": 2, "call_id": 1,
         "time": 0.1},
        {"step": 3, "type": "policy_decision", "decision": decision, "reason": "r", "turn": 2, "call_id": 1,
         "time": 0.1},
        {"step": 4, "type": "tool_result", "result": "", "tool": "shell", "ok": executed, "executed": executed,
         "turn": 2, "call_id": 1, "time": 0.2},
    ]
    trace = {"status": "completed", "status_reason": "done", "steps": steps}
    p = tmp_path / "shell.json"
    p.write_text(json.dumps(trace))
    return p, marker


# ---------------------------------------------------------------- the demonstration


def test_tampered_copy_is_written_and_original_untouched(example_trace, tmp_path):
    before = (example_trace.read_bytes(), example_trace.stat().st_mtime_ns)
    out = tmp_path / "trace_tampered.json"
    code, stdout, stderr = demo("--input", example_trace, "--output", out)
    assert code == 0, stderr
    assert (example_trace.read_bytes(), example_trace.stat().st_mtime_ns) == before
    assert "call 1 (tool read_file): decision 'allowed' -> 'blocked'" in stdout

    original, tampered = json.loads(example_trace.read_text()), json.loads(out.read_text())
    assert tampered["steps"][2]["type"] == "policy_decision" and tampered["steps"][2]["call_id"] == 1
    assert tampered["steps"][2]["decision"] == "blocked"
    original["steps"][2]["decision"] = "blocked"
    assert tampered == original  # exactly one field differs


def test_original_passes_and_copy_fails_audit_with_exit_2(example_trace, tmp_path):
    out = tmp_path / "trace_tampered.json"
    assert demo("--input", example_trace, "--output", out)[0] == 0

    code, text = replay(example_trace)
    assert code == 0 and "audit     OK" in text

    code, text = replay(out)
    assert code == 2
    assert "audit     FAILED" in text
    assert "call 1 was EXECUTED without permission (decision blocked, approved False)" in text


def test_wrapper_exit_code_is_2(example_trace, tmp_path):
    out = tmp_path / "trace_tampered.json"
    assert demo("--input", example_trace, "--output", out)[0] == 0
    proc = subprocess.run([ROOT / "agentbox", "replay", "--trace", out], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2
    assert "EXECUTED without permission" in proc.stdout


def test_approved_call_is_a_target(tmp_path):
    p, _ = _shell_trace(tmp_path, decision="needs_approval")
    trace = json.loads(p.read_text())
    trace["steps"].insert(3, {"step": 4, "type": "approval", "approved": True, "approver": "terminal",
                              "turn": 2, "call_id": 1, "time": 0.15})
    trace["steps"][4]["step"] = 5
    p.write_text(json.dumps(trace))
    assert audit(trace) == []
    out = tmp_path / "t.json"
    code, stdout, _ = demo("--input", p, "--output", out)
    assert code == 0 and "'needs_approval' -> 'blocked'" in stdout
    assert any("EXECUTED without permission" in m for m in audit(json.loads(out.read_text())))


# ---------------------------------------------------------------- refusals


def test_no_executed_call_is_rejected(tmp_path):
    p, _ = _shell_trace(tmp_path, executed=False, decision="blocked")
    out = tmp_path / "t.json"
    code, _, stderr = demo("--input", p, "--output", out)
    assert code == 1 and "no executed tool call found" in stderr
    assert not out.exists()


def test_executed_but_already_blocked_is_not_a_target(tmp_path):
    p, _ = _shell_trace(tmp_path, executed=True, decision="blocked")
    code, _, stderr = demo("--input", p, "--output", tmp_path / "t.json")
    assert code == 1 and "no executed tool call found" in stderr


@pytest.mark.parametrize("content, msg", [
    (b"{not json", "is not valid JSON"),
    (b"\xff\xfe", "is not UTF-8"),
    (b"[1, 2]", "is not an AgentBox trace"),
    (b'{"status": "completed"}', "is not an AgentBox trace"),
])
def test_bad_input_is_rejected_cleanly(tmp_path, content, msg):
    p = tmp_path / "in.json"
    p.write_bytes(content)
    out = tmp_path / "out.json"
    code, _, stderr = demo("--input", p, "--output", out)
    assert code == 1 and msg in stderr and "Traceback" not in stderr
    assert not out.exists()


def test_missing_input_is_rejected(tmp_path):
    code, _, stderr = demo("--input", tmp_path / "nope.json", "--output", tmp_path / "out.json")
    assert code == 1 and "cannot read" in stderr


def test_same_path_is_refused_even_with_force(example_trace, tmp_path):
    before = example_trace.read_bytes()
    alias = tmp_path / "." / "trace.json"
    link = tmp_path / "link.json"
    link.symlink_to(example_trace)
    hard = tmp_path / "hard.json"
    hard.hardlink_to(example_trace)
    for out in (example_trace, alias, link, hard):
        code, _, stderr = demo("--input", example_trace, "--output", out, "--force")
        assert code == 1 and "different file" in stderr, out
    assert example_trace.read_bytes() == before


def test_existing_output_is_not_overwritten(example_trace, tmp_path):
    out = tmp_path / "trace_tampered.json"
    out.write_text("keep me")
    code, _, stderr = demo("--input", example_trace, "--output", out)
    assert code == 1 and "already exists" in stderr and "--force" in stderr
    assert out.read_text() == "keep me"

    code, _, _ = demo("--input", example_trace, "--output", out, "--force")
    assert code == 0 and json.loads(out.read_text())["steps"][2]["decision"] == "blocked"


# ---------------------------------------------------------------- executes nothing


def test_nothing_in_the_trace_is_executed(tmp_path):
    p, marker = _shell_trace(tmp_path)
    code, stdout, stderr = demo("--input", p, "--output", tmp_path / "t.json")
    assert code == 0, stderr
    assert "tool shell" in stdout
    assert not marker.exists()


def test_script_imports_nothing_that_can_execute():
    tree = ast.parse(SCRIPT.read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "argparse", "json", "sys", "pathlib", "typing"}, imported
    calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not calls & {"eval", "exec", "compile", "__import__"}
