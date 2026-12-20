"""Several agents at once: real containers, real overlap, no cross-agent visibility."""

import json
import threading
import time

import pytest

from agentbox.config import Turn
from agentbox.model import ScriptedModel
from agentbox.policy import Decision, PlaceholderPolicy, PolicyDecision
from agentbox.runtime import AgentJob, AgentRuntime, RunStatus, run_agents_concurrently
from agentbox.trace import TraceRecorder


class AllowAll:
    def check(self, call):
        return PolicyDecision(Decision.ALLOWED, "test: allow all")


FIND_MARKERS = (
    "python3 -c \"import os\n"
    "hits=[]\n"
    "for root, dirs, files in os.walk('/'):\n"
    "    if root in ('/proc','/sys','/dev','/usr','/lib','/bin','/sbin','/etc'):\n"
    "        dirs[:] = []; continue\n"
    "    hits += [os.path.join(root, f) for f in files if f.startswith('agent-')]\n"
    "print(sorted(hits))\""
)


def make_job(tmp_path, i, policy):
    task = tmp_path / f"t{i}.json"
    task.write_text(json.dumps({
        "workspace_files": {f"agent-{i}.txt": f"secret of agent {i}"},
        "script": [
            {"tool_call": {"name": "shell", "args": {"command": "sleep 2"}}},
            {"tool_call": {"name": "shell", "args": {"command": FIND_MARKERS}}},
            {"tool_call": {"name": "read_file", "args": {"path": f"agent-{i}.txt"}}},
        ],
    }))
    return AgentJob(task, policy, tmp_path / f"t{i}.trace.json")


@pytest.mark.docker
def test_three_agents_overlap_and_stay_isolated(tmp_path):
    policy = tmp_path / "p.yaml"
    policy.write_text("tools: {}\n")
    jobs = [make_job(tmp_path, i, policy) for i in range(3)]

    start = time.monotonic()
    outcomes = run_agents_concurrently(jobs, policy_factory=lambda p: AllowAll())
    elapsed = time.monotonic() - start

    # Each agent sleeps 2 s; run one after another this takes > 6 s.
    assert elapsed < 5.5, f"agents did not overlap ({elapsed:.1f}s)"
    for i, outcome in enumerate(outcomes):
        assert outcome.status is RunStatus.COMPLETED
        trace = json.loads(jobs[i].out_path.read_text())
        results = [s for s in trace["steps"] if s["type"] == "tool_result"]
        assert results[0]["ok"], results[0]
        assert results[1]["result"].strip() == f"['/workspace/agent-{i}.txt']"  # sees only its own
        assert results[2]["result"] == f"secret of agent {i}"


def test_stop_event_stops_run():
    stop = threading.Event()
    stop.set()
    rec = TraceRecorder()
    model = ScriptedModel([Turn.model_validate({"text": "never"})])
    assert AgentRuntime(model, PlaceholderPolicy(), rec, stop_event=stop).run() is RunStatus.STOPPED
    assert all(s["type"] != "llm" for s in rec.steps)


def test_concurrent_runs_without_docker(tmp_path):
    policy = tmp_path / "p.yaml"
    policy.write_text("tools: {}\n")
    jobs = []
    for i in range(4):
        task = tmp_path / f"t{i}.json"
        task.write_text(json.dumps({"script": [{"text": f"agent {i}"}]}))
        jobs.append(AgentJob(task, policy, tmp_path / f"o{i}.json"))
    outcomes = run_agents_concurrently(jobs, use_sandbox=False)
    for i, o in enumerate(outcomes):
        assert o.status is RunStatus.COMPLETED
        assert json.loads(jobs[i].out_path.read_text())["steps"][0]["output"] == f"agent {i}"
