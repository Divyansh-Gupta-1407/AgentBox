from agentbox.budget import Budget


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_tool_call_counting():
    b = Budget(2, 60, clock=Clock())
    assert b.count_tool_call() and b.count_tool_call()
    assert not b.count_tool_call()
    assert b.tool_calls == 3


def test_zero_tool_calls():
    assert not Budget(0, 60, clock=Clock()).count_tool_call()


def test_wall_clock():
    c = Clock()
    b = Budget(5, 10, clock=c)
    c.t += 4
    assert b.time_left() == 6 and not b.time_exceeded()
    c.t += 6
    assert b.time_exceeded() and b.time_left() == 0
    c.t += 100
    assert b.time_left() == 0


def test_started_at_counts_earlier_time():
    c = Clock()
    b = Budget(5, 10, clock=c, started_at=c.t - 3)
    assert b.elapsed() == 3


def test_summary():
    c = Clock()
    b = Budget(5, 10, clock=c)
    b.count_tool_call()
    c.t += 1.23456
    assert b.summary() == {"max_tool_calls": 5, "tool_calls": 1, "max_seconds": 10.0, "elapsed_seconds": 1.235}
