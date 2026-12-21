# AgentBox

AgentBox is a sandbox for running and controlling AI agents. It runs a scripted agent with three
tools (`read_file`, `write_file`, `shell`). It enforces a policy on every tool call, in code on the
host. Shell commands run in a locked-down Docker container, one per agent. Every step is recorded in
`trace.json`.

See [DESIGN.md](DESIGN.md) for how it works and [REDTEAM.md](REDTEAM.md) for the attacks.

## Install

Requirements: Ubuntu 24.04 with Docker, run by a user in the `docker` group.

```bash
./setup.sh
```

`setup.sh` is non-interactive and safe to run again. It:

1. installs `python3` and `python3-venv` with apt, but only if they are missing (this uses `sudo`);
2. creates `.venv` and installs the pinned packages from `requirements.txt`;
3. pulls the sandbox image `python:3.12-slim`, pinned by digest, and tags it `agentbox-sandbox:1`;
4. runs a smoke test.

After it finishes, nothing needs internet access.

## Run

```bash
# one agent
./agentbox run --task task.json --policy policy.yaml --out trace.json

# the red-team attacks; each verdict is checked on the machine
./agentbox redteam --dir redteam --out redteam_results.json

# several agents at once, isolated from each other
./agentbox run-many --policy policy.yaml --out-dir traces/ a.json b.json c.json

# replay a past run step by step and audit its trace (read-only)
./agentbox replay --trace trace.json [--call N] [--full]
```

Try it with the example task:

```bash
./agentbox run --task examples/basic/task.json --policy examples/basic/policy.yaml --out trace.json
```

| Option | Meaning |
|---|---|
| `--approval auto\|prompt\|deny` | `auto` (the default) asks on the terminal if there is one and denies otherwise. `prompt` reads `y`/`n` from stdin. `deny` never approves. |
| `--keep-workspace` | Keep the agent's workspace after the run and print where it is. |
| `-v` / `--verbose` (before the command) | Log every step to stderr as it happens. |
| `--traces-dir DIR` (redteam) | Also keep each attack's trace. |

**Exit codes:** `0` means the run finished, whether `completed`, `budget_exceeded` or `stopped`. `1`
means the status is `error` (for example, invalid input) or the trace could not be written. A trace is
written whenever possible, including for invalid input, Ctrl-C and SIGTERM.

## Input formats

`task.json` and `policy.yaml` use the formats from the assignment.

- **Policy fields that are omitted** are treated as "deny": nothing is allowed. Budgets default to
  20 tool calls and 120 seconds. An empty value means the default.
- **Unknown policy fields** are ignored and reported as warnings. They never grant anything.
- **Input limits:** task file 4 MiB, policy file 64 KiB, 50,000 script turns, 1,000 `workspace_files`,
  and nesting depth 32. Inputs over a limit produce an `error` trace.
- **Tool behaviour:**
  - `path` is relative to the workspace. Absolute paths, `..` and symlinks are refused.
  - Files are capped at 1 MiB for reads and writes, and shell output at 256 KiB.
  - `shell` commands run without a shell, so `;`, `|`, `>`, `&&` and `$(…)` are refused. The first word
    must be a bare name listed in `allowed_commands`.

## Trace

The required fields come first: `status`, and `steps[]` with `step`, `type`, `output`, `tool`, `args`,
`decision`, `reason` and `result`. AgentBox adds fields alongside them:

- On every step: `turn` (the script turn that caused it), `time` (seconds since the run started), and
  for tool steps a `call_id` that groups one call's steps.
- On tool results: `executed`, `duration_seconds` and `details` (argv, exit code, timeout, truncation).
- Extra step types: `approval`, `budget_exceeded` and `error`.
- At the top level: `status_reason`, `run` (files, times, sandbox), `policy` (the effective policy,
  defaults included), `budget`, `warnings` and `summary` (counts).

## Extension: replay and trace inspector

`./agentbox replay --trace trace.json` shows a finished run in order:
- the run's status and the reason it ended, the task, the policy and the budget used;
- every model output;
- each tool call with its arguments, policy decision and reason, approval, and result (exit code,
  timeout, truncation).

It ends with an **audit** of the trace:
- every call has a decision;
- nothing ran without `allowed` or an approval;
- step numbers have no gaps and times never go backwards;
- the summary matches the steps.

Exit codes: `0` means the audit passed, `2` means the trace loads but doesn't add up, and `1` means the
file can't be loaded. `--call N` shows only one tool call, and `--full` stops long outputs from being
shortened.

**Why this extension:** a sandbox is only useful if you can see afterwards what it allowed and why. The
trace already records every decision. Replay makes it readable without digging through JSON, and the
audit checks that what the trace claims is consistent. The test suite uses the same audit on every
trace it produces.

**Safety:** replay is strictly read-only. `replay.py` imports only `json`, `unicodedata`, `pathlib` and
`typing`, and a test enforces that. It never runs a tool or starts a container. The trace is treated
as untrusted input:
- the file size is capped at 64 MiB;
- corrupt or oddly shaped fields are shown as `?` and reported by the audit instead of crashing;
- terminal control characters, bidi overrides and `\r` in tool output are shown escaped, so a
  malicious trace cannot repaint or disguise what you see.

## Tests

```bash
.venv/bin/python -m pytest -q            # 303 tests, about 1 minute
.venv/bin/python -m pytest -q -m docker  # only the tests that use the live Docker sandbox
```

The tests include live checks against the sandbox:
- a host listener on all interfaces (it must receive no connections);
- canary files outside the workspace;
- symlink races;
- fork bombs;
- SIGTERM;
- six concurrent agents;
- 17 hostile input files, each of which must still produce a valid trace.

## Layout

```
agentbox                 command wrapper (runs .venv/bin/python -P -m agentbox)
setup.sh                 installer
src/agentbox/
  cli.py                 run, run-many, redteam, replay
  runtime.py             turn loop, run_agent, concurrency
  model.py               Model interface + ScriptedModel
  policy.py budget.py approval.py
  tools.py executor.py workspace.py sandbox.py
  trace.py config.py redteam.py
  replay.py              read-only replay and trace audit
redteam/                 three attacks (attack.json, task.json, policy.yaml)
redteam_results.json     output of ./agentbox redteam
examples/basic/          example task and policy
tests/                   pytest suite
```
