import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from agentbox.cli import app

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "basic"
runner = CliRunner()


def invoke(*args):
    return runner.invoke(app, ["run", *map(str, args)])


def test_run_example_writes_trace(tmp_path):
    out = tmp_path / "trace.json"
    res = invoke("--task", EXAMPLE / "task.json", "--policy", EXAMPLE / "policy.yaml", "--out", out)
    assert res.exit_code == 0, res.output
    trace = json.loads(out.read_text())
    assert trace["status"] == "completed"
    assert [s["type"] for s in trace["steps"]] == [
        "llm",
        "tool_call", "policy_decision", "tool_result",
        "tool_call", "policy_decision", "tool_result",
        "llm",
    ]
    assert [s["step"] for s in trace["steps"]] == list(range(1, 9))


def test_invalid_task_still_writes_error_trace(tmp_path):
    bad = tmp_path / "task.json"
    bad.write_text('{"script": [{}]}')
    out = tmp_path / "trace.json"
    res = invoke("--task", bad, "--policy", EXAMPLE / "policy.yaml", "--out", out)
    assert res.exit_code == 1
    trace = json.loads(out.read_text())
    assert trace["status"] == "error" and trace["steps"][0]["type"] == "error"


def test_unknown_policy_field_warning_in_trace(tmp_path):
    pol = tmp_path / "p.yaml"
    pol.write_text("tools:\n  alowed: [shell]\n")
    out = tmp_path / "trace.json"
    res = invoke("--task", EXAMPLE / "task.json", "--policy", pol, "--out", out)
    assert res.exit_code == 0
    assert json.loads(out.read_text())["warnings"] == ["unknown policy field ignored: tools.alowed"]


def test_unwritable_output(tmp_path):
    res = invoke("--task", EXAMPLE / "task.json", "--policy", EXAMPLE / "policy.yaml",
                 "--out", tmp_path / "no" / "such" / "dir" / "t.json")
    assert res.exit_code == 1


def test_wrapper_script_end_to_end(tmp_path):
    # Run from tmp_path with a hostile yaml.py there: -P must stop it shadowing PyYAML.
    (tmp_path / "yaml.py").write_text("raise SystemExit('shadowed!')\n")
    out = tmp_path / "trace.json"
    proc = subprocess.run(
        [ROOT / "agentbox", "run", "--task", EXAMPLE / "task.json",
         "--policy", EXAMPLE / "policy.yaml", "--out", out],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(out.read_text())["status"] == "completed"
