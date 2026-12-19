"""Phase 0 smoke test: every architecture module exists and imports cleanly."""

import importlib

import pytest

MODULES = [
    "cli", "config", "runtime", "model", "tools", "executor", "sandbox",
    "policy", "approval", "budget", "trace", "redteam", "replay",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(f"agentbox.{name}")


def test_dependencies_importable():
    for dep in ("typer", "yaml", "pydantic"):
        importlib.import_module(dep)
