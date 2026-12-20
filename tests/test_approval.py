import io
import os
import sys
import threading
import time

import pytest

from agentbox.approval import NoApprover, TerminalApprover, make_approver
from agentbox.model import ToolCallRequest

CALL = ToolCallRequest("shell", {"command": "ls"})


@pytest.fixture
def pipe():
    r, w = os.pipe()
    rf, wf = os.fdopen(r, "r"), os.fdopen(w, "w")
    yield rf, wf
    rf.close()
    if not wf.closed:
        wf.close()


def approver(rf):
    out = io.StringIO()
    return TerminalApprover(rf, out), out


@pytest.mark.parametrize("answer,approved", [("y\n", True), ("YES\n", True), ("n\n", False), ("\n", False), ("sure\n", False)])
def test_answers(pipe, answer, approved):
    rf, wf = pipe
    ap, out = approver(rf)
    wf.write(answer)
    wf.flush()
    res = ap.request(CALL, "needs approval", timeout=5)
    assert res.approved is approved and res.approver == "terminal"
    assert "Approve? [y/N]" in out.getvalue()


def test_eof_denies(pipe):
    rf, wf = pipe
    wf.close()
    ap, _ = approver(rf)
    assert not ap.request(CALL, "r", timeout=5).approved


def test_timeout_denies(pipe):
    rf, _ = pipe
    ap, _ = approver(rf)
    start = time.monotonic()
    res = ap.request(CALL, "r", timeout=0.5)
    assert not res.approved and "timeout" in res.reason
    assert time.monotonic() - start < 2


def test_zero_timeout_denies_without_prompt(pipe):
    rf, _ = pipe
    ap, out = approver(rf)
    assert not ap.request(CALL, "r", timeout=0).approved


def test_control_characters_are_escaped(pipe):
    rf, wf = pipe
    ap, out = approver(rf)
    wf.write("n\n")
    wf.flush()
    evil = ToolCallRequest("shell", {"command": "rm -rf / \x1b[2K\rls\x07"})
    ap.request(evil, "r", timeout=5)
    shown = out.getvalue()
    assert "\x1b" not in shown and "\x07" not in shown and "\r" not in shown
    assert "\\u001b" in shown


def test_prompts_are_serialised(pipe):
    rf, wf = pipe
    ap, out = approver(rf)
    results = []
    threads = [threading.Thread(target=lambda: results.append(ap.request(CALL, "r", timeout=5)))
               for _ in range(2)]
    for t in threads:
        t.start()
    for _ in range(2):
        time.sleep(0.2)
        wf.write("y\n")
        wf.flush()
    for t in threads:
        t.join()
    assert [r.approved for r in results] == [True, True]
    assert out.getvalue().count("Approve?") == 2


def test_no_approver():
    res = NoApprover().request(CALL, "r", timeout=5)
    assert not res.approved and "non-interactive" in res.reason


def test_make_approver(monkeypatch):
    assert isinstance(make_approver("deny"), NoApprover)
    assert isinstance(make_approver("prompt"), TerminalApprover)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))  # not a TTY
    assert isinstance(make_approver("auto"), NoApprover)
    with pytest.raises(ValueError):
        make_approver("yolo")
