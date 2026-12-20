"""Hostile task/policy files must always yield a valid trace, never raise, and finish fast.

Each case here either crashed, hung or overran its budget before Phase 7.
"""

import json
import time

import pytest

from agentbox.runtime import AgentJob, run_agent
from trace_checks import assert_valid_trace

OK_POLICY = "tools:\n  allowed: [read_file, write_file]\nbudget:\n  max_seconds: 2\n"
BOMB = "tools: {}\nx:\n" + "\n".join(
    ["  a0: &a0 [x,x,x,x,x,x,x,x,x,x]"] + [f"  a{i}: &a{i} [" + ",".join([f"*a{i-1}"] * 10) + "]" for i in range(1, 9)]
) + "\n"

CASES = {
    "lone surrogate in text": ('{"script":[{"text":"\\ud800"}]}', OK_POLICY),
    "lone surrogate in path": ('{"script":[{"tool_call":{"name":"read_file","args":{"path":"\\udc80"}}}]}', OK_POLICY),
    "lone surrogate in file name": ('{"workspace_files":{"\\udc80":"x"}}', OK_POLICY),
    "deep args": ('{"script":[{"tool_call":{"name":"x","args":{"a":' + "[" * 5000 + "]" * 5000 + "}}}]}", OK_POLICY),
    "yaml bomb": ('{"script":[{"text":"hi"}]}', BOMB),
    "script is a string": ('{"script":"rm -rf /"}', OK_POLICY),
    "turn is a number": ('{"script":[1,2,3]}', OK_POLICY),
    "args is a list": ('{"script":[{"tool_call":{"name":"read_file","args":["x"]}}]}', OK_POLICY),
    "tool name is an object": ('{"script":[{"tool_call":{"name":{"a":1},"args":{}}}]}', OK_POLICY),
    "top level is a list": ("[]", OK_POLICY),
    "policy is a scalar": ('{"script":[]}', "42\n"),
    "policy budget is text": ('{"script":[]}', "budget: lots\n"),
    "policy python tag": ('{"script":[]}', "tools: !!python/object/apply:os.system [id]\n"),
    "NUL in path": ('{"script":[{"tool_call":{"name":"read_file","args":{"path":"a\\u0000b"}}}]}', OK_POLICY),
    "huge path": ('{"script":[{"tool_call":{"name":"read_file","args":{"path":"' + "a/" * 5000 + '"}}}]}', OK_POLICY),
    "workspace file is a dir path": ('{"workspace_files":{"a":"x","a/b":"y"}}', OK_POLICY),
    "binary garbage": ("\xff\xfe\x00garbage", OK_POLICY),
}


@pytest.mark.parametrize("name", list(CASES))
def test_hostile_input_handled(tmp_path, name):
    task, policy = CASES[name]
    (tmp_path / "task.json").write_text(task, encoding="utf-8", errors="surrogatepass")
    (tmp_path / "policy.yaml").write_text(policy)
    job = AgentJob(tmp_path / "task.json", tmp_path / "policy.yaml", tmp_path / "trace.json")
    start = time.monotonic()
    outcome = run_agent(job, use_sandbox=False)
    assert time.monotonic() - start < 5, "took too long"
    trace = json.loads(job.out_path.read_text())
    assert_valid_trace(trace)
    assert trace["status"] in {"completed", "error"}, trace["status_reason"]
    assert outcome.trace_written
