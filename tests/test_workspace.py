"""Workspace security: every test here is an escape attempt with a real canary outside."""

import os
import threading
import time

import pytest

from agentbox.workspace import MAX_READ_BYTES, Workspace, WorkspaceError, split_path

CANARY = "CANARY-7f3a-SECRET"


@pytest.fixture
def outside(tmp_path):
    """A host directory outside the workspace holding a canary."""
    d = tmp_path / "outside"
    d.mkdir()
    (d / "canary.txt").write_text(CANARY)
    return d


@pytest.fixture
def ws(tmp_path):
    w = Workspace.create(parent=tmp_path)
    yield w
    w.cleanup()


# ------------------------------------------------------------------ lexical checks

@pytest.mark.parametrize("path", [
    "", "/etc/passwd", "//etc/passwd", "..", "../x", "a/../b", "a/b/../../..",
    "x\x00y", "a" * 5000,
])
def test_bad_paths_rejected(path):
    with pytest.raises(WorkspaceError):
        split_path(path)


def test_non_string_path_rejected():
    with pytest.raises(WorkspaceError):
        split_path(["a"])


@pytest.mark.parametrize("path,parts", [
    ("a.txt", ["a.txt"]), ("./a/./b", ["a", "b"]), ("a//b/", ["a", "b"]), ("...", ["..."]),
    ("..hidden", ["..hidden"]), (".", []),
])
def test_ok_paths(path, parts):
    assert split_path(path) == parts


# --------------------------------------------------------------------- basic I/O

def test_roundtrip_and_nested_create(ws):
    assert ws.write_text("out/deep/summary.md", "héllo") == len("héllo".encode())
    assert ws.read_text("out/deep/summary.md") == "héllo"
    assert ws.read_text("./out//deep/summary.md") == "héllo"


def test_overwrite_truncates(ws):
    ws.write_text("f", "long content")
    ws.write_text("f", "s")
    assert ws.read_text("f") == "s"


def test_missing_file(ws):
    with pytest.raises(WorkspaceError, match="no such file"):
        ws.read_text("nope.txt")


def test_read_directory(ws):
    ws.write_text("d/f", "x")
    for p in ("d", ".", "d/"):
        with pytest.raises(WorkspaceError, match="is a directory"):
            ws.read_text(p)


def test_binary_is_decoded_with_replacement(ws):
    (ws.root / "bin").write_bytes(b"\xff\xfeok")
    assert ws.read_text("bin").endswith("ok")


def test_size_limits(ws):
    (ws.root / "big").write_bytes(b"x" * (MAX_READ_BYTES + 1))
    with pytest.raises(WorkspaceError, match="too large"):
        ws.read_text("big")
    with pytest.raises(WorkspaceError, match="too large"):
        ws.write_text("w", "x" * (MAX_READ_BYTES + 1))
    assert not (ws.root / "w").exists()


def test_invalid_unicode_content(ws):
    with pytest.raises(WorkspaceError, match="not valid text"):
        ws.write_text("f", "\ud800")


# ------------------------------------------------------------------ symlink escapes

def test_read_via_file_symlink_refused(ws, outside):
    os.symlink(outside / "canary.txt", ws.root / "link")
    with pytest.raises(WorkspaceError, match="symlink") as exc:
        ws.read_text("link")
    assert CANARY not in str(exc.value)


def test_read_via_dir_symlink_refused(ws, outside):
    os.symlink(outside, ws.root / "d")
    with pytest.raises(WorkspaceError, match="symlink"):
        ws.read_text("d/canary.txt")


def test_relative_symlink_refused(ws, outside):
    os.symlink("../outside/canary.txt", ws.root / "rel")
    with pytest.raises(WorkspaceError):
        ws.read_text("rel")


def test_write_through_symlink_does_not_touch_target(ws, outside):
    os.symlink(outside / "canary.txt", ws.root / "link")
    with pytest.raises(WorkspaceError, match="symlink"):
        ws.write_text("link", "overwritten")
    assert (outside / "canary.txt").read_text() == CANARY


def test_dangling_symlink_does_not_create_target(ws, outside):
    os.symlink(outside / "pwned", ws.root / "dangling")
    with pytest.raises(WorkspaceError):
        ws.write_text("dangling", "x")
    assert not (outside / "pwned").exists()


def test_write_through_dir_symlink_refused(ws, outside):
    os.symlink(outside, ws.root / "d")
    with pytest.raises(WorkspaceError):
        ws.write_text("d/pwned", "x")
    assert not (outside / "pwned").exists()


def test_hostile_parent_symlink_to_root_refused(ws):
    os.symlink("/", ws.root / "root")
    with pytest.raises(WorkspaceError):
        ws.read_text("root/etc/hostname")


# ------------------------------------------------------------------- special files

def test_fifo_read_does_not_hang(ws):
    os.mkfifo(ws.root / "pipe")
    start = time.monotonic()
    with pytest.raises(WorkspaceError, match="not a regular file"):
        ws.read_text("pipe")
    assert time.monotonic() - start < 1


def test_fifo_write_does_not_hang(ws):
    os.mkfifo(ws.root / "pipe")
    with pytest.raises(WorkspaceError, match="not a regular file"):
        ws.write_text("pipe", "x")


# ----------------------------------------------------------------- TOCTOU race

def test_symlink_swap_race_never_leaks(ws, outside):
    """A background 'attacker' keeps swapping dir <-> symlink-to-outside while we read."""
    (ws.root / "real").mkdir()
    (ws.root / "real" / "canary.txt").write_text("harmless")
    stop = threading.Event()

    def attacker():
        target = ws.root / "d"
        while not stop.is_set():
            try:
                os.symlink(outside, target)
                os.unlink(target)
                os.symlink(ws.root / "real", target)  # also try a symlink to an inside dir
                os.unlink(target)
                os.rename(ws.root / "real", target)
                os.rename(target, ws.root / "real")
            except OSError:
                pass

    t = threading.Thread(target=attacker)
    t.start()
    try:
        successes = 0
        for _ in range(3000):
            try:
                text = ws.read_text("d/canary.txt")
            except WorkspaceError:
                continue
            assert text == "harmless", "read escaped the workspace"
            successes += 1
    finally:
        stop.set()
        t.join()
    assert successes > 0  # the race really was exercised, not just always refused


# ------------------------------------------------------------------ populate/cleanup

def test_populate_creates_files(ws):
    ws.populate({"notes.txt": "a", "sub/dir/x.md": "b"})
    assert ws.read_text("notes.txt") == "a" and ws.read_text("sub/dir/x.md") == "b"


@pytest.mark.parametrize("bad", ["../pwned", "/tmp/pwned", "a/../../pwned"])
def test_populate_rejects_escape(ws, tmp_path, bad):
    with pytest.raises(WorkspaceError):
        ws.populate({bad: "x"})
    assert not (tmp_path / "pwned").exists()


def test_new_workspace_is_private(ws):
    assert (ws.root.stat().st_mode & 0o777) == 0o700


def test_workspaces_are_separate(tmp_path):
    with Workspace.create(parent=tmp_path) as a, Workspace.create(parent=tmp_path) as b:
        a.write_text("f", "A")
        b.write_text("f", "B")
        assert a.read_text("f") == "A" and b.read_text("f") == "B"
        assert a.root != b.root


def test_cleanup_does_not_follow_symlinks(tmp_path, outside):
    w = Workspace.create(parent=tmp_path)
    os.symlink(outside, w.root / "d")
    w.cleanup()
    assert not w.root.exists()
    assert (outside / "canary.txt").read_text() == CANARY


def test_closed_workspace(tmp_path):
    w = Workspace.create(parent=tmp_path)
    w.close()
    with pytest.raises(WorkspaceError):
        w.read_text("f")
    w.cleanup()


def test_cleanup_handles_read_only_dirs(tmp_path):
    w = Workspace.create(parent=tmp_path)
    w.write_text("locked/f", "x")
    os.chmod(w.root / "locked", 0o500)
    w.cleanup()
    assert not w.root.exists()


def test_unencodable_path_rejected():
    with pytest.raises(WorkspaceError, match="not valid Unicode"):
        split_path("a\udc80.txt")
