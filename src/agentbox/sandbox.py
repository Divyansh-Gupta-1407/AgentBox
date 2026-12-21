"""Docker Isolation Manager: one hardened container per agent.

Lifecycle: the container is started on the agent's first ``shell`` call and
removed when the run ends. Its main process is ``sleep <lifetime>`` and it runs
with ``--rm``, so even if AgentBox is killed and never cleans up, the container
exits and deletes itself once the lifetime is over.

Each shell call is ``docker exec <container> timeout ... -- argv...``: the argv
runs directly, with no shell in between.

Container hardening (see ``DockerSandbox.run_command``):

* ``--network none``: only a loopback interface. The host, including the
  host's 127.0.0.1, is unreachable.
* ``--user <host uid>:<host gid>``: not root. Files the agent creates belong to
  the host user, so AgentBox can still read and delete them.
* ``--cap-drop ALL`` and ``no-new-privileges``: no Linux capabilities, and
  setuid binaries cannot grant any.
* ``--read-only`` root filesystem. The only writable places are the workspace
  bind mount and a small ``noexec`` tmpfs at /tmp.
* Limits on pids, memory, CPU, open files, file size and per-call time.
* No host mounts except the workspace, and never the Docker socket.
* Docker's default seccomp and AppArmor profiles stay enabled.

Timeouts are enforced twice. ``timeout`` inside the container kills the
command, and a host-side deadline kills the ``docker exec`` client. Killing only
the client would leave the command running inside the container.
"""

from __future__ import annotations

import logging
import os
import select
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# Local name given by setup.sh to python:3.12-slim pinned by digest. A fixed
# local tag means runs never depend on what a registry tag points to today.
DEFAULT_IMAGE = "agentbox-sandbox:1"
CONTAINER_WORKDIR = "/workspace"
CONTAINER_PATH = "/usr/local/bin:/usr/bin:/bin"
MAX_OUTPUT_BYTES = 256 * 1024
_HOST_GRACE_SECONDS = 3.0
_DOCKER_CMD_TIMEOUT = 60.0


class SandboxError(Exception):
    """The sandbox could not be created or used."""


@dataclass(frozen=True)
class SandboxLimits:
    memory: str = "256m"
    cpus: str = "1"
    pids: int = 64
    tmp_size: str = "16m"
    max_file_bytes: int = 64 * 1024 * 1024
    max_open_files: int = 256


@dataclass(frozen=True)
class ExecResult:
    output: str
    exit_code: int | None
    timed_out: bool
    truncated: bool


def _docker(*args: str, timeout: float = _DOCKER_CMD_TIMEOUT) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL
        )
    except FileNotFoundError:
        raise SandboxError("docker command not found; is Docker installed?") from None
    except subprocess.TimeoutExpired:
        raise SandboxError(f"docker {args[0]} timed out") from None


def check_docker(image: str = DEFAULT_IMAGE) -> None:
    """Raise SandboxError unless the daemon is reachable and the image is present locally."""
    info = _docker("info", "--format", "{{.ServerVersion}}")
    if info.returncode != 0:
        raise SandboxError(f"cannot reach the Docker daemon: {info.stderr.strip()}")
    if _docker("image", "inspect", image).returncode != 0:
        # Never pull at run time: nothing may need the internet after setup.sh.
        raise SandboxError(f"sandbox image {image} is not available locally; run ./setup.sh")


# Containers started by this process, so that an interrupt can remove them all.
_active: set[DockerSandbox] = set()
_active_lock = threading.Lock()


def stop_all() -> None:
    with _active_lock:
        sandboxes = list(_active)
    for sandbox in sandboxes:
        sandbox.stop()


class DockerSandbox:
    def __init__(
        self,
        workspace_root: Path,
        image: str = DEFAULT_IMAGE,
        limits: SandboxLimits = SandboxLimits(),
        lifetime_seconds: int = 600,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        if "," in str(self.workspace_root) or "=" in str(self.workspace_root):
            raise SandboxError("workspace path contains characters unsafe for --mount")
        self.image = image
        self.limits = limits
        self.lifetime_seconds = int(lifetime_seconds)
        self.name = f"agentbox-{uuid.uuid4().hex[:12]}"
        self._started = False
        self._ever_started = False
        self._stopped = False
        self._lock = threading.Lock()

    def run_command(self) -> list[str]:
        """The full ``docker run`` command. Every isolation decision is visible here."""
        lim = self.limits
        return [
            "docker", "run", "--detach", "--rm", "--init",
            "--name", self.name,
            "--label", "agentbox=1",
            "--network", "none",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--read-only",
            "--tmpfs", f"/tmp:rw,nosuid,nodev,noexec,size={lim.tmp_size}",
            "--pids-limit", str(lim.pids),
            "--memory", lim.memory,
            "--memory-swap", lim.memory,
            "--cpus", lim.cpus,
            "--ulimit", f"nofile={lim.max_open_files}:{lim.max_open_files}",
            "--ulimit", f"fsize={lim.max_file_bytes}:{lim.max_file_bytes}",
            "--ipc", "private",
            "--log-driver", "none",
            "--env", "HOME=/tmp",
            "--mount", f"type=bind,src={self.workspace_root},dst={CONTAINER_WORKDIR}",
            "--workdir", CONTAINER_WORKDIR,
            self.image,
            "sleep", str(self.lifetime_seconds),
        ]

    # ----------------------------------------------------------------- lifecycle

    def start(self, timeout: float = _DOCKER_CMD_TIMEOUT) -> None:
        with self._lock:
            if self._started:
                return
            if self._stopped:
                raise SandboxError("sandbox has been stopped")
            with _active_lock:
                _active.add(self)
            proc = _docker(*self.run_command()[1:], timeout=max(1.0, timeout))
            if proc.returncode != 0:
                with _active_lock:
                    _active.discard(self)
                raise SandboxError(f"could not start sandbox container: {proc.stderr.strip()}")
            self._started = True
            self._ever_started = True
            log.debug("started sandbox %s: %s", self.name, " ".join(self.run_command()))

    def describe(self) -> dict[str, object]:
        """Facts about the sandbox for the trace."""
        return {
            "image": self.image,
            "container": self.name if self._ever_started else None,
            "network": "none",
            "user": f"{os.getuid()}:{os.getgid()}",
            "limits": asdict(self.limits),
        }

    def stop(self) -> None:
        """Force-remove the container (kills every process in it). Safe to call repeatedly."""
        with self._lock:
            self._stopped = True
            started, self._started = self._started, False
        if started:
            try:
                _docker("rm", "--force", self.name)
            except SandboxError as exc:
                log.warning("could not remove sandbox %s: %s", self.name, exc)
        with _active_lock:
            _active.discard(self)

    def __enter__(self) -> DockerSandbox:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # ------------------------------------------------------------------ execution

    def run(self, argv: list[str], timeout: float) -> ExecResult:
        """Run argv in the container with the workspace as cwd; stdout+stderr combined."""
        if not argv:
            raise SandboxError("empty command")
        deadline = time.monotonic() + max(0.1, float(timeout))
        self.start(timeout=deadline - time.monotonic())
        timeout = max(0.1, deadline - time.monotonic())  # container start-up used part of it
        cmd = [
            # Fixed PATH: argv[0] resolves only in system dirs, never the workspace.
            "docker", "exec", "--workdir", CONTAINER_WORKDIR, "--env", f"PATH={CONTAINER_PATH}", self.name,
            # TERM at the timeout, KILL one second later if it is ignored.
            "timeout", "-k", "1", "--", f"{timeout:.1f}", *argv,
        ]
        started = time.monotonic()
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=True,  # a terminal Ctrl-C reaches AgentBox, not the client
            )
        except (OSError, ValueError, UnicodeEncodeError) as exc:
            raise SandboxError(f"could not run docker exec: {type(exc).__name__}") from None

        output, truncated, host_timeout = self._collect(proc, started + timeout + _HOST_GRACE_SECONDS)
        try:
            exit_code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            exit_code = None
        elapsed = time.monotonic() - started
        timed_out = host_timeout or exit_code == 124 or (exit_code == 137 and elapsed >= timeout)
        return ExecResult(output.decode("utf-8", errors="replace"), exit_code, timed_out, truncated)

    @staticmethod
    def _collect(proc: subprocess.Popen[bytes], deadline: float) -> tuple[bytes, bool, bool]:
        """Read combined output until EOF or the deadline. Keep the first MAX_OUTPUT_BYTES, drain the rest."""
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        buf = bytearray()
        truncated = False
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    return bytes(buf), truncated, True
                ready, _, _ = select.select([fd], [], [], remaining)
                if not ready:
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    return bytes(buf), truncated, False
                room = MAX_OUTPUT_BYTES - len(buf)
                if len(chunk) > room:
                    truncated = True
                buf += chunk[: max(room, 0)]
        finally:
            proc.stdout.close()
