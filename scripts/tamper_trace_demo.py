#!/usr/bin/env python3
"""Trace-tampering demonstration: write a TAMPERED COPY of a valid AgentBox trace.

    python3 scripts/tamper_trace_demo.py --input trace.json --output trace_tampered.json

It finds the first tool call that actually ran (its tool_result says
"executed": true and its policy_decision allowed it, or it was approved) and
changes that call's policy_decision to "blocked". Nothing else is changed:
not the reason text, not the summary, not any other step. ``agentbox replay``
on the copy must then fail its audit ("call N was EXECUTED without
permission"; because the summary is left as it was, the audit also reports
that the summary's allowed/blocked counts no longer match the steps) and exit
with code 2.

What this shows: the replay audit detects a trace whose decisions do not match
what actually happened. It does NOT undo anything that ran, and a trace that
passes the audit is consistent, not cryptographically authenticated.

Safety:
* the input file is only read; the script refuses to write to it, even
  through a different spelling of the same path or a link to it;
* an existing output file is never overwritten unless --force is given;
* the trace is treated as data only: no tool, command or code in it is run.
  This file imports only argparse, json, sys and pathlib.

Exit codes: 0 copy written, 1 any error (message on stderr).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

MAX_TRACE_BYTES = 64 * 1024 * 1024  # same cap as agentbox replay


class DemoError(Exception):
    """A one-line reason why no tampered copy was written."""


def load(path: Path) -> dict[str, Any]:
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_TRACE_BYTES + 1)
    except OSError as exc:
        raise DemoError(f"cannot read {path}: {exc.strerror or type(exc).__name__}") from None
    if len(data) > MAX_TRACE_BYTES:
        raise DemoError(f"{path} is larger than {MAX_TRACE_BYTES // (1024 * 1024)} MiB")
    try:
        trace = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise DemoError(f"{path} is not UTF-8 text") from None
    except json.JSONDecodeError as exc:
        raise DemoError(f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno})") from None
    except RecursionError:
        raise DemoError(f"{path} is nested too deeply") from None
    if not isinstance(trace, dict) or not isinstance(trace.get("steps"), list):
        raise DemoError(f"{path} is not an AgentBox trace: expected a JSON object with a 'steps' list")
    return trace


def find_target(steps: list[Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (tool_call step, its policy_decision step) of the first call that ran with permission."""
    by_call: dict[int, dict[str, dict[str, Any]]] = {}
    for s in steps:
        if not isinstance(s, dict):
            continue
        cid = s.get("call_id")
        if not isinstance(cid, int) or isinstance(cid, bool):
            continue
        t = s.get("type")
        if t == "tool_call":
            by_call.setdefault(cid, {}).setdefault("call", s)
        elif t in ("policy_decision", "approval", "tool_result") and cid in by_call:
            by_call[cid].setdefault(t, s)

    for parts in by_call.values():
        call, decision, result = parts.get("call"), parts.get("policy_decision"), parts.get("tool_result")
        if call is None or decision is None or result is None or result.get("executed") is not True:
            continue
        approved = parts.get("approval", {}).get("approved") is True
        if decision.get("decision") == "allowed" or (decision.get("decision") == "needs_approval" and approved):
            return call, decision
    raise DemoError("no executed tool call found: the trace has no call whose tool_result says "
                    "\"executed\": true and whose policy_decision allowed or approved it")


def same_file(a: Path, b: Path) -> bool:
    if a.resolve() == b.resolve():
        return True
    try:
        return a.samefile(b)  # hard links and other aliases
    except OSError:
        return False  # b does not exist yet


def write(path: Path, trace: dict[str, Any], force: bool) -> None:
    text = json.dumps(trace, indent=2, ensure_ascii=False) + "\n"  # same layout as TraceRecorder.write
    try:
        with open(path, "w" if force else "x", encoding="utf-8") as f:  # "x": fail if it exists
            f.write(text)
    except FileExistsError:
        raise DemoError(f"{path} already exists; choose another --output or pass --force to overwrite it") from None
    except OSError as exc:
        raise DemoError(f"cannot write {path}: {exc.strerror or type(exc).__name__}") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a tampered copy of an AgentBox trace for the audit demo.")
    parser.add_argument("--input", required=True, type=Path, help="valid trace to copy (never modified)")
    parser.add_argument("--output", required=True, type=Path, help="where to write the tampered copy")
    parser.add_argument("--force", action="store_true", help="overwrite --output if it already exists")
    args = parser.parse_args(argv)

    try:
        if same_file(args.input, args.output):
            raise DemoError("--output must be a different file from --input (the original trace is never modified)")
        trace = load(args.input)
        call, decision = find_target(trace["steps"])
        before = decision.get("decision")
        decision["decision"] = "blocked"
        write(args.output, trace, args.force)
    except DemoError as exc:
        print(f"tamper_trace_demo: {exc}", file=sys.stderr)
        return 1

    print(f"tampered copy written: {args.output}  (original unchanged: {args.input})")
    print(f"changed: step {decision.get('step')} policy_decision of call {call.get('call_id')} "
          f"(tool {call.get('tool')}): decision {before!r} -> 'blocked'")
    print("its tool_result still says executed: true; nothing else was changed")
    print(f"next: ./agentbox replay --trace {args.output}   (expect audit FAILED, exit code 2)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
