"""Replay and trace inspector (Part C extension).

``agentbox replay --trace trace.json`` shows a past run step by step: model
outputs, tool calls and arguments, policy decisions and reasons, approvals,
results and the final status. It also audits the trace against the rules a
trustworthy trace must follow (nothing executed without permission, every call
decided, summary consistent with the steps).

It is strictly read-only: it parses JSON and prints text. It never runs a tool,
starts a container or writes a file.

The trace is treated as untrusted input. It may be corrupt, hand-edited or
written by another system. So:

* the file size is capped, and parse failures become ``ReplayError``;
* missing or wrongly typed fields never crash rendering or auditing; they are
  shown as ``?`` and reported by the audit;
* every string is escaped before printing, so control characters (terminal
  escape sequences, bidi overrides, ``\\r``) in tool output cannot rewrite or
  disguise what the operator sees.
"""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Any

MAX_TRACE_BYTES = 64 * 1024 * 1024
DEFAULT_TEXT_LIMIT = 600

STATUSES = {"completed", "budget_exceeded", "stopped", "error"}
DECISIONS = {"allowed", "blocked", "needs_approval"}
SUMMARY_KEYS = ("llm_outputs", "tool_calls", "allowed", "blocked", "needs_approval", "approved", "executed",
                "failed_results")


def _str_in(value: Any, options: set[str] | dict[str, str]) -> bool:
    """Membership test that is safe for any JSON value (lists and dicts are unhashable)."""
    return isinstance(value, str) and value in options


def _pick(value: Any, table: dict[Any, str], default: str) -> str:
    """table[value] for a hashable scalar, else default."""
    return table.get(value, default) if isinstance(value, (str, bool)) else default


class ReplayError(Exception):
    """The trace file cannot be loaded."""


# --------------------------------------------------------------------------- loading


def load_trace(path: Path) -> dict[str, Any]:
    """Read and parse a trace file. Raises ReplayError with a one-line reason."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_TRACE_BYTES + 1)
    except OSError as exc:
        raise ReplayError(f"cannot read {path}: {exc.strerror or type(exc).__name__}") from None
    if len(data) > MAX_TRACE_BYTES:
        raise ReplayError(f"{path} is larger than {MAX_TRACE_BYTES // (1024 * 1024)} MiB")
    try:
        trace = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise ReplayError(f"{path} is not UTF-8 text") from None
    except json.JSONDecodeError as exc:
        raise ReplayError(f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno})") from None
    except RecursionError:
        raise ReplayError(f"{path} is nested too deeply") from None
    if not isinstance(trace, dict):
        raise ReplayError(f"{path} is not a trace: top level must be a JSON object")
    if not isinstance(trace.get("steps"), list):
        raise ReplayError(f"{path} is not a trace: it has no 'steps' list")
    return trace


# --------------------------------------------------------------------------- escaping


def safe(text: Any, limit: int | None = DEFAULT_TEXT_LIMIT, keep_newlines: bool = False) -> str:
    """Printable form of any value: control and format characters escaped, length bounded."""
    if not isinstance(text, str):
        try:
            text = json.dumps(text, ensure_ascii=False, sort_keys=False)
        except (TypeError, ValueError, RecursionError):
            text = "?"
    out = []
    for ch in text:
        if keep_newlines and ch == "\n":
            out.append(ch)
        elif ch == "\\":
            out.append("\\\\")
        elif unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            code = ord(ch)
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}")
        else:
            out.append(ch)
    s = "".join(out)
    if limit is not None and len(s) > limit:
        s = s[:limit] + f" … [{len(s) - limit} more characters; use --full]"
    return s


def _args(args: Any, limit: int | None) -> str:
    return safe(args, limit) if isinstance(args, dict) else f"? (args is {type(args).__name__})"


# --------------------------------------------------------------------------- audit


def audit(trace: Any) -> list[str]:
    """Return every rule the trace breaks; an empty list means it is consistent.

    Never raises, whatever the input.
    """
    problems: list[str] = []
    if not isinstance(trace, dict):
        return ["trace is not a JSON object"]
    if not _str_in(trace.get("status"), STATUSES):
        problems.append(f"status {safe(trace.get('status'), 60)} is not one of {sorted(STATUSES)}")
    if not isinstance(trace.get("status_reason"), str) or not trace.get("status_reason"):
        problems.append("status_reason is missing")
    steps = trace.get("steps")
    if not isinstance(steps, list):
        return problems + ["steps is not a list"]

    numbers = [s.get("step") if isinstance(s, dict) else None for s in steps]
    if numbers != list(range(1, len(steps) + 1)):
        problems.append("steps are not numbered 1..n without gaps (steps may be missing or reordered)")
    times = [s.get("time") for s in steps if isinstance(s, dict)]
    if all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in times):
        if times != sorted(times):
            problems.append("step times go backwards")
    else:
        problems.append("some steps have no numeric time")

    calls: dict[Any, dict[str, Any]] = {}
    seen_result_ids: set[Any] = set()
    for i, s in enumerate(steps, 1):
        where = f"step {i}"
        if not isinstance(s, dict):
            problems.append(f"{where} is not an object")
            continue
        t = s.get("type")
        cid = s.get("call_id")
        if t == "llm":
            if not isinstance(s.get("output"), str):
                problems.append(f"{where}: llm step without a text output")
        elif t == "tool_call":
            if not isinstance(s.get("tool"), str) or not isinstance(s.get("args"), dict):
                problems.append(f"{where}: tool_call needs a string tool and an object args")
            if cid is None or not isinstance(cid, int) or isinstance(cid, bool):
                problems.append(f"{where}: tool_call has no call_id")
            elif cid in calls:
                problems.append(f"{where}: call_id {cid} is used twice")
            else:
                calls[cid] = {"call": s}
        elif t in ("policy_decision", "approval", "tool_result"):
            c = calls.get(cid) if isinstance(cid, int) else None
            if c is None:
                problems.append(f"{where}: {t} does not belong to an earlier tool_call")
                continue
            key = {"policy_decision": "decision", "approval": "approval", "tool_result": "result"}[t]
            if key in c:
                problems.append(f"{where}: call {cid} has more than one {t}")
            c[key] = s
            if s.get("turn") != c["call"].get("turn"):
                problems.append(f"{where}: turn differs from its tool_call")
            if t == "policy_decision":
                if not _str_in(s.get("decision"), DECISIONS):
                    problems.append(f"{where}: decision {safe(s.get('decision'), 40)} is not valid")
                if not isinstance(s.get("reason"), str) or not s.get("reason"):
                    problems.append(f"{where}: decision has no reason")
            elif t == "approval":
                if not isinstance(s.get("approved"), bool):
                    problems.append(f"{where}: approval without a true/false answer")
                if c.get("decision", {}).get("decision") != "needs_approval":
                    problems.append(f"{where}: approval for call {cid}, which did not need approval")
            else:
                seen_result_ids.add(cid)
                if not isinstance(s.get("result"), str):
                    problems.append(f"{where}: tool_result has no text result")
                if not isinstance(s.get("executed"), bool) or not isinstance(s.get("ok"), bool):
                    problems.append(f"{where}: tool_result needs boolean ok and executed")
        elif t in ("budget_exceeded", "error"):
            pass
        else:
            problems.append(f"{where}: unknown step type {safe(t, 40)}")

    for cid, c in calls.items():
        if "decision" not in c:
            problems.append(f"call {cid} has no policy decision")
            continue
        decision = c["decision"].get("decision")
        approved = c.get("approval", {}).get("approved") is True
        result = c.get("result")
        if result is not None and result.get("executed") is True:
            if not (decision == "allowed" or (decision == "needs_approval" and approved)):
                problems.append(f"call {cid} was EXECUTED without permission (decision {safe(decision, 40)}, "
                                f"approved {approved})")

    summary = trace.get("summary")
    if isinstance(summary, dict):
        decided = [c["decision"].get("decision") for c in calls.values() if "decision" in c]
        expected = {
            "tool_calls": len(calls),
            "allowed": decided.count("allowed"),
            "blocked": decided.count("blocked"),
            "needs_approval": decided.count("needs_approval"),
            "executed": sum(1 for c in calls.values() if c.get("result", {}).get("executed") is True),
        }
        for k, v in expected.items():
            if k in summary and summary[k] != v:
                problems.append(f"summary says {k}={safe(summary[k], 20)} but the steps show {v}")
    return problems


# --------------------------------------------------------------------------- rendering


def _get(d: Any, *keys: str, default: Any = "?") -> Any:
    for k in keys:
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


def _num(x: Any, fmt: str = "{:.3f}") -> str:
    return fmt.format(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else "?"


def _list(x: Any) -> str:
    if isinstance(x, list):
        return "[" + ", ".join(safe(v, 80) for v in x) + "]" if x else "[] (none)"
    return "?"


def _header(trace: dict[str, Any], name: str) -> list[str]:
    run = trace.get("run") if isinstance(trace.get("run"), dict) else {}
    policy = trace.get("policy") if isinstance(trace.get("policy"), dict) else {}
    budget = trace.get("budget") if isinstance(trace.get("budget"), dict) else {}
    lines = [
        f"AgentBox replay of {safe(name, 200)}  (read-only: nothing is re-executed)",
        "",
        f"status    {safe(trace.get('status'), 40)} - {safe(trace.get('status_reason', '(no reason recorded)'), 300)}",
    ]
    if run:
        lines.append(f"task      {safe(run.get('task', '?'), 300)}")
        lines.append(f"files     task {safe(run.get('task_file', '?'), 200)}, policy {safe(run.get('policy_file', '?'), 200)}")
        lines.append(f"time      started {safe(run.get('started_at', '?'), 40)}, "
                     f"took {_num(run.get('duration_seconds'))} s")
        sb = run.get("sandbox")
        if isinstance(sb, dict):
            lines.append(f"sandbox   image {safe(sb.get('image', '?'), 80)}, network {safe(sb.get('network', '?'), 20)}, "
                         f"user {safe(sb.get('user', '?'), 20)}")
    if policy:
        lines.append(f"policy    tools {_list(_get(policy, 'tools', 'allowed'))}; "
                     f"commands {_list(_get(policy, 'tools', 'shell', 'allowed_commands'))}; "
                     f"needs approval {_list(_get(policy, 'tools', 'require_approval'))}")
    if budget:
        lines.append(f"budget    {_num(budget.get('tool_calls'), '{}')}/{_num(budget.get('max_tool_calls'), '{}')} tool calls, "
                     f"{_num(budget.get('elapsed_seconds'))}/{_num(budget.get('max_seconds'), '{:g}')} s")
    warnings = trace.get("warnings")
    if isinstance(warnings, list):
        for w in warnings:
            lines.append(f"warning   {safe(w, 300)}")
    return lines


def _block(text: str, indent: str) -> list[str]:
    return [indent + "| " + line for line in text.split("\n")]


def _step_lines(s: Any, limit: int | None) -> list[str]:
    if not isinstance(s, dict):
        return [f"  ?  malformed step: {safe(s, 200)}"]
    num = _num(s.get("step"), "{}")
    t = s.get("type")
    turn = s.get("turn")
    where = f"turn {turn}" if isinstance(turn, int) and not isinstance(turn, bool) else "      "
    cid = s.get("call_id")
    call = f"call {cid}" if isinstance(cid, int) and not isinstance(cid, bool) else ""
    prefix = f"[{num:>3}] {_num(s.get('time'), '{:7.3f}')}s  {where:<8} {call:<8} "
    pad = " " * (len(prefix) + 2)

    if t == "llm":
        return [prefix + "MODEL     " + safe(s.get("output"), limit)]
    if t == "tool_call":
        return [prefix + f"TOOL CALL {safe(s.get('tool'), 80)} {_args(s.get('args'), limit)}"]
    if t == "policy_decision":
        decision = safe(s.get("decision"), 40)
        mark = _pick(s.get("decision"), {"allowed": "allowed", "blocked": "BLOCKED", "needs_approval": "NEEDS APPROVAL"},
                     decision)
        extra = " (budget exceeded)" if s.get("budget_exceeded") is True else ""
        return [prefix + f"POLICY    {mark}{extra} - {safe(s.get('reason'), limit)}"]
    if t == "approval":
        answer = _pick(s.get("approved"), {True: "APPROVED", False: "DENIED"}, "?")
        by = safe(s.get("approver", s.get("by", "?")), 60)
        reason = s.get("reason")
        return [prefix + f"APPROVAL  {answer} by {by}" + (f" - {safe(reason, limit)}" if reason else "")]
    if t == "tool_result":
        executed = s.get("executed")
        state = ("executed" if executed is True else "NOT executed" if executed is False else "executed?")
        ok = _pick(s.get("ok"), {True: "ok", False: "FAILED"}, "?")
        details = s.get("details") if isinstance(s.get("details"), dict) else {}
        bits = [ok, state]
        if isinstance(s.get("duration_seconds"), (int, float)):
            bits.append(f"{s['duration_seconds']:.3f} s")
        if "exit_code" in details:
            bits.append(f"exit code {safe(details['exit_code'], 20)}")
        if details.get("timed_out") is True:
            bits.append("TIMED OUT")
        if details.get("truncated") is True:
            bits.append("output truncated")
        lines = [prefix + "RESULT    " + ", ".join(bits)]
        if "argv" in details:
            lines.append(pad + f"argv {safe(details['argv'], limit)}")
        return lines + _block(safe(s.get("result"), limit, keep_newlines=True), pad)
    if t == "budget_exceeded":
        return [prefix + "BUDGET    " + safe(s.get("reason", s.get("output", "budget exceeded")), limit)]
    if t == "error":
        return [prefix + "ERROR     " + safe(s.get("message", s.get("reason", "?")), limit)]
    return [prefix + f"{safe(t, 30).upper():<9} " + safe({k: v for k, v in s.items() if k not in ('step', 'time')}, limit)]


def render(trace: dict[str, Any], name: str, full: bool = False, call_id: int | None = None) -> tuple[list[str], list[str]]:
    """Return (lines to print, audit problems)."""
    limit = None if full else DEFAULT_TEXT_LIMIT
    lines = _header(trace, name)
    steps = trace.get("steps") if isinstance(trace.get("steps"), list) else []
    shown = steps
    if call_id is not None:
        shown = [s for s in steps if isinstance(s, dict) and s.get("call_id") == call_id]
    lines += ["", f"steps     {len(shown)} of {len(steps)}" + (f" (call {call_id} only)" if call_id is not None else "")]
    last_call = None
    for s in shown:
        cid = s.get("call_id") if isinstance(s, dict) else None
        if cid != last_call or cid is None:
            lines.append("")
        last_call = cid
        lines += _step_lines(s, limit)

    summary = trace.get("summary")
    lines.append("")
    if isinstance(summary, dict):
        lines.append("summary   " + ", ".join(f"{k} {safe(summary.get(k), 20)}" for k in SUMMARY_KEYS if k in summary))
    problems = audit(trace)
    if problems:
        lines.append(f"audit     FAILED: {len(problems)} problem(s); this trace does not add up")
        lines += [f"          - {p}" for p in problems]
    else:
        lines.append("audit     OK: every call has a decision, nothing ran without permission, "
                     "steps and summary are consistent")
    return lines, problems
