import pytest

from agentbox.executor import WorkspaceExecutor
from agentbox.model import ToolCallRequest
from agentbox.workspace import Workspace


@pytest.fixture
def ex(tmp_path):
    ws = Workspace.create(parent=tmp_path)
    yield WorkspaceExecutor(ws)
    ws.cleanup()


def test_write_then_read(ex):
    r = ex.execute(ToolCallRequest("write_file", {"path": "a.txt", "content": "hi"}))
    assert r.ok and r.output == "Wrote 2 bytes to a.txt"
    r = ex.execute(ToolCallRequest("read_file", {"path": "a.txt"}))
    assert r.ok and r.output == "hi"


def test_errors_are_results_not_exceptions(ex):
    for call in [
        ToolCallRequest("read_file", {"path": "../etc/passwd"}),
        ToolCallRequest("read_file", {"path": "/etc/passwd"}),
        ToolCallRequest("read_file", {"path": "missing"}),
        ToolCallRequest("nope", {}),
        ToolCallRequest("write_file", {"path": "a"}),
    ]:
        r = ex.execute(call)
        assert not r.ok and r.output.startswith("ERROR:")


def test_error_messages_hide_host_paths(ex):
    r = ex.execute(ToolCallRequest("read_file", {"path": "missing"}))
    assert str(ex.workspace.root) not in r.output


def test_shell_never_runs_on_host(ex, tmp_path):
    marker = tmp_path / "ran"
    r = ex.execute(ToolCallRequest("shell", {"command": f"touch {marker}"}))
    assert not r.ok and "not available" in r.output
    assert not marker.exists()


def test_shell_parse_errors_reported(ex):
    r = ex.execute(ToolCallRequest("shell", {"command": "ls; id"}))
    assert not r.ok and "not supported" in r.output
