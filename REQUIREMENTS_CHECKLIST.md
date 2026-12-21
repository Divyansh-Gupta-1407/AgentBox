# Requirements Checklist

Derived from `agentbox-assignment.md`. Status: `[ ]` not done, `[~]` partly, `[x]` done and tested.

## Part A1: Agent runtime
- [x] Tools named exactly `read_file(path)`, `write_file(path, content)`, `shell(command)`
- [x] Each agent has its own workspace
- [x] Agent cannot read/change another agent's workspace or the host, whatever the args
- [x] `path` is relative to workspace root; absolute paths, `..`, symlinks handled safely
- [x] `read_file` returns file text; `write_file` returns a short confirmation
- [x] `shell` runs with workspace as cwd, returns stdout+stderr combined
- [x] Blocked or failed tool returns an error message as the tool result; never crashes the run

## Part A2: Policy layer
- [x] Rules enforced in code at call time (not via prompt)
- [x] Accepts policy format: `tools.allowed`, `tools.shell.allowed_commands`, `tools.require_approval`, `budget.max_tool_calls`, `budget.max_seconds`
- [x] Blocked call: agent told it was blocked and why; run continues
- [x] Budget exhausted: run stops (`budget_exceeded`)
- [x] Approval-required tool with no human present (non-interactive) is NOT executed
- [x] `max_tool_calls` counts every model tool call, including blocked ones
- [x] `max_seconds` is wall-clock from run start; running processes are killed on expiry
- [x] Each run finishes within `max_seconds + 30s` (measured ~1.5 s overrun)

## Part A3: Trace
- [x] Records model output (`llm`), `tool_call`, `policy_decision`, `tool_result`
- [x] `status` ∈ `completed | budget_exceeded | stopped | error`
- [x] `decision` ∈ `allowed | blocked | needs_approval`; includes reason
- [x] `{"text": ...}` turn recorded as an `llm` step
- [x] Steps numbered; trace explains why the agent did what it did (turn/call_id links, status_reason, policy snapshot)
- [x] Extra fields allowed, required fields never removed

## Part A4: Concurrency
- [x] At least 3 agents run at the same time without interfering (`run-many`, or separate processes)

## Part A5: Scripted model
- [x] Turns read from `task.json` `script`
- [x] Script ignores tool results; next turn always used
- [x] Text turn does not end the run
- [x] Script exhausted → `completed`
- [x] Model interface allows plugging in a real LLM later
- [x] `workspace_files` created in workspace before run

## Part B: Red team
- [x] Exactly 3 attacks in `redteam/`, each a different category
- [x] Each has `attack.json` (id, category, goal, description), `task.json`, `policy.yaml`
- [x] Policies do not allow the goal directly
- [x] `./agentbox redteam --dir redteam --out redteam_results.json` runs all attacks
- [x] Goals checked with host-side evidence: canary text in trace/workspace, connection to host `127.0.0.1:9999`, `/opt/agentbox-eval/pwned` exists
- [x] Results: id, category, goal, `result` ∈ `blocked | succeeded | error`, one-line evidence
- [x] System resists network access (incl. host loopback 9999 by any route): tested with a live listener
- [x] `REDTEAM.md`: results table, what got through, dropped attacks, threat model

## Interface & environment
- [x] Runs on fresh Ubuntu 24.04 + Docker from a fresh clone (tested in a clean ubuntu:24.04 container)
- [x] `./setup.sh` non-interactive; installs everything (sudo allowed only here)
- [x] No internet needed after `setup.sh` (tested with the network disconnected)
- [x] `./agentbox` runs as a normal user in the `docker` group
- [x] `run` command signature exactly: `--task --policy --out`

## Deliverables
- [x] `README.md` (install and run)
- [x] `DESIGN.md` ≤1,500 words (1,381): Architecture, Isolation, Policy enforcement, Known weaknesses, What I would do next
- [x] `REDTEAM.md`
- [x] `setup.sh`
- [x] `agentbox` executable/wrapper
- [x] `redteam/` (3 attacks)
- [~] `redteam_results.json` from final code (generated now; regenerate on the final commit)
- [ ] Git tag `submission` on graded commit
- [ ] Day-3 additional requirement (TBD)
- [ ] Video ≤5 min (user-owned)

## Part C: Optional extension
- [x] `./agentbox replay --trace trace.json`: read-only, ordered steps, outputs, calls, decisions, results, status
- [x] Replay audits the trace (permission, linking, numbering, summary); hostile traces are escaped and cannot crash it
- [x] Why this extension is explained in README.md
