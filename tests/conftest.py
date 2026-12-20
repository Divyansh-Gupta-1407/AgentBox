import pytest

from agentbox.sandbox import SandboxError, check_docker


def _docker_problem():
    try:
        check_docker()
    except SandboxError as exc:
        return str(exc)
    return None


_PROBLEM = _docker_problem()


def pytest_collection_modifyitems(config, items):
    if _PROBLEM is None:
        return
    skip = pytest.mark.skip(reason=f"Docker unavailable: {_PROBLEM}")
    for item in items:
        if "docker" in item.keywords:
            item.add_marker(skip)
