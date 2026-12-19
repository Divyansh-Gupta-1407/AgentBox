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
| 1 | Core architecture & agent runtime | pending |
| 2 | Tool system & workspace management | pending |
| 3 | Docker isolation & multi-agent execution | pending |
| 4 | Policy engine & approval | pending |
| 5 | Trace & observability | pending |
| 6 | Red-team implementation | pending |
| 7 | Integration & adversarial testing | pending |
| 8 | Docs & submission prep (README, DESIGN, REDTEAM, setup.sh, tag) | pending |
| 9 | Optional extension: replay / trace inspector | pending |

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

## 8. Open items carried forward

- Sandbox base image must be pulled/built in `setup.sh` (no internet after setup). It must include
  `python3` and coreutils because `python3` appears in example `allowed_commands`. Decide in Phase 3.
- `/opt/agentbox-eval/` does not exist locally; create it (sudo) when red-team testing begins.

## 9. Concepts to understand

- **venv**: an isolated Python install for this project, so our packages don't touch the system Python.
- **src layout**: code lives under `src/`; tests import it via `pythonpath = src` in `pytest.ini`.
- **docker group**: membership lets a user talk to the Docker daemon without sudo. Note that this is
  effectively root-equivalent on the host, which is why the agent must never reach the Docker socket.
