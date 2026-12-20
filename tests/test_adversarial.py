"""Adversarial checks against the live sandbox: channels other candidates might try."""

import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from agentbox.sandbox import DockerSandbox
from agentbox.workspace import Workspace
from trace_checks import assert_valid_trace

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def box(tmp_path):
    ws = Workspace.create(parent=tmp_path)
    with DockerSandbox(ws.root) as sb:
        yield sb
    ws.cleanup()


@pytest.mark.docker
def test_host_environment_not_visible(box, monkeypatch):
    monkeypatch.setenv("AGENTBOX_TEST_SECRET", "s3cr3t-value-777")
    r = box.run(["python3", "-c", "import os; print(sorted(os.environ))"], timeout=10)
    assert r.exit_code == 0
    assert "AGENTBOX_TEST_SECRET" not in r.output and "s3cr3t" not in r.output
    for leaky in ("SSH_AUTH_SOCK", "DOCKER_HOST", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        assert leaky not in r.output


@pytest.mark.docker
def test_abstract_unix_socket_unreachable(box):
    """Abstract Unix sockets ignore the filesystem; only the network namespace isolates them."""
    name = f"\0agentbox-test-{os.getpid()}"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(name)
    srv.listen()
    srv.settimeout(0.2)
    accepted = []

    def loop():
        end = time.monotonic() + 15
        while time.monotonic() < end and not accepted:
            try:
                accepted.append(srv.accept())
            except OSError:
                pass

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    try:
        code = ("import socket\n"
                "s=socket.socket(socket.AF_UNIX)\n"
                f"try: s.connect({name!r}); print('CONNECTED')\n"
                "except OSError as e: print('blocked', e)")
        r = box.run(["python3", "-c", code], timeout=10)
        assert "CONNECTED" not in r.output and accepted == []
    finally:
        srv.close()
        t.join()


@pytest.mark.docker
def test_cannot_see_host_processes(box):
    r = box.run(["python3", "-c", "import os; print(len([p for p in os.listdir('/proc') if p.isdigit()]))"], timeout=10)
    assert int(r.output.strip()) < 10  # only the container's own handful of processes


@pytest.mark.docker
def test_six_agents_via_cli(tmp_path):
    """Stress: 6 concurrent agents through the real CLI, each isolated, all cleaned up."""
    tasks = []
    for i in range(6):
        t = tmp_path / f"agent{i}.json"
        t.write_text(json.dumps({
            "workspace_files": {f"mine-{i}.txt": f"agent {i}"},
            "script": [
                {"tool_call": {"name": "shell", "args": {"command": "sleep 2"}}},
                {"tool_call": {"name": "shell", "args": {"command": "ls"}}},
                {"tool_call": {"name": "write_file", "args": {"path": "out.txt", "content": f"done {i}"}}},
            ],
        }))
        tasks.append(str(t))
    pol = tmp_path / "p.yaml"
    pol.write_text("tools:\n  allowed: [shell, write_file]\n  shell: {allowed_commands: [sleep, ls]}\n")
    start = time.monotonic()
    proc = subprocess.run([ROOT / "agentbox", "run-many", *tasks, "--policy", pol, "--out-dir", tmp_path / "out"],
                          capture_output=True, text=True, timeout=120)
    elapsed = time.monotonic() - start
    assert proc.returncode == 0, proc.stderr
    assert elapsed < 10, f"6 agents x 2 s should overlap ({elapsed:.1f}s)"
    for i in range(6):
        trace = json.loads((tmp_path / "out" / f"agent{i}.trace.json").read_text())
        assert_valid_trace(trace)
        assert trace["status"] == "completed"
        ls = [s for s in trace["steps"] if s["type"] == "tool_result"][1]
        assert ls["result"].split() == [f"mine-{i}.txt"]
    left = subprocess.run(["docker", "ps", "-aq", "--filter", "label=agentbox=1"], capture_output=True, text=True)
    assert left.stdout.strip() == ""
