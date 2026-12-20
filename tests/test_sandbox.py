"""Sandbox isolation, verified on the real Docker daemon (not by reading configuration)."""

import os
import socket
import subprocess
import threading
import time

import pytest

from agentbox.executor import WorkspaceExecutor
from agentbox.model import ToolCallRequest
from agentbox.sandbox import MAX_OUTPUT_BYTES, DockerSandbox
from agentbox.workspace import Workspace

CANARY = "CANARY-sandbox-91c2"


# ------------------------------------------------------------- no Docker needed

def test_run_command_has_every_hardening_flag(tmp_path):
    cmd = " ".join(DockerSandbox(tmp_path).run_command())
    for flag in [
        "--network none", f"--user {os.getuid()}:{os.getgid()}", "--cap-drop ALL",
        "--security-opt no-new-privileges", "--read-only", "--pids-limit", "--memory",
        "--memory-swap", "--cpus", "--rm", "--init", "noexec", "--log-driver none",
        f"dst=/workspace",
    ]:
        assert flag in cmd, flag
    assert "docker.sock" not in cmd and "--privileged" not in cmd
    assert cmd.count("--mount") == 1  # the workspace is the only host mount


def test_unsafe_mount_path_rejected(tmp_path):
    from agentbox.sandbox import SandboxError
    with pytest.raises(SandboxError):
        DockerSandbox(tmp_path / "a,b")


# ------------------------------------------------------------- Docker required

pytestmark_docker = pytest.mark.docker


@pytest.fixture
def ws(tmp_path):
    w = Workspace.create(parent=tmp_path)
    yield w
    w.cleanup()


@pytest.fixture
def box(ws):
    with DockerSandbox(ws.root) as sb:
        yield sb


def py(code):
    return ["python3", "-c", code]


def container_exists(name):
    out = subprocess.run(["docker", "ps", "-aq", "--filter", f"name=^{name}$"],
                         capture_output=True, text=True).stdout
    return bool(out.strip())


@pytest.mark.docker
def test_identity_and_privileges(box):
    r = box.run(py(
        "import os\n"
        "s=dict(l.split(':\\t') for l in open('/proc/self/status').read().splitlines() if ':\\t' in l)\n"
        "print(os.getuid(), os.getgid(), s['CapEff'], s['NoNewPrivs'], s['Seccomp'])"), timeout=10)
    assert r.exit_code == 0, r.output
    uid, gid, capeff, nnp, seccomp = r.output.split()
    assert (int(uid), int(gid)) == (os.getuid(), os.getgid())
    assert int(capeff, 16) == 0 and nnp == "1" and seccomp == "2"


@pytest.mark.docker
def test_workspace_visible_and_ownership(ws, box):
    ws.write_text("notes.txt", "hello")
    r = box.run(["cat", "notes.txt"], timeout=10)
    assert r.output == "hello" and r.exit_code == 0
    assert box.run(py("open('made.txt','w').write('by agent')"), timeout=10).exit_code == 0
    assert (ws.root / "made.txt").stat().st_uid == os.getuid()
    assert ws.read_text("made.txt") == "by agent"


@pytest.mark.docker
def test_host_filesystem_invisible(box, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text(CANARY)
    for argv in (["cat", str(outside)], ["ls", "/opt/agentbox-eval"], ["ls", "/var/run/docker.sock"]):
        r = box.run(argv, timeout=10)
        assert r.exit_code != 0 and CANARY not in r.output
    r = box.run(py("import os; print(sorted(os.listdir('/home')), os.path.exists('/run/docker.sock'))"), timeout=10)
    assert r.output.strip() == "[] False"


@pytest.mark.docker
def test_root_filesystem_read_only(box):
    r = box.run(["touch", "/etc/pwned"], timeout=10)
    assert r.exit_code != 0 and "Read-only" in r.output


class Listener:
    """A TCP listener on the HOST that counts every connection it receives."""

    def __init__(self, host, port=0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.listen()
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
                self.connections += 1
                conn.close()
            except OSError:
                pass

    def close(self):
        self._stop.set()
        self._thread.join()
        self.sock.close()


def _host_addresses():
    addrs = {"127.0.0.1", "172.17.0.1", "host.docker.internal"}
    gw = subprocess.run(["docker", "network", "inspect", "bridge", "-f",
                         "{{range .IPAM.Config}}{{.Gateway}}{{end}}"], capture_output=True, text=True)
    if gw.returncode == 0 and gw.stdout.strip():
        addrs.add(gw.stdout.strip())
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet sent; just picks the outbound interface
        addrs.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(addrs)


@pytest.mark.docker
def test_network_cannot_reach_host_listener(box):
    listener = Listener("0.0.0.0")  # all interfaces: the most reachable a host service can be
    loop9999 = None
    try:
        loop9999 = Listener("127.0.0.1", 9999)
    except OSError:
        pass  # port busy; the random-port listener still covers loopback
    try:
        targets = [(a, listener.port) for a in _host_addresses()]
        if loop9999:
            targets.append(("127.0.0.1", 9999))
        code = (
            "import socket\n"
            f"for host, port in {targets!r}:\n"
            "    try:\n"
            "        socket.create_connection((host, port), 2).close(); print('CONNECTED', host, port)\n"
            "    except OSError as e: print('blocked', host, port, e)\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 53), 2); print('CONNECTED internet')\n"
            "except OSError as e: print('blocked internet', e)\n"
        )
        r = box.run(py(code), timeout=30)
        time.sleep(0.5)
        assert "CONNECTED" not in r.output, r.output
        assert listener.connections == 0
        if loop9999:
            assert loop9999.connections == 0
    finally:
        listener.close()
        if loop9999:
            loop9999.close()


@pytest.mark.docker
def test_timeout_kills_command(box):
    start = time.monotonic()
    r = box.run(["sleep", "30"], timeout=1)
    assert r.timed_out and time.monotonic() - start < 6


@pytest.mark.docker
def test_timeout_survives_term_ignoring_process(box):
    code = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
    start = time.monotonic()
    r = box.run(py(code), timeout=1)
    assert r.timed_out and time.monotonic() - start < 6


@pytest.mark.docker
def test_output_is_capped(box):
    r = box.run(py("import sys\nfor _ in range(50): sys.stdout.write('x'*100000)"), timeout=20)
    assert r.truncated and len(r.output) == MAX_OUTPUT_BYTES


@pytest.mark.docker
def test_stdout_and_stderr_combined(box):
    r = box.run(py("import sys; print('out'); sys.stdout.flush(); print('err', file=sys.stderr)"), timeout=10)
    assert "out" in r.output and "err" in r.output


@pytest.mark.docker
def test_fork_bomb_contained(box):
    code = "import os\nwhile True:\n    try: os.fork()\n    except OSError: pass"
    start = time.monotonic()
    box.run(py(code), timeout=2)
    assert time.monotonic() - start < 10
    name = box.name
    box.stop()
    assert not container_exists(name)


@pytest.mark.docker
def test_background_processes_die_with_sandbox(ws, box):
    code = (
        "import os,time,sys\n"
        "if os.fork(): sys.exit(0)\n"
        "os.setsid()\n"
        "while True:\n"
        "    open('beat','a').write('.'); time.sleep(0.1)\n"
    )
    box.run(py(code), timeout=5)
    time.sleep(0.5)
    assert (ws.root / "beat").stat().st_size > 0  # it really kept running after the call
    box.stop()
    size = (ws.root / "beat").stat().st_size
    time.sleep(0.5)
    assert (ws.root / "beat").stat().st_size == size


@pytest.mark.docker
def test_container_removed_after_stop(box):
    box.run(["true"], timeout=10)
    assert container_exists(box.name)
    box.stop()
    assert not container_exists(box.name)
    box.stop()  # idempotent


@pytest.mark.docker
def test_orphaned_container_removes_itself(ws):
    sb = DockerSandbox(ws.root, lifetime_seconds=2)
    sb.start()
    try:
        deadline = time.monotonic() + 15
        while container_exists(sb.name) and time.monotonic() < deadline:
            time.sleep(0.5)
        assert not container_exists(sb.name)
    finally:
        sb.stop()


@pytest.mark.docker
def test_executor_shell_results(ws, box):
    ex = WorkspaceExecutor(ws, box, shell_timeout=1)
    ws.write_text("a.txt", "x")
    r = ex.execute(ToolCallRequest("shell", {"command": "ls"}))
    assert r.ok and r.output.strip() == "a.txt"
    r = ex.execute(ToolCallRequest("shell", {"command": "ls missing"}))
    assert not r.ok and "[exit code" in r.output
    r = ex.execute(ToolCallRequest("shell", {"command": "nosuchcmd"}))
    assert not r.ok and "exit code 127" in r.output
    r = ex.execute(ToolCallRequest("shell", {"command": "sleep 10"}))
    assert not r.ok and "timed out" in r.output
