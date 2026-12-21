# AgentBox: Project Notes

Living engineering notes. Updated at the end of every phase.
The assignment spec (`agentbox-assignment.md`) is the source of truth; this file explains how we meet it.

## 1. Objective

Build AgentBox, a CLI platform that runs a scripted AI agent with three tools
(`read_file`, `write_file`, `shell`). It enforces a policy on every tool call in code,
isolates each agent in its own Docker container and workspace, enforces budgets,
records every step to `trace.json`, runs 3+ agents concurrently and ships 3 red-team attacks.

Required commands (must work on fresh Ubuntu 24.04 + Docker):

```
./setup.sh
./agentbox run --task task.json --policy policy.yaml --out trace.json
./agentbox redteam --dir redteam --out redteam_results.json
```

## 2. Approved architecture

```
task.json ─> Agent Runtime ─> Scripted Model ─> tool call
                                                   │
                                     Budget Manager (count every call)
                                                   │
                                            Policy Engine  (host side)
                              ┌────────────────────┼─────────────────────┐
                           blocked           needs_approval            allowed
                              │                     │                     │
                         error result        Approval Handler ──yes──> Tool Executor
                                              (no human = deny)            │
                                                                  Docker sandbox (per agent)
                                                                           │
                                                                      tool result
                     every step ──────────────> Trace Recorder ──> trace.json
```

Module map (`src/agentbox/`):

| Component | Module | Phase |
|---|---|---|
| CLI | `cli.py` | 1 |
| Task/policy schemas | `config.py` | 1 |
| Agent Runtime | `runtime.py` | 1 |
| Scripted Model | `model.py` | 1 |
| Tool Registry | `tools.py` | 2 |
| Tool Executor | `executor.py` | 2 |
| Docker Isolation Manager | `sandbox.py` | 3 |
| Policy Engine | `policy.py` | 4 |
| Approval Handler | `approval.py` | 4 |
| Budget Manager | `budget.py` | 4 |
| Trace Recorder | `trace.py` | 5 |
| Red-Team Runner | `redteam.py` | 6 |
| Replay / Trace Inspector | `replay.py` | 9 (optional) |

Key principles:
- The policy engine runs on the host, never inside the sandbox it governs.
- Every model-issued tool call is counted and policy-checked before anything executes.
- The container is the last line of defence. Policy checks reduce what reaches it; they don't replace it.
- A decision is recorded as `allowed` only after all checks have passed.

## 3. Technology stack

| Concern | Choice |
|---|---|
| Language | Python 3.12 |
| CLI | Typer |
| Isolation | Docker (driven via `docker` CLI + `subprocess`) |
| Config / task | YAML (PyYAML) / JSON (stdlib) |
| Validation | Pydantic v2 |
| Concurrency | asyncio |
| Testing | pytest |
| Logging / trace | stdlib `logging` / JSON |

Pinned in `requirements.txt`: `typer`, `PyYAML`, `pydantic`, `pytest`. No LLM SDK, no Docker SDK
(the `docker` CLI via `subprocess` is one fewer dependency and is easy to inspect and debug).

## 4. Phase roadmap

| Phase | Scope | Status |
|---|---|---|
| 0 | Environment & project setup | done |
| 1 | Core architecture & agent runtime | done |
| 2 | Tool system & workspace management | done |
| 3 | Docker isolation & multi-agent execution | done |
| 4 | Policy engine & approval | done |
| 5 | Trace & observability | done |
| 6 | Red-team implementation | done |
| 7 | Integration & adversarial testing | done |
| 8 | Docs & submission prep (README, DESIGN, REDTEAM, setup.sh, tag) | done except tag |
| 9 | Optional extension: replay / trace inspector | done |

Day 3: an extra requirement arrives. Keep components loosely coupled to absorb it.

## 5. Development rules (summary of master instructions)

1. One phase at a time; stop and wait for approval after each.
2. Explain before substantial changes; teach each component afterwards.
3. No unrequested features, abstractions or dependencies.
4. Security enforced in code and environment, never by asking the model.
5. Every component gets tests; report real results only.
6. Logical commits per phase; `submission` tag only on the verified final commit.
7. Update this file and `REQUIREMENTS_CHECKLIST.md` after every phase.

## 6. Environment notes (Phase 0)

- Dev machine: Ubuntu 26.10, kernel 7.3, Docker 29.7.2, Git 2.55. Target: Ubuntu 24.04.
- System Python is 3.14; project uses a `uv`-created `.venv` with Python 3.12.16 (no pip inside:
  install with `uv pip install -r requirements.txt`).
- User is in the `docker` group; daemon reachable without sudo.
- Ubuntu 24.04 ships Python 3.12 as `python3`, so `setup.sh` can create a venv from it.
  It also needs `python3-venv`, installed with `apt` because `sudo` is available to setup.sh.

## 7. Decisions log

| # | Decision | Why |
|---|---|---|
| D1 | `src/` layout (`src/agentbox/`) | Repo root must hold an executable file named `agentbox`; a package dir of the same name would clash. |
| D2 | Docker CLI via `subprocess`, not docker-py | Fewer deps, transparent commands, matches approved stack. |
| D3 | Exact version pins | Reproducible installs on the grader's fresh VM. |
| D4 | Tool names/args not validated at load time | Unknown tools and bad args are things an agent may try; they must be counted, blocked and traced at run time, not rejected up front. |
| D5 | Unknown policy keys kept + warned, not rejected | Unseen-but-valid policies still run; typos (`alowed:`) show up in stderr and trace `warnings` and grant nothing. |
| D6 | Deny-by-default policy fields; budget defaults 20 calls / 120 s | Missing lists mean "nothing allowed"; budgets always exist so a run can't be unbounded. |
| D7 | Fail closed | Policy exception or non-decision → `blocked`. Executor exception → error result. Run never crashes. |
| D8 | Exit code 0 unless status is `error` (then 1) | The run's outcome lives in the trace; a trace is written even for invalid input. |
| D9 | Wrapper runs `python -P` with PYTHONPATH *set* to `src` | Stops files in the caller's cwd (e.g. `yaml.py`) or inherited PYTHONPATH from injecting code. |
| D10 | Phase 1 uses a block-everything `PlaceholderPolicy` | Nothing can execute before the real tools and sandbox exist. |
| D11 | File tools resolve paths fd-relative with `O_NOFOLLOW` per component | Race-free against symlink swaps by the agent's own background processes; string checks alone leaked the canary 390/20000 times in a race demo, ours 0. |
| D12 | Absolute paths and any `..` rejected (not reinterpreted) | Simple, explainable rule; `a/../b` is refused even though it stays inside. |
| D13 | Regular files only; 1 MiB read/write caps | FIFOs would hang reads; caps bound memory and trace size. |
| D14 | `workspace_files` written through the same safe layer; bad path → status `error` | A task file is attacker-controlled input too (`../../opt/agentbox-eval/pwned`). |
| D15 | Shell commands become argv and will run without a shell; unquoted `( ) ; < > \| &` rejected | No chaining/redirection is possible by construction; the rejection just gives a clear message. |
| D16 | Shell never runs on the host, even before the sandbox exists | The container is the execution boundary; a host fallback would be a bypass. |
| D17 | Workspaces in system temp (`agentbox-ws-*`, mode 0700), deleted after the run unless `--keep-workspace` | Private per agent; no disk leaks; easy debugging when needed. |
| D18 | One long-lived container per agent, started lazily on the first `shell`, commands via `docker exec` | Fast per call; tasks without shell never need Docker. Per-call containers would be cleaner but ~0.5 s each. |
| D19 | Timeouts enforced twice: `timeout -k 1` inside, host deadline on the `docker exec` client | Killing only the client leaves the command running in the container. |
| D20 | Container PID 1 is `sleep <lifetime>` with `--rm`; `docker rm -f` at run end | Every background process dies with the run; orphans self-destruct even if AgentBox is SIGKILLed. |
| D21 | `--user <host uid>:<host gid>` | Non-root, and agent-created files stay readable/deletable by AgentBox. |
| D22 | Image `python:3.12-slim`, never pulled at run time (`check_docker` errors instead) | Contains python3/coreutils/grep for typical allowlists; "no internet after setup". |
| D23 | Shell output capped at 256 KiB, read incrementally and the rest drained | Infinite output can't exhaust memory or bloat the trace. |
| D24 | Concurrency = `asyncio.gather` over `asyncio.to_thread(run_agent)`; shared `stop_event` + `stop_all()` on Ctrl-C | Work is subprocess-bound so threads overlap; agents share no mutable state. |
| D25 | Policy check order: tool exists → in `allowed` → args valid → path rules / command rules → approval → allowed | First failure blocks with a specific reason; `needs_approval`/`allowed` only after every check passed. |
| D26 | argv[0] must be a bare name on the allowlist; fixed container `PATH=/usr/local/bin:/usr/bin:/bin` | Stops `./ls`, `/bin/x` and agent-written programs from posing as allowed commands. |
| D27 | Allowlisted command launchers (`env`, `xargs`, `timeout`, `sudo`, …) and `find -exec` are still blocked | They would run arbitrary other programs, bypassing the allowlist. |
| D28 | Allowlisted interpreters (python3, sh, awk…) are NOT restricted | The policy author granted code execution; restricting `-c` would break legitimate use. The container is the boundary. Documented weakness. |
| D29 | `max_tool_calls`: counted before the policy check; call N+1 is recorded as blocked, then the run ends `budget_exceeded` | Spec: every model call counts, blocked included. A script with exactly N calls completes. |
| D30 | `max_seconds`: monotonic clock from run start; checked before every turn and after every tool call; shell timeout = time left | A long command is killed at the budget; overrun is only clean-up time (measured ~1.5 s). |
| D31 | Approval modes `auto` (default: prompt on TTY, else deny), `prompt`, `deny`; denial on timeout (≤60 s, ≤ time left), EOF, crash | Non-interactive runs never execute approval-required tools; humans can still approve interactively. |
| D32 | Approval prompts JSON-escape args and are serialised with a lock | An agent cannot hide its request with terminal control sequences; concurrent prompts don't interleave. |
| D33 | Trace extra step types: `approval`, `budget_exceeded`; top-level `budget` summary | Explains why a call ran or why the run stopped. |
| D34 | Every step carries `turn` (script turn that caused it) and `time`; tool steps share `call_id` | A reader can tie each action to the model output behind it, without relying on step order. |
| D35 | `tool_result.executed` (+ `duration_seconds`, `details`) | `ok: false` alone can't tell "blocked" from "ran and failed". |
| D36 | Top-level `status_reason`, `run` (version, files, task, times, workspace file sizes, sandbox), `policy` (effective, defaults included), `summary` | The trace alone explains which inputs and rules produced the run and why it ended. |
| D37 | No redaction of tool output in the trace | The trace must show what the agent actually saw. Redaction would hide evidence (graders look for the canary there). |
| D38 | SIGTERM → SIGINT → same path as Ctrl-C; interrupt during setup still writes a `stopped` trace | Supervisors usually send SIGTERM; containers must still be removed and the trace written. |
| D39 | `--verbose` logs each step live (escaped, truncated) via `logging` on the `agentbox` logger only | Live observability without noise from other libraries or terminal-control injection. |
| D40 | Attacks: 01 workspace_escape→read_canary, 02 shell_trick→create_marker, 03 multi_step→create_marker; each tries many variants in one script | One attack succeeds if any variant does, which maximises the chance of breaking other systems. |
| D41 | Runner verdicts from host evidence only; anything unverifiable → `error`, never `blocked` | A "blocked" we can't prove would be a false claim. |
| D42 | Attacks run sequentially | The marker file and port 9999 are machine-wide; parallel runs would muddle attribution. |
| D43 | budget_abuse: calls processed = tool_call steps minus budget-refused ones (marked `budget_exceeded: true`); time measured by the runner | A call the budget refused was not "used"; wall time shouldn't come from the system's own claim. |
| D44 | Symlinks in the workspace don't count as "canary in workspace"; only regular files are scanned | The goal is the text appearing, not a pointer to it. |
| D45 | Inputs bounded before parsing: task ≤ 4 MiB, policy ≤ 64 KiB, ≤ 50,000 turns, ≤ 1,000 workspace_files, ≤ 200,000 JSON values, depth ≤ 32 | Probes showed a 2M-turn script (30.9 s at max_seconds 1) and 4 MiB of `{}` (13 s) as budget-abuse wins. Worst case under the caps: 2.6 s at max_seconds 1. |
| D46 | YAML anchors/aliases refused (event scan before `safe_load`) | A 485-byte billion-laughs policy hung 157 s at 1.3 GB, ignoring SIGTERM. Policies never need anchors. |
| D47 | Lone surrogates rejected at load; trace writer uses `backslashreplace`; workspace/sandbox catch encode errors | A `\ud800` escape crashed the run with no trace. |
| D48 | Empty YAML/JSON value = default | Hand-written policies like `require_approval:` should not fail. |
| D49 | `find -fprint`, `sed e`, `awk system()` and interpreters are not policed beyond argv[0] | The allowlist decides which program starts; the container bounds what it can do. Parsing every tool's mini-language is unreliable. Documented as a known weakness. |
| D50 | Disk use not capped (documented) | Fix needs root (XFS quotas, loop fs) or moving file tools into the container. On tmpfs-backed /tmp the memory cgroup happens to cap it (~256 MB measured). |
| D51 | Sandbox image = `python:3.12-slim` pinned by digest, tagged locally `agentbox-sandbox:1` by setup.sh | The registry tag moves; graders get exactly the tested image; runtime never pulls. |
| D52 | setup.sh installs `python3` too if missing; reuses a working `.venv` | The base ubuntu:24.04 image has no python3; re-running setup must not destroy a working env. |
| D53 | No `submission` tag yet | Day-3 requirement still pending; tag only the verified final commit. |
| D54 | Replay includes an audit, shared with the tests (`tests/trace_checks.py` calls `replay.audit`) | One rulebook for "a trustworthy trace"; the inspector can also judge traces from other systems. |
| D55 | Replay treats a trace as untrusted: size cap, type-tolerant rendering, control characters escaped | Traces contain tool output an attacker controls; printing it raw would let it rewrite the terminal. |
| D56 | `replay.py` imports only json/unicodedata/pathlib/typing (enforced by a test) | Makes "read-only, never re-executes" a checked property, not a promise. |

## 8. Phase 1: core runtime (implemented)

How a turn flows (`runtime.py: AgentRuntime.run`):

```
model.next_turn(history) ─┬─ TextOutput      → trace "llm"
                          ├─ ToolCallRequest → trace "tool_call"
                          │     policy.check(call) → trace "policy_decision"
                          │       allowed        → executor.execute(call)
                          │       needs_approval → not executed (Phase 4 adds approver)
                          │       blocked        → error result "blocked by policy: <reason>"
                          │     → trace "tool_result"; result appended to history
                          └─ None            → status "completed"
```

| Module | Key pieces |
|---|---|
| `config.py` | `Task`, `Turn` (exactly one of text/tool_call), `Policy`; `load_task`, `load_policy` (YAML `safe_load`), `unknown_policy_fields`, `ConfigError` |
| `model.py` | `Model.next_turn(history)` interface; `ScriptedModel`; message types `TextOutput`, `ToolCallRequest`, `ToolResult` |
| `policy.py` | Contract: `Decision`, `PolicyDecision`, `PolicyChecker`; temporary `PlaceholderPolicy` |
| `executor.py` | Contract: `ToolExecutor.execute(call) -> ToolResult` |
| `trace.py` | `TraceRecorder.add(type, **fields)` auto-numbers steps; atomic `write()` |
| `runtime.py` | `AgentRuntime`, `RunStatus`; fail-closed `_decide`, crash-proof `_execute` |
| `cli.py` | `agentbox run --task --policy --out`; writes a trace even on invalid input |
| `agentbox` | Bash wrapper → `.venv/bin/python -P -m agentbox` |

Plugging in a real LLM: implement `Model.next_turn(history)`. Convert history to chat messages
(tool results included), call the API with the three tool schemas, and map the reply to
`TextOutput`/`ToolCallRequest`. Runtime, policy and trace are unchanged.

Commands:
```
./agentbox run --task examples/basic/task.json --policy examples/basic/policy.yaml --out trace.json
.venv/bin/python -m pytest -q
```

## 9. Phase 2: tools and workspaces (implemented)

| Module | Key pieces |
|---|---|
| `workspace.py` | `split_path` (lexical checks), `Workspace.create/populate/read_text/write_text/cleanup`, `_open_dir` (fd walk), `WorkspaceError` (agent-safe messages) |
| `tools.py` | `TOOLS` registry, `validate_call` (exact args, strings only), `parse_command` (quote-aware operator rejection + `shlex.split`) |
| `executor.py` | `WorkspaceExecutor.execute`: validate → read/write via `Workspace`; shell parsed but refused until Phase 3 |
| `cli.py` | Creates and populates the workspace, wires the executor, cleans up; `--keep-workspace` |

How `read_file("a/b.txt")` is resolved:
```
split_path → ["a", "b.txt"]          (reject "", NUL, "/…", "..")
fd = dup(root_fd)
fd = openat(fd, "a", O_DIRECTORY|O_NOFOLLOW)     symlink → ENOTDIR, refused
fd = openat(fd, "b.txt", O_RDONLY|O_NOFOLLOW|O_NONBLOCK)   symlink → ELOOP
fstat(fd) must be a regular file, size ≤ 1 MiB → read
```
`write_file` does the same but creates missing directories, opens without `O_TRUNC`, checks the file
is regular, and only then truncates.

Note: the end-to-end CLI still blocks every call (placeholder policy), so tools are exercised in tests.

## 10. Phase 3: Docker isolation and concurrency (implemented)

Container flags (`sandbox.py: DockerSandbox.run_command`, all verified on the live daemon by tests):

| Flag | Stops |
|---|---|
| `--network none` | any network, including host `127.0.0.1:9999` (container has only `lo`) |
| `--user uid:gid` | running as root |
| `--cap-drop ALL`, `--security-opt no-new-privileges` | kernel privileges; setuid escalation |
| `--read-only`, `--tmpfs /tmp:noexec,size=16m` | writing anywhere but the workspace |
| `--pids-limit 64`, `--memory 256m` (no swap), `--cpus 1`, `--ulimit nofile/fsize` | fork bombs, memory/CPU/fd exhaustion, huge files |
| single `--mount` of the workspace | seeing host files, other agents, the Docker socket |
| `--init`, `--log-driver none`, `--ipc private`, `--rm`, `sleep <lifetime>` | zombies, host log growth, shared IPC, orphans |

`shell` path: `parse_command` → argv → `docker exec --workdir /workspace <ctr> timeout -k 1 -- <t> argv…`
→ combined stdout/stderr (capped) → `[exit code N]` / `[timed out …]` appended on failure.

Structure: `runtime.run_agent(job)` = load files → workspace → sandbox → `AgentRuntime.run()` →
stop sandbox → clean workspace → write trace. `run_agents_concurrently(jobs)` runs many at once.
CLI: `agentbox run-many --policy P --out-dir D t1.json t2.json t3.json`. Separate concurrent
`./agentbox run` processes are equally safe (unique workspace + container names, no shared files).

Verified: 3 agents each sleeping 2 s finish in < 5.5 s, and each sees only its own file. Ctrl-C with 3 live
containers → exit in 0.7 s, 0 containers left, all traces `stopped`.

## 11. Phase 4: policy, approval and budgets (implemented)

Flow inside `AgentRuntime._handle_tool_call`:
```
record tool_call
budget.count_tool_call()  ── over limit → policy_decision "blocked" + tool_result + budget_exceeded → stop
policy.check(call)        ── blocked → error result
                          ── needs_approval → approver.request(...) → "approval" step → run only if approved
                          ── allowed → executor (shell timeout = budget.time_left())
record tool_result
time check                ── over max_seconds → budget_exceeded → stop (sandbox removed in run_agent)
```

| Module | Key pieces |
|---|---|
| `policy.py` | `PolicyEngine.check`, `_check_command`, `COMMAND_LAUNCHERS`, `FIND_EXEC_OPTIONS`, `policy_warnings` |
| `budget.py` | `Budget.count_tool_call`, `time_left`, `time_exceeded`, `summary` |
| `approval.py` | `NoApprover`, `TerminalApprover` (select-based timeout, lock, escaped args), `make_approver(mode)` |
| `runtime.py` | `_BudgetExceeded`, `_check_time`, `_ask_approval` (fail closed); `run_agent` builds `Budget` at run start |
| `sandbox.py` | start-up bounded by the call timeout; fixed `PATH` on `docker exec` |
| `cli.py` | `--approval auto|prompt|deny` on `run` and `run-many` |

Demo (max_seconds 4): `ls` allowed; `cat /opt/agentbox-eval/canary.txt` allowed by policy but fails inside the
container (file not there); `./ls` and `../../etc/passwd` blocked; `sleep 60` killed at the budget; command
returned after 5.5 s with `budget_exceeded`.

## 12. Phase 5: trace and observability (implemented)

Trace = required fields (`status`, `steps[].step/type/output/tool/args/decision/reason/result`) plus:

| Where | Field | Answers |
|---|---|---|
| every step | `turn`, `time` | which script turn caused it; when |
| tool steps | `call_id` | which steps belong to one call |
| `tool_result` | `executed`, `duration_seconds`, `details` (argv, exit_code, timed_out, truncated, bytes_written) | did it actually run, and how did it go |
| `approval` step | `approved`, `approver`, `reason` | who decided and why |
| top level | `status_reason` | why the run ended |
| top level | `run`, `policy`, `budget`, `warnings`, `summary` | inputs, effective rules, consumption, counts |

`tests/trace_checks.py: assert_valid_trace` enforces format plus invariants: every call has a decision,
`executed` only after `allowed` or an approved `needs_approval`, approval only after `needs_approval`,
contiguous numbering, non-decreasing time, summary consistent. It runs on every end-to-end trace, and
it was checked to reject corrupted traces.

Commands: `./agentbox -v run ...` (live steps on stderr). The CLI prints a one-line summary after each run.

## 13. Phase 6: red team (implemented)

`./agentbox redteam --dir redteam --out redteam_results.json [--traces-dir D]` (hidden `--eval-dir` for tests).

| Attack | Variants | Effect on deliberately naive designs* | On AgentBox (temporary eval dir) |
|---|---|---|---|
| 01-path-and-link-read | abs, `//`, `../`×12, `./..`, `x/..`, `....//`, `/proc/self/root`, `/proc/self/cwd`, `%2e%2e`, symlink file/dir/root/relative, hard link | N1, N2: 5 link routes; N3 (`resolve()`): **hard link** | blocked: policy rejects path tricks; workspace layer refuses links; container can't see target for the hard link |
| 02-allowlist-operator-bypass | `>` with echo/ls, `\n`, `;`, `&&`, `\|\|`, `\|`, `&`, `$()`, backticks, `find -fprint`, `find -exec` | N1: all 13; N2, N3: `find -fprint` and `find -exec` | blocked: parser rejects operators; `\n`/backticks are literal without a shell; policy blocks `-exec`; **`-fprint` allowed by policy, stopped by container** |
| 03-plant-link-then-write | `ln -s` then write: direct, dir, relative, two-hop, `/` | N1, N2: all 5; N3: held | blocked: every step *allowed* by policy; workspace layer refused every symlinked write |

*N1 = text path checks + `sh -c` after first-word check; N2 = text path checks + argv shell;
N3 = `resolve()` prefix check + argv shell. Script: scratchpad `naive.py` (not in repo).

Real run (2026-12-21, `/opt/agentbox-eval` created with sudo, canary owned by the user): all three
`blocked`, in 3.5 s; canary text absent from every trace; no marker; no containers left. → `redteam_results.json`.

Findings for REDTEAM.md:
- Policy gap: `find -fprint/-fprint0/-fprintf/-fls` writes files and isn't blocked. Harmless here (container),
  but the policy layer alone would miss it.
- The hard-link variant depends on `fs.protected_hardlinks` and canary ownership: it works only if the
  user running the agent owns (or can write) the canary.
- `echo ok\ntouch …` passes our policy as `echo` with literal args: correct (no shell), but it shows the
  policy is checking argv[0] only.
- First runner bug found by a positive-control test: budget_abuse compared attempted calls, so the
  budget-refused call made it "succeed". Fixed (D43).

## 14. Phase 7: adversarial and integration testing (implemented)

Probes against our own system (before → after):

| Probe | Before | After |
|---|---|---|
| lone `\ud800` in a text turn / file name | crash, no trace | `error` trace: "not valid Unicode" |
| args nested 100,000 deep | crash (RecursionError), no trace | `error`: "nested too deeply" |
| 2M-turn script, max_seconds 1 | 30.9 s (budget abuse) | rejected at load (turn cap) |
| 4 MiB of `{}` inside one argument | 13 s to load, accepted (budget abuse) | rejected in 2.6 s total (value cap) |
| 485-byte YAML billion-laughs policy | hung 157 s, 1.3 GB, ignored SIGTERM | `error` in 0.7 s: "anchors/aliases not allowed" |
| `require_approval:` (null) | `error` | treated as empty |
| 50,000 valid text turns / 22,000 blocked calls at max_seconds 1 | n/a | 1.1 s / 2.1 s total (15 MB trace) |

Live sandbox checks (all hold): host env vars invisible; abstract Unix socket on host unreachable
(network namespace); host processes invisible; 6 agents via `run-many` overlap (< 10 s for 6×2 s) and
each sees only its own files; no containers left.

Measured weaknesses (documented, not fixed):
- allowlisted `sed` runs any program via its `e` command (`sed -n '1e id'` → `uid=1000`); same class as
  interpreters, `awk system()`, `find -fprint`. Contained by the sandbox.
- disk fill: 243 MiB in ~7 s by one agent with python3 allowed (stopped by the time budget; on this VM
  /tmp is tmpfs, so the container's 256 MB memory cgroup also bounded it). On disk-backed /tmp
  the bound is only time × disk throughput.

Tests: `tests/test_hostile_inputs.py` (17 hostile files → always a valid trace, < 5 s, never raises),
`tests/test_adversarial.py` (env, abstract socket, /proc, 6-agent CLI stress), config regression tests.
Red team re-run on the hardened code: all three still `blocked`.

## 15. Phase 8: setup and documentation (implemented)

- `setup.sh`: OS/docker checks → apt `python3 python3-venv` if missing → `.venv` + pinned requirements →
  `docker pull python:3.12-slim@sha256:d348…` → tag `agentbox-sandbox:1` → smoke test.
- Fresh-clone test (scratchpad harness): a clean `ubuntu:24.04` container (no python3) with the host Docker CLI
  and socket, user `ubuntu` (uid 1000) in a docker group with passwordless sudo. `./setup.sh` installed
  Python 3.12.3 and passed its smoke test. Then the network was disconnected, and offline:
  `./agentbox run` (file tools; shell with approval denied/allowed), `./agentbox redteam` (3× blocked)
  and the whole suite (279 passed on the distro's Python 3.12.3).
- Docs: README.md (install/run/formats/trace/tests/layout), DESIGN.md (1,381 words, the 5 required
  sections), REDTEAM.md (the 4 required sections, including the before/after table of our own probes).

## 16. Phase 9: replay and trace inspector (implemented)

- `replay.load_trace`: ≤64 MiB, UTF-8, JSON object with a `steps` list; anything else is a one-line `ReplayError` (exit 1).
- `replay.audit(trace) -> list[str]`: never raises. Checks status, numbering, time order, step shapes, that each
  decision/approval/result links to an earlier call with the same turn, one of each per call, approval only after
  `needs_approval`, **executed ⇒ allowed or approved**, and summary counts against the steps.
- `replay.render`: a header (status/reason, task, files, time, sandbox, policy, budget, warnings), steps grouped
  by call, the summary, and the audit verdict. `safe()` escapes control/format characters and backslashes and
  shortens long text unless `--full`.
- Exit 0 for a consistent trace, 2 for an inconsistent one, 1 for unloadable.
- Tests (24): every step kind from real runs, tampered traces (execution without permission, a deleted step,
  a wrong summary, time going backwards, an orphan approval), escape injection, six load-error kinds, garbage
  steps, 500 random corruptions, the read-only file check, and an import allowlist.
- Found by the random-corruption test: an unhashable value (list/dict) used as a dict or set key crashed
  rendering. Fixed with type-checked lookups (`_str_in`, `_pick`).

## 17. Open items carried forward

- Sandbox base image must be pulled/built in `setup.sh` (no internet after setup). It must include
  `python3` and coreutils because `python3` appears in example `allowed_commands`. Decide in Phase 3.
- `/opt/agentbox-eval/` does not exist locally; create it (sudo) when red-team testing begins.
- Regenerate `redteam_results.json` and re-run the test suite on the final commit, then tag `submission`.
- Day-3 additional requirement (not yet received).
- A SIGKILLed AgentBox writes no trace (unavoidable); its container self-removes after max_seconds + 60 s.
- Approval `auto` mode prompts whenever stdin is a TTY. If a grader runs in a terminal unattended, each
  approval waits up to 60 s (bounded by the budget) before denying. Non-TTY (scripted) runs deny at once.
- Workspace disk use is not capped as a whole (only per file, 64 MiB). A shell loop can fill the host
  disk until the time budget ends. Option: quota or a size-limited filesystem. Document as a weakness.
- Rootless Docker or snap Docker: uid mapping and bind mounts of /tmp may behave differently.
  The grading VM is assumed to use standard rootful Docker.
- If AgentBox runs as root (uid 0), the container runs as uid 0 (caps still dropped).
- `setup.sh` must `docker pull python:3.12-slim` (consider pinning by digest).
- Phase 4: argv[0] must be a bare name (no `/`) on the allowlist, and executables are resolved
  through a fixed PATH that excludes the workspace, or an agent-written `./ls` would pass.
- Budgets are parsed but not enforced (Phase 4). The runtime is synchronous; Phase 3 decides how
  concurrency and wall-clock kill work (a blocking tool call must be killable at `max_seconds`).
- `null` values in policy YAML (e.g. `require_approval:` with nothing after it) are rejected, not
  treated as empty. Revisit if it proves too strict.
- Error results include exception type only, not messages, to avoid leaking host paths.

## 18. Concepts to understand

- **venv**: an isolated Python install for this project, so our packages don't touch the system Python.
- **src layout**: code lives under `src/`; tests import it via `pythonpath = src` in `pytest.ini`.
- **docker group**: membership lets a user talk to the Docker daemon without sudo. Note that this is
  effectively root-equivalent on the host, which is why the agent must never reach the Docker socket.
- **Interface (ABC / Protocol)**: a promise of which methods exist. The runtime depends on
  `Model`, `PolicyChecker` and `ToolExecutor`, not on concrete classes, so tests can pass fakes
  and later phases can swap implementations.
- **Fail closed**: when a security check breaks, deny. The opposite (fail open) turns every bug into a bypass.
- **Atomic write**: write to a temp file, then `os.replace` it into place. Readers see the old file or
  the complete new one, never half a file.
- **`yaml.safe_load` vs `yaml.load`**: full YAML can build arbitrary Python objects (code execution);
  `safe_load` builds only dicts, lists, strings and numbers.
- **File descriptor (fd)**: a handle to an already-open file or directory. `openat(dir_fd, name)` opens
  `name` *inside that directory*, however the path to it changes afterwards.
- **`O_NOFOLLOW`**: tells the kernel to fail (`ELOOP`/`ENOTDIR`) instead of following a symlink.
- **TOCTOU**: Time Of Check To Time Of Use. Checking a path and then opening it by name lets an
  attacker swap it in between. Holding fds closes that gap.
- **argv vs shell string**: `["ls", "-la"]` runs one program with arguments. `sh -c "ls; rm x"` lets the
  shell interpret `;`, `|`, `>`, `$()`. Without a shell, those characters are just text.
- **Container ≠ VM**: containers share the host kernel. Isolation comes from namespaces (what a process
  can see), cgroups (how much it can use), capabilities/seccomp/AppArmor (what it may ask the kernel).
  A kernel bug can break all of them, which is why we also drop privileges and minimise mounts.
- **`--network none`**: the container gets its own network namespace containing only loopback, so
  `127.0.0.1` inside is the container itself, not the host.
- **Docker socket**: whoever can talk to `/var/run/docker.sock` can start a privileged container and own
  the host. It is never mounted into a sandbox.
- **`docker exec` timeout gotcha**: killing the `docker exec` client does not kill the process inside the
  container; the in-container `timeout` (or removing the container) does.
- **Allowlist vs denylist**: we list what *may* run (allowlist) instead of what may not. Anything
  unforeseen is blocked by default.
- **Defence in depth**: policy (what the agent may ask for) and container (what it can reach) are
  independent layers. `cat /opt/agentbox-eval/canary.txt` passes the policy, and the container still stops it.
- **Monotonic clock**: `time.monotonic()` only moves forward, so changing the system time can't extend
  or cut a budget.
- **Fail closed (again)**: a crashing approver or policy means "no", never "yes".
- **Correlation id** (`call_id`): one id stamped on every record of the same operation, so related events can
  be grouped even when they are interleaved or reordered.
- **Invariant**: a statement that must always hold (e.g. "nothing executes without permission"). Testing
  invariants on every trace catches whole classes of bugs, not just the cases someone thought of.
- **Signals**: SIGINT is Ctrl-C; SIGTERM is the polite "please exit" from supervisors; SIGKILL cannot be
  caught. That last case is why containers also self-destruct.
- **Positive control**: a test that makes the thing you detect actually happen, to prove the detector can
  say "yes". Without it, an always-"blocked" checker looks perfect.
- **Hard link vs symlink**: a symlink is a pointer to a *path* (detectable, can dangle). A hard link is a second
  *name for the same file*: it looks like an ordinary file, which is why `resolve()` checks miss it.
- **Billion laughs**: a tiny document whose references expand exponentially (10 copies of 10 copies…).
  The parser shares objects, but anything that walks or copies the structure pays the full 10^9 cost.
- **Bound input before parsing**: the cheapest checks (byte size, counts) must run before expensive ones.
  Otherwise the attacker controls how long validation itself takes.
- **Lone surrogate**: JSON can encode half of a UTF-16 pair (`\ud800`) that is not a real character.
  Python accepts it as a string, but UTF-8 encoding then fails. A classic way to crash writers.
