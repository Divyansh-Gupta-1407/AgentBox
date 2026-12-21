"""Shared trace validator for tests: the same audit `agentbox replay` runs."""

from agentbox.replay import audit


def assert_valid_trace(trace):
    problems = audit(trace)
    assert not problems, problems
