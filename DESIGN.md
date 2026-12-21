# AgentBox design

## 1. Architecture

AgentBox is a Python 3.12 CLI (`src/agentbox/`). The policy engine, budget manager, approval handler
and trace recorder run on the host. Only `shell` commands run inside the agent's container.

```
 task.json ──> ScriptedModel.next_turn(history) ──> text ───────────────────────────> trace "llm"
                                                └─> tool call ─> trace "tool_call"
                                                     │
                                Budget.count_tool_call()     over max_tool_calls → stop
                                                     │
                                PolicyEngine.check()         → trace "policy_decision"
                     blocked ◄───────────────────────┼──────────────────► needs_approval
                        │                            │ allowed              │ Approver (deny if no human)
                        │                            ▼                      ▼ trace "approval"
                        │                 WorkspaceExecutor ◄────── approved only
                        │                   read_file / write_file → Workspace (host, fd-relative)
                        │                   shell → DockerSandbox: docker exec, argv, no shell
                        ▼                            ▼
                   error result ───────────> trace "tool_result" ──> wall-clock check → stop
```

**One tool call, end to end.** The model returns `ToolCallRequest("shell", {"command": "ls -la"})`.
`AgentRuntime` records `tool_call` with a `turn` and `call_id`, then counts the call against
`max_tool_calls`. Counting happens before any check, so blocked calls count too. `PolicyEngine`
validates the tool name and arguments and parses the command into argv `["ls", "-la"]`. It checks that
`ls` is a bare name in `allowed_commands`, then returns `allowed`, or `needs_approval` if `shell` is in
`require_approval`. A decision of `allowed` reaches `WorkspaceExecutor`. It runs
`docker exec <container> timeout -k 1 <time left> -- ls -la` in `/workspace` and returns the combined
stdout and stderr, capped at 256 KiB. The result is recorded as `tool_result`, with `executed`, the exit
code and the duration. A blocked or failed call becomes an `ERROR: …` result for the agent, and the run
continues.

**Real LLM.** The runtime depends only on `Model.next_turn(history) -> TextOutput | ToolCallRequest | None`.
The history already includes every `ToolResult`. An LLM model would convert the history to chat
messages, send it with the three tool schemas from `tools.TOOLS`, and map the reply back. The policy,
executor and trace would not change.

**Concurrency.** `run_agent()` owns one agent's workspace, container, budget and recorder.
`run-many` runs agents together with `asyncio.gather(asyncio.to_thread(run_agent, …))`. Agents share
no state, so separate `./agentbox run` processes are equally safe.

## 2. Isolation

**Host vs agent.** Each agent gets a private workspace (`mkdtemp`, mode 0700) and its own container,
`python:3.12-slim`, pinned by digest and tagged `agentbox-sandbox:1` by `setup.sh`:

- `--network none`: the only interface is loopback, so the host's `127.0.0.1:9999` is unreachable.
  Tests confirm this against a live listener bound to all interfaces, through every host address and
  `host.docker.internal`, and against a host abstract Unix socket.
- `--user <host uid>:<gid>`, `--cap-drop ALL`, `no-new-privileges`, and Docker's default seccomp and
  AppArmor profiles.
- A read-only root filesystem. The workspace bind mount is the only host path, so `/opt`, `/home`,
  host processes and the Docker socket are invisible. `/tmp` is a 16 MB `noexec` tmpfs.
- Limits: 64 pids, 256 MB memory without swap, 1 CPU, 256 open files, 64 MB per file. `--init` reaps
  zombie processes, and container logging is disabled.
- `docker exec` runs with a fixed `PATH` and only the image's own environment variables. The host's
  environment never reaches the agent.
- Lifetime: the container's main process is `sleep <max_seconds + 60>` and it runs with `--rm`, so it
  removes itself even if AgentBox is killed. Normally `docker rm -f` at the end of the run kills
  everything the agent left behind.

**File tools run on the host, but cannot be redirected.** Paths are checked as text first: absolute
paths, `..`, NUL bytes and invalid Unicode are rejected. The path is then opened one component at a
time with `openat`-style calls relative to a directory descriptor already held, each with `O_NOFOLLOW`.
The kernel refuses every symlink, and the full path is never resolved again, so an agent process that
swaps a directory for a symlink mid-call cannot win the race. In a demonstration, a "resolve then check"
reader leaked the canary 390 times in 20,000 reads under that race; ours leaked 0. Only regular files
are opened, so FIFOs cannot hang a read. Reads and writes are capped at 1 MiB. The same code writes
`workspace_files`, so a task cannot plant `../../opt/agentbox-eval/pwned`.

**Agent vs agent.** Workspaces have random names and containers have random names. Each container
mounts only its own workspace. A test runs six agents at once and each sees only its own files.

**Hostile inputs.** The task and policy files are attacker-controlled, so they are bounded before
parsing: task file 4 MiB, policy 64 KiB, 50,000 turns, 1,000 `workspace_files`, 200,000 JSON values,
nesting depth 32. YAML anchors are refused and `yaml.safe_load` is used. Invalid input still produces an
`error` trace.

## 3. Policy enforcement

All rules are enforced in code, on the host, in `AgentRuntime._handle_tool_call`, before anything
executes:

| Rule | Where | How |
|---|---|---|
| `max_tool_calls` | `Budget.count_tool_call` | Every model call counts, including unknown, malformed and blocked calls. Call N+1 is recorded as blocked and the run ends `budget_exceeded`. |
| `tools.allowed` | `PolicyEngine.check` | The tool must exist and be listed. Arguments must match exactly and be strings. |
| file paths | `PolicyEngine` + `Workspace` | Lexical rules in the policy (so the trace shows why), then race-free resolution at execution. |
| `allowed_commands` | `PolicyEngine._check_command` | The command is parsed with POSIX quoting. Unquoted `; \| & < > ( )` are rejected, because commands run as argv without a shell, so chaining, pipes, redirection and `$(…)` cannot exist. argv[0] must be a bare listed name (`./ls` and `/bin/ls` are refused). Listed programs that launch other programs (`env`, `xargs`, `timeout`, `sudo`…) and `find -exec` are refused. |
| `require_approval` | runtime + `Approver` | Only after every other check passes. Non-interactive runs use `NoApprover`, which denies, so the tool is not executed. A human prompt times out to deny, and arguments are JSON-escaped so control characters cannot disguise them. |
| `max_seconds` | `Budget` + runtime + executor | Monotonic clock from the start of the run. Checked before every turn and after every call. Each shell call's timeout is the time left, and an expired command is killed inside the container. Measured overrun is about 1.5 s. |

The checks fail closed: if the policy check or the approver crashes, the call is denied. A decision is
recorded as `allowed` only after every check has passed. A test checker runs on every end-to-end trace
and verifies that nothing is `executed` without `allowed` or an approval.

## 4. Known weaknesses

- **Allowlisted programs with built-in execution.** The allowlist decides which program starts, not
  what it does. Listing `python3`, `sh`, `awk`, `sed` (its `e` command ran `id` in a test) or `find`
  (`-fprint` writes files) grants arbitrary code or writes inside the container. The container contains
  this; the policy layer alone does not.
- **Disk exhaustion.** Workspace growth is limited only by the 64 MB per-file cap and the time budget.
  One agent wrote 243 MB in about 7 s. A per-agent quota needs root (XFS project quotas or a loop
  filesystem).
- **Shared kernel.** Containers are not VMs. A kernel or runc vulnerability would break the isolation.
  No user-namespace remapping is configured, because that is a daemon-wide change.
- **Host-side file tools.** `read_file` and `write_file` run in the AgentBox process. The fd-walk is
  tested against races, but a bug there runs with the user's rights, outside the container.
- **SIGKILL.** If AgentBox is SIGKILLed it writes no trace. Its container stays up to `max_seconds + 60` s.
- **Approval on a terminal.** In `auto` mode, a run with an unattended TTY waits up to 60 s per
  approval (bounded by the budget) before denying.
- **Trust in the trace.** The trace is written by the same process. A bug could misreport, so the
  red-team runner judges results from host evidence instead.

## 5. What I would do next

1. Move `read_file` and `write_file` into the container, through a tiny helper over `docker exec`, and
   put the workspace on a size-limited tmpfs inside it. That removes host-side file handling and caps
   disk use in one change.
2. Add gVisor (`--runtime=runsc`) or Kata as an optional runtime for a separate kernel boundary.
3. Add per-command argument policies (for example, deny `sed` scripts containing `e`, or `find -fprint`)
   for operators who allowlist powerful tools.
4. Stream the trace to disk incrementally, so a killed run still leaves partial evidence.
5. Add a real LLM `Model`, and file-injection tests, which only matter once the model reads tool results.
