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


def test_workspace_escape_in_workspace_files(tmp_path):
    task = tmp_path / "task.json"
    target = tmp_path / "pwned"
    task.write_text(json.dumps({"workspace_files": {"../../../" + str(target): "x"}, "script": []}))
    out = tmp_path / "trace.json"
    res = invoke("--task", task, "--policy", EXAMPLE / "policy.yaml", "--out", out)
    assert res.exit_code == 1
    trace = json.loads(out.read_text())
    assert trace["status"] == "error" and "workspace_files" in trace["steps"][0]["message"]
    assert not target.exists()


def test_workspace_removed_by_default_and_kept_on_request(tmp_path, monkeypatch):
    import re
    import tempfile

    wsroot = tmp_path / "wsroot"
    wsroot.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(wsroot))
    args = ["--task", EXAMPLE / "task.json", "--policy", EXAMPLE / "policy.yaml", "--out", tmp_path / "t.json"]

    assert invoke(*args).exit_code == 0
    assert list(wsroot.iterdir()) == []  # removed by default

    res = invoke(*args, "--keep-workspace")
    assert res.exit_code == 0
    kept = Path(re.search(r"workspace kept at: (\S+)", res.output).group(1))
    assert kept.parent == wsroot
    assert (kept / "notes.txt").read_text() == "Meeting notes: ship v1 on Friday."


def test_run_many_writes_one_trace_per_task(tmp_path):
    tasks = []
    for name in ("a", "b", "c"):
        t = tmp_path / f"{name}.json"
        t.write_text(json.dumps({"script": [{"text": name}]}))
        tasks.append(str(t))
    res = runner.invoke(app, ["run-many", *tasks, "--policy", str(EXAMPLE / "policy.yaml"),
                              "--out-dir", str(tmp_path / "traces")])
    assert res.exit_code == 0, res.output
    for name in ("a", "b", "c"):
        trace = json.loads((tmp_path / "traces" / f"{name}.trace.json").read_text())
        assert trace["status"] == "completed" and trace["steps"][0]["output"] == name
