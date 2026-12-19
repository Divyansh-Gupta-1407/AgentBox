"""CLI: Typer entry point.

    agentbox run --task task.json --policy policy.yaml --out trace.json

``redteam`` (Phase 6) and ``replay`` (Phase 9) are added later.

Exit code: 0 when the run finished (completed, budget_exceeded or stopped),
1 when its status is ``error``. A trace file is written in every case where the
output path is writable, including invalid input.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

import typer

from agentbox.config import ConfigError, load_policy, load_task, unknown_policy_fields
from agentbox.model import ScriptedModel
from agentbox.policy import PlaceholderPolicy
from agentbox.runtime import AgentRuntime, RunStatus
from agentbox.trace import TraceRecorder

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    # Never dump local variables in tracebacks: they may hold file contents.
    pretty_exceptions_show_locals=False,
)


def _write_trace(recorder: TraceRecorder, out: Path) -> None:
    try:
        recorder.write(out)
    except OSError as exc:
        typer.echo(f"agentbox: cannot write trace to {out}: {exc}", err=True)
        raise typer.Exit(1)


@app.callback()
def main() -> None:
    """AgentBox: run scripted AI agents under policy control."""
    # The callback forces subcommand mode, so "agentbox run ..." works even
    # while "run" is the only command.
    logging.basicConfig(level=logging.WARNING, format="agentbox: %(levelname)s: %(message)s")


@app.command()
def run(
    task: Annotated[Path, typer.Option("--task", help="Path to task.json")],
    policy: Annotated[Path, typer.Option("--policy", help="Path to policy.yaml")],
    out: Annotated[Path, typer.Option("--out", help="Where to write trace.json")],
) -> None:
    """Run one agent on a task under a policy and write its trace."""
    recorder = TraceRecorder()

    try:
        task_cfg = load_task(task)
        policy_cfg = load_policy(policy)
    except ConfigError as exc:
        recorder.add("error", message=str(exc))
        recorder.status = RunStatus.ERROR.value
        _write_trace(recorder, out)
        typer.echo(f"agentbox: {exc}", err=True)
        raise typer.Exit(1)

    if unknown := unknown_policy_fields(policy_cfg):
        recorder.metadata["warnings"] = [f"unknown policy field ignored: {f}" for f in unknown]
        for warning in recorder.metadata["warnings"]:
            typer.echo(f"agentbox: warning: {warning}", err=True)

    runtime = AgentRuntime(
        model=ScriptedModel(task_cfg.script),
        policy=PlaceholderPolicy(),  # Phase 4 replaces this with the real engine.
        recorder=recorder,
    )
    status = runtime.run()
    _write_trace(recorder, out)

    typer.echo(f"status: {status.value}  steps: {len(recorder.steps)}  trace: {out}")
    if status is RunStatus.ERROR:
        raise typer.Exit(1)
