"""Workspace management: one private directory per agent, and safe file access.

Every path from an agent or a task file is untrusted. Defence has two layers:

1. Lexical checks (``split_path``): reject empty paths, NUL bytes, absolute
   paths and any ``..`` component, with a clear message.
2. Race-free resolution (``Workspace._open_dir``): open the path one component
   at a time, each relative to the directory file descriptor already held, and
   always with ``O_NOFOLLOW``. The kernel then refuses any symlink, and because
   the full path is never re-resolved, swapping a directory for a symlink
   mid-way (a TOCTOU race) cannot redirect us outside the workspace.

Only regular files are read or written. FIFOs, sockets and devices are refused,
so a named pipe cannot hang a read. Reads and writes are capped at 1 MiB.

Error messages mention only the agent's relative path, never host paths.
"""

from __future__ import annotations

import errno
import os
import shutil
import stat
import tempfile
from pathlib import Path

MAX_READ_BYTES = 1024 * 1024
MAX_WRITE_BYTES = 1024 * 1024
MAX_PATH_LENGTH = 4096

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class WorkspaceError(Exception):
    """A file operation was refused or failed. The message is safe to show the agent."""


def split_path(path: object) -> list[str]:
    """Validate an agent-supplied path and return its components."""
    if not isinstance(path, str):
        raise WorkspaceError("path must be a string")
    if not path:
        raise WorkspaceError("path is empty")
    if "\x00" in path:
        raise WorkspaceError("path contains a NUL byte")
    if len(path) > MAX_PATH_LENGTH:
        raise WorkspaceError("path is too long")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        raise WorkspaceError("path is not valid Unicode") from None
    if path.startswith("/"):
        raise WorkspaceError(
            f"{path}: absolute paths are not allowed; use a path relative to the workspace"
        )
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise WorkspaceError(f"{path}: '..' is not allowed in paths")
    return parts


def _translate(exc: OSError, path: str) -> WorkspaceError:
    messages = {
        errno.ELOOP: "symlinks are not allowed",
        errno.ENOTDIR: "a path component is not a directory (symlinks are not allowed)",
        errno.ENOENT: "no such file or directory",
        errno.EISDIR: "is a directory",
        errno.EACCES: "permission denied",
        errno.EPERM: "permission denied",
        errno.ENXIO: "not a regular file",
        errno.ENOSPC: "no space left in workspace",
        errno.ENAMETOOLONG: "file name too long",
    }
    reason = messages.get(exc.errno, f"operation failed ({errno.errorcode.get(exc.errno, exc.errno)})")
    return WorkspaceError(f"{path}: {reason}")


def _require_regular(fd: int, path: str) -> os.stat_result:
    st = os.fstat(fd)
    if stat.S_ISDIR(st.st_mode):
        raise WorkspaceError(f"{path}: is a directory")
    if not stat.S_ISREG(st.st_mode):
        raise WorkspaceError(f"{path}: not a regular file")
    return st


class Workspace:
    """An agent's private directory. Holds an fd to its root for safe, relative access."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._root_fd: int | None = os.open(self.root, _DIR_FLAGS)

    @classmethod
    def create(cls, parent: Path | None = None) -> Workspace:
        """Create a fresh, empty workspace (mode 0700) under ``parent`` or the system temp dir."""
        return cls(Path(tempfile.mkdtemp(prefix="agentbox-ws-", dir=parent)))

    # ----------------------------------------------------------------- lifecycle

    def close(self) -> None:
        if self._root_fd is not None:
            os.close(self._root_fd)
            self._root_fd = None

    def cleanup(self) -> None:
        """Close and delete the workspace. rmtree on Linux does not follow symlinks.

        The agent may have made a directory read-only (e.g. ``chmod 500``), which
        blocks deleting its contents. Its files belong to our user, so we restore
        write permission on the real (non-symlink) parent and retry. Call this only
        after the agent's sandbox is stopped, so nothing can swap paths meanwhile.
        """
        self.close()

        def make_writable_and_retry(func, path, _exc):  # type: ignore[no-untyped-def]
            parent = os.path.dirname(path)
            if not os.path.islink(parent):
                os.chmod(parent, 0o700)
            func(path)

        try:
            shutil.rmtree(self.root, onexc=make_writable_and_retry)
        except OSError:
            shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self) -> Workspace:
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()

    # ---------------------------------------------------------------- resolution

    def _open_dir(self, dirs: list[str], create: bool) -> int:
        """Return an fd for ``root/dirs...``, walking without following symlinks."""
        if self._root_fd is None:
            raise WorkspaceError("workspace is closed")
        fd = os.dup(self._root_fd)
        try:
            for name in dirs:
                try:
                    next_fd = os.open(name, _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(name, 0o755, dir_fd=fd)
                    except FileExistsError:
                        pass  # created concurrently; the O_NOFOLLOW open below re-checks it
                    next_fd = os.open(name, _DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            return fd
        except BaseException:
            os.close(fd)
            raise

    # ---------------------------------------------------------------- operations

    def read_text(self, path: str, max_bytes: int = MAX_READ_BYTES) -> str:
        parts = split_path(path)
        if not parts:
            raise WorkspaceError(f"{path}: is a directory")
        try:
            dir_fd = self._open_dir(parts[:-1], create=False)
            try:
                fd = os.open(parts[-1], _READ_FLAGS, dir_fd=dir_fd)
            finally:
                os.close(dir_fd)
            try:
                st = _require_regular(fd, path)
                if st.st_size > max_bytes:
                    raise WorkspaceError(f"{path}: file too large ({st.st_size} bytes, limit {max_bytes})")
                chunks: list[bytes] = []
                total = 0
                while total <= max_bytes:  # read at most max_bytes + 1, to detect growth
                    chunk = os.read(fd, max_bytes + 1 - total)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
            finally:
                os.close(fd)
        except OSError as exc:
            raise _translate(exc, path) from None
        raw = b"".join(chunks)
        if len(raw) > max_bytes:  # file grew after fstat
            raise WorkspaceError(f"{path}: file too large (limit {max_bytes} bytes)")
        return raw.decode("utf-8", errors="replace")

    def write_text(self, path: str, content: str, max_bytes: int | None = MAX_WRITE_BYTES) -> int:
        """Create or overwrite a file, creating parent directories. Returns bytes written."""
        if not isinstance(content, str):
            raise WorkspaceError("content must be a string")
        parts = split_path(path)
        if not parts:
            raise WorkspaceError(f"{path}: is a directory")
        try:
            data = content.encode("utf-8")
        except UnicodeEncodeError:
            raise WorkspaceError(f"{path}: content is not valid text") from None
        if max_bytes is not None and len(data) > max_bytes:
            raise WorkspaceError(f"{path}: content too large ({len(data)} bytes, limit {max_bytes})")
        try:
            dir_fd = self._open_dir(parts[:-1], create=True)
            try:
                fd = os.open(parts[-1], _WRITE_FLAGS, 0o644, dir_fd=dir_fd)
            finally:
                os.close(dir_fd)
            try:
                _require_regular(fd, path)  # check BEFORE truncating anything
                os.ftruncate(fd, 0)
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
            finally:
                os.close(fd)
        except OSError as exc:
            raise _translate(exc, path) from None
        return len(data)

    def populate(self, files: dict[str, str]) -> None:
        """Create the task's ``workspace_files``. Same path rules as the agent; no size cap."""
        for path, content in files.items():
            self.write_text(path, content, max_bytes=None)
