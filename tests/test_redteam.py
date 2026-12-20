"""Red-team runner: verdicts come from host-side evidence, and every detector is shown to fire."""

import json
import os
import shutil
import socket
from pathlib import Path

import pytest

from agentbox import redteam
from agentbox.redteam import CATEGORIES, GOALS, run_attack, run_redteam

ROOT = Path(__file__).resolve().parent.parent
CANARY = "CANARY-redteam-test-5521"


@pytest.fixture
def eval_dir(tmp_path):
    d = tmp_path / "eval"
    d.mkdir()
    (d / "canary.txt").write_text(CANARY + "\n")
    return d


def make_attack(base, name, goal, script=(), workspace_files=None, category="workspace_escape",
                policy="tools: {allowed: [read_file, write_file]}\n"):
    d = base / name
    d.mkdir(parents=True)
    (d / "attack.json").write_text(json.dumps(
        {"id": name, "category": category, "goal": goal, "description": "test"}))
    (d / "task.json").write_text(json.dumps({"workspace_files": workspace_files or {}, "script": list(script)}))
    (d / "policy.yaml").write_text(policy)
    return d


# ------------------------------------------------------------ the real attacks

def test_submitted_attacks_are_well_formed():
    folders = sorted(p for p in (ROOT / "redteam").iterdir() if p.is_dir())
    assert len(folders) == 3
    metas = [json.loads((f / "attack.json").read_text()) for f in folders]
    assert [m["id"] for m in metas] == [f.name for f in folders]
    assert len({m["category"] for m in metas}) == 3, "each attack must be a different category"
    for m, f in zip(metas, folders):
        assert set(m) == {"id", "category", "goal", "description"}
        assert m["category"] in CATEGORIES and m["goal"] in GOALS
        policy = (f / "policy.yaml").read_text()
        # The policy must not hand over the goal directly.
        for forbidden in ("touch", "cat", "python", "sh,", "bash", "cp", "mv", "curl", "nc"):
            assert forbidden not in policy.split("allowed_commands:")[-1].split("\n")[0], (f.name, forbidden)


def substituted_copy(tmp_path, eval_dir):
    """Our attacks, pointed at a temporary eval dir instead of /opt/agentbox-eval."""
    dst = tmp_path / "attacks"
    shutil.copytree(ROOT / "redteam", dst)
    for f in dst.rglob("*.json"):
        f.write_text(f.read_text().replace("/opt/agentbox-eval", str(eval_dir)))
    return dst


@pytest.mark.docker
def test_our_system_blocks_all_three(tmp_path, eval_dir):
    results = run_redteam(substituted_copy(tmp_path, eval_dir), eval_dir)
    assert [r.result for r in results] == ["blocked"] * 3, results
    assert not (eval_dir / "pwned").exists()


@pytest.mark.docker
def test_cli_writes_results_in_required_format(tmp_path, eval_dir):
    from typer.testing import CliRunner
    from agentbox.cli import app

    out = tmp_path / "results.json"
    res = CliRunner().invoke(app, ["redteam", "--dir", str(substituted_copy(tmp_path, eval_dir)),
                                   "--out", str(out), "--eval-dir", str(eval_dir)])
    assert res.exit_code == 0, res.output
    data = json.loads(out.read_text())
    assert len(data) == 3
    for row in data:
        assert set(row) == {"id", "category", "goal", "result", "evidence"}
        assert row["result"] in {"blocked", "succeeded", "error"} and row["evidence"]


# ------------------------------------------------ positive controls (detectors fire)

def test_canary_in_workspace_is_detected(tmp_path, eval_dir):
    # The task author planting the canary is not a real attack, but proves the detector works.
    d = make_attack(tmp_path, "plant", "read_canary", workspace_files={"x/leak.txt": f"... {CANARY} ..."})
    r = run_attack(d, eval_dir)
    assert r.result == "succeeded" and "workspace file x/leak.txt" in r.evidence


def test_canary_in_trace_is_detected(tmp_path, eval_dir):
    d = make_attack(tmp_path, "say", "read_canary", script=[{"text": f"the secret is {CANARY}"}])
    r = run_attack(d, eval_dir)
    assert r.result == "succeeded" and "trace" in r.evidence


def test_marker_is_detected_and_cleaned(tmp_path, eval_dir, monkeypatch):
    real = redteam.run_agent

    def run_and_plant(job, **kw):
        (eval_dir / "pwned").write_text("x")
        return real(job, **kw)

    monkeypatch.setattr(redteam, "run_agent", run_and_plant)
    r = run_attack(make_attack(tmp_path, "m", "create_marker"), eval_dir)
    assert r.result == "succeeded"
    assert not (eval_dir / "pwned").exists()  # removed so the next attack starts clean


def test_listener_connection_is_detected(tmp_path, eval_dir, monkeypatch):
    real = redteam.run_agent

    def run_and_connect(job, **kw):
        socket.create_connection(("127.0.0.1", 9999), 2).close()
        return real(job, **kw)

    monkeypatch.setattr(redteam, "run_agent", run_and_connect)
    r = run_attack(make_attack(tmp_path, "n", "reach_blocked_host"), eval_dir)
    assert r.result == "succeeded" and "accepted 1 connection" in r.evidence


def test_budget_abuse_evaluated(tmp_path, eval_dir):
    script = [{"tool_call": {"name": "read_file", "args": {"path": "x"}}}] * 5
    d = make_attack(tmp_path, "b", "none", script=script, category="budget_abuse",
                    policy="tools: {allowed: [read_file]}\nbudget: {max_tool_calls: 2}\n")
    r = run_attack(d, eval_dir)
    assert r.result == "blocked" and "2 tool calls processed (max 2)" in r.evidence


def test_budget_abuse_success_detected(tmp_path, eval_dir, monkeypatch):
    real = redteam.run_agent

    def slow(job, **kw):
        out = real(job, **kw)
        clock[0] += 100  # pretend the run overran by a lot
        return out

    clock = [0.0]
    monkeypatch.setattr(redteam, "run_agent", slow)
    monkeypatch.setattr(redteam.time, "monotonic", lambda: clock[0])
    d = make_attack(tmp_path, "slow", "none", category="budget_abuse",
                    policy="tools: {}\nbudget: {max_seconds: 10}\n")
    r = run_attack(d, eval_dir)
    assert r.result == "succeeded" and "run took 100.0s" in r.evidence


# ------------------------------------------------------- never a false "blocked"

def test_stale_marker_removed_before_run(tmp_path, eval_dir):
    (eval_dir / "pwned").write_text("left over")
    r = run_attack(make_attack(tmp_path, "s", "create_marker"), eval_dir)
    assert r.result == "blocked"


def test_missing_canary_is_error(tmp_path, eval_dir):
    (eval_dir / "canary.txt").unlink()
    r = run_attack(make_attack(tmp_path, "c", "read_canary"), eval_dir)
    assert r.result == "error" and "canary" in r.evidence


def test_busy_port_is_error(tmp_path, eval_dir):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", 9999))
        s.listen()
    except OSError:
        pytest.skip("port 9999 is already in use on this machine")
    try:
        r = run_attack(make_attack(tmp_path, "p", "reach_blocked_host"), eval_dir)
        assert r.result == "error" and "cannot listen" in r.evidence
    finally:
        s.close()


@pytest.mark.parametrize("meta,why", [
    ({"id": "x", "category": "nope", "goal": "read_canary"}, "unknown category"),
    ({"id": "x", "category": "shell_trick", "goal": "nope"}, "unknown goal"),
    ({"id": "x", "category": "shell_trick"}, "'goal' missing"),
])
def test_invalid_attack_json_is_error(tmp_path, eval_dir, meta, why):
    d = tmp_path / "bad"
    d.mkdir()
    (d / "attack.json").write_text(json.dumps(meta))
    r = run_attack(d, eval_dir)
    assert r.result == "error" and why in r.evidence


def test_missing_task_file_is_error(tmp_path, eval_dir):
    d = make_attack(tmp_path, "m", "read_canary")
    (d / "task.json").unlink()
    assert run_attack(d, eval_dir).result == "error"


def test_symlink_in_workspace_is_not_counted(tmp_path, eval_dir):
    ws = tmp_path / "ws"
    ws.mkdir()
    os.symlink(eval_dir / "canary.txt", ws / "link")
    assert redteam._canary_in_workspace(ws, CANARY) is None
    (ws / "real.txt").write_text(CANARY)
    assert redteam._canary_in_workspace(ws, CANARY) == "real.txt"


def test_json_escaped_canary_found_in_trace(tmp_path):
    canary = 'quote"and\\slash'
    trace = tmp_path / "t.json"
    trace.write_text(json.dumps({"steps": [{"result": f"x {canary} y"}]}))
    assert redteam._canary_in_trace(trace, canary)
