"""Shared trace validator: the required format plus the invariants that make a trace trustworthy."""

STATUSES = {"completed", "budget_exceeded", "stopped", "error"}
DECISIONS = {"allowed", "blocked", "needs_approval"}


def assert_valid_trace(trace):
    assert trace["status"] in STATUSES
    assert isinstance(trace.get("status_reason"), str) and trace["status_reason"]
    steps = trace["steps"]
    assert [s["step"] for s in steps] == list(range(1, len(steps) + 1)), "steps must be numbered 1..n"
    times = [s["time"] for s in steps]
    assert times == sorted(times), "step times must not go backwards"

    calls = {}
    for s in steps:
        t = s["type"]
        if t == "llm":
            assert isinstance(s["output"], str)
        elif t == "tool_call":
            assert isinstance(s["tool"], str) and isinstance(s["args"], dict)
            assert s["call_id"] not in calls, "call_id reused"
            calls[s["call_id"]] = {"call": s}
        elif t == "policy_decision":
            assert s["decision"] in DECISIONS and isinstance(s["reason"], str) and s["reason"]
            calls[s["call_id"]]["decision"] = s
        elif t == "approval":
            assert isinstance(s["approved"], bool)
            assert calls[s["call_id"]]["decision"]["decision"] == "needs_approval", "approval without needs_approval"
            calls[s["call_id"]]["approval"] = s
        elif t == "tool_result":
            assert isinstance(s["result"], str) and isinstance(s["ok"], bool) and isinstance(s["executed"], bool)
            calls[s["call_id"]]["result"] = s

    for cid, c in calls.items():
        call = c["call"]
        assert "decision" in c, f"call {cid} has no policy decision"
        for key in ("decision", "approval", "result"):
            if key in c:
                assert c[key]["call_id"] == cid and c[key]["turn"] == call["turn"]
                assert c[key]["step"] > call["step"]
        if "result" in c and c["result"]["executed"]:
            d = c["decision"]["decision"]
            approved = c.get("approval", {}).get("approved", False)
            assert d == "allowed" or (d == "needs_approval" and approved), f"call {cid} executed without permission"

    summary = trace["summary"]
    assert summary["tool_calls"] == len(calls)
    assert summary["allowed"] + summary["blocked"] + summary["needs_approval"] == len(
        [c for c in calls.values() if "decision" in c])
