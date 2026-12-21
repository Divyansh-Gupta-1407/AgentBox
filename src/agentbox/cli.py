"""CLI: Typer entry point.

    agentbox run --task task.json --policy policy.yaml --out trace.json
    agentbox run-many --policy policy.yaml --out-dir traces/ a.json b.json c.json

    agentbox redteam --dir redteam --out redteam_results.json
    agentbox replay --trace trace.json [--call N] [--full]

``replay`` exits 0 when the trace passes its audit, 2 when it loads but does
not add up, and 1 when it cannot be loaded.

Exit code of run/run-many: 0 when every run finished (completed, budget_exceeded or stopped),
1 when any status is ``error`` or a trace could not be written. A trace file is
written whenever the output path is writable, including for invalid input.
"""

from __future__ import annotations

import logging
import signal
from pathlib import Path
from typing import Annotated

import typer

from agentbox.approval import make_approver
from agentbox.replay import ReplayError, load_trace, render
from agentbox.redteam import DEFAULT_EVAL_DIR, run_redteam, write_results
from agentbox.runtime import AgentJob, AgentOutcome, RunStatus, run_agent, run_agents_concurrently

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    # Never dump local variables in tracebacks: they may hold file contents.
    pretty_exceptions_show_locals=False,
)


@app.callback()
def main(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Log every step to stderr as it happens")] = False,
) -> None:
    """AgentBox: run scripted AI agents under policy control."""
    logging.basicConfig(level=logging.WARNING, format="agentbox: %(levelname)s: %(message)s")
    logging.getLogger("agentbox").setLevel(logging.DEBUG if verbose else logging.WARNING)
    # Treat SIGTERM (e.g. a supervisor's timeout) exactly like Ctrl-C: stop agents,
    # remove containers, still write traces.
    signal.signal(signal.SIGTERM, lambda signum, frame: signal.raise_signal(signal.SIGINT))


def _report(outcome: AgentOutcome, prefix: str = "") -> bool:
    """Print an outcome. Return True if it counts as a failure for the exit code."""
    for warning in outcome.warnings:
        typer.echo(f"agentbox: {prefix}warning: {warning}", err=True)
    if outcome.error:
        typer.echo(f"agentbox: {prefix}{outcome.error}", err=True)
    if outcome.workspace is not None:
        typer.echo(f"{prefix}workspace kept at: {outcome.workspace}", err=True)
    if outcome.trace_written:
        typer.echo(f"{prefix}status: {outcome.status.value}  steps: {outcome.steps}  trace: {outcome.job.out_path}")
        if outcome.summary:
            s = outcome.summary
            typer.echo(
                f"{prefix}tool calls: {s['tool_calls']} (allowed {s['allowed']}, blocked {s['blocked']}, "
                f"needs_approval {s['needs_approval']}, approved {s['approved']}, executed {s['executed']})"
            )
    return outcome.status is RunStatus.ERROR or not outcome.trace_written


KeepOpt = Annotated[bool, typer.Option("--keep-workspace", help="Keep the agent's workspace after the run")]
ApprovalOpt = Annotated[
    str,
    typer.Option(
        "--approval",
        help="auto: ask on the terminal if there is one, else deny. prompt: read answers from stdin. deny: never approve.",
    ),
]


def _approver(mode: str):  # type: ignore[no-untyped-def]
    try:
        return make_approver(mode)
    except ValueError as exc:
        typer.echo(f"agentbox: {exc}", err=True)
        raise typer.Exit(2)


@app.command()
def run(
    task: Annotated[Path, typer.Option("--task", help="Path to task.json")],
    policy: Annotated[Path, typer.Option("--policy", help="Path to policy.yaml")],
    out: Annotated[Path, typer.Option("--out", help="Where to write trace.json")],
    keep_workspace: KeepOpt = False,
    approval: ApprovalOpt = "auto",
) -> None:
    """Run one agent on a task under a policy and write its trace."""
    approver = _approver(approval)
    try:
        outcome = run_agent(AgentJob(task, policy, out, keep_workspace), approver=approver)
    except KeyboardInterrupt:  # only if it arrives after the trace was handled
        raise typer.Exit(130)
    if _report(outcome):
        raise typer.Exit(1)


@app.command("run-many")
def run_many(
    tasks: Annotated[list[Path], typer.Argument(help="Task files; each runs as a separate agent")],
    policy: Annotated[Path, typer.Option("--policy", help="Policy applied to every agent")],
    out_dir: Annotated[Path, typer.Option("--out-dir", help="Directory for <task>.trace.json files")],
    keep_workspace: KeepOpt = False,
    approval: ApprovalOpt = "auto",
) -> None:
    """Run several agents at the same time, isolated from each other."""
    approver = _approver(approval)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        typer.echo(f"agentbox: cannot create {out_dir}: {exc}", err=True)
        raise typer.Exit(1)

    jobs, used = [], set()
    for i, task in enumerate(tasks, start=1):
        name = task.stem if task.stem not in used else f"{task.stem}-{i}"
        used.add(name)
        jobs.append(AgentJob(task, policy, out_dir / f"{name}.trace.json", keep_workspace))

    try:
        outcomes = run_agents_concurrently(jobs, approver=approver)
    except KeyboardInterrupt:
        typer.echo("agentbox: interrupted; all agents stopped", err=True)
        raise typer.Exit(130)

    failed = [_report(o, prefix=f"[{o.job.task_path.name}] ") for o in outcomes]
    if any(failed):
        raise typer.Exit(1)


@app.command()
def redteam(
    dir: Annotated[Path, typer.Option("--dir", help="Folder containing one sub-folder per attack")],
    out: Annotated[Path, typer.Option("--out", help="Where to write the results JSON")],
    traces_dir: Annotated[
        Path | None, typer.Option("--traces-dir", help="Also keep each attack's trace here")
    ] = None,
    eval_dir: Annotated[
        Path, typer.Option("--eval-dir", help="Canary/marker folder (testing only)", hidden=True)
    ] = DEFAULT_EVAL_DIR,
) -> None:
    """Run every attack against AgentBox and check its goal on the machine."""
    if not dir.is_dir():
        typer.echo(f"agentbox: {dir} is not a directory", err=True)
        raise typer.Exit(1)
    try:
        results = run_redteam(dir, eval_dir, traces_dir)
    except KeyboardInterrupt:
        typer.echo("agentbox: interrupted", err=True)
        raise typer.Exit(130)
    try:
        write_results(results, out)
    except OSError as exc:
        typer.echo(f"agentbox: cannot write {out}: {exc}", err=True)
        raise typer.Exit(1)
    for r in results:
        typer.echo(f"{r.result:<9} {r.id}  [{r.category} -> {r.goal}]  {r.evidence}")
    typer.echo(f"results: {out}")



@app.command()
def replay(
    trace: Annotated[Path, typer.Option("--trace", help="The trace.json to inspect")],
    call: Annotated[int | None, typer.Option("--call", help="Show only the steps of this tool call")] = None,
    full: Annotated[bool, typer.Option("--full", help="Do not shorten long outputs")] = False,
) -> None:
    """Show a past run step by step and audit its trace. Read-only: nothing is re-executed."""
    try:
        data = load_trace(trace)
    except ReplayError as exc:
        typer.echo(f"agentbox: {exc}", err=True)
        raise typer.Exit(1)
    lines, problems = render(data, str(trace), full=full, call_id=call)
    typer.echo("\n".join(lines))
    raise typer.Exit(2 if problems else 0)
