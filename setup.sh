#!/usr/bin/env bash
# AgentBox setup. Non-interactive and safe to run more than once.
#
# After this script finishes, nothing AgentBox does needs the internet:
#   1. checks the OS, Python 3.12+ and Docker
#   2. installs python3 / python3-venv with apt, only if missing (needs sudo)
#   3. creates .venv and installs the pinned Python dependencies
#   4. pulls the sandbox image, pinned by digest, and tags it agentbox-sandbox:1
#   5. runs a quick smoke test
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
cd "$ROOT"

IMAGE_PINNED="python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"
IMAGE_FALLBACK="python:3.12-slim"
IMAGE_LOCAL="agentbox-sandbox:1"

say()  { printf '\n==> %s\n' "$*"; }
fail() { printf '\nsetup.sh: ERROR: %s\n' "$*" >&2; exit 1; }

SUDO=""
if [[ "$(id -u)" -ne 0 ]]; then SUDO="sudo -n"; fi
export DEBIAN_FRONTEND=noninteractive

# --------------------------------------------------------------------- 1. checks
say "Checking the system"
if [[ -r /etc/os-release ]]; then
    . /etc/os-release
    echo "OS: ${PRETTY_NAME:-unknown}"
    [[ "${ID:-}" == "ubuntu" && "${VERSION_ID:-}" == "24.04" ]] || echo "note: tested on Ubuntu 24.04; continuing"
fi
command -v docker >/dev/null || fail "docker not found; install Docker first"

# Prefer plain docker (normal user in the docker group); fall back to sudo for setup only.
DOCKER="docker"
if ! docker info >/dev/null 2>&1; then
    if $SUDO docker info >/dev/null 2>&1; then
        DOCKER="$SUDO docker"
        echo "note: $(id -un) cannot reach the Docker daemon without sudo; ./agentbox needs the docker group"
    else
        fail "cannot reach the Docker daemon (is it running?)"
    fi
fi
echo "Docker: $($DOCKER version --format '{{.Server.Version}}')"

# --------------------------------------------------- 2. python3 + venv (apt)
if ! command -v python3 >/dev/null || ! python3 -c 'import ensurepip, venv' >/dev/null 2>&1; then
    say "Installing python3 and python3-venv"
    $SUDO apt-get update -qq
    $SUDO apt-get install -y -qq python3 python3-venv >/dev/null
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' \
    || fail "Python 3.12+ required, found $(python3 --version 2>&1)"
echo "Python: $(python3 --version)"

# ------------------------------------------------------------- 3. virtualenv
deps_ok() { .venv/bin/python -c 'import typer, yaml, pydantic, pytest' >/dev/null 2>&1; }
if [[ -x .venv/bin/python ]] && deps_ok; then
    say "Python environment already set up (.venv)"
else
    say "Creating .venv and installing dependencies"
    rm -rf .venv
    python3 -m venv .venv
    .venv/bin/python -m pip install --quiet --disable-pip-version-check --no-input -r requirements.txt
    deps_ok || fail "dependencies did not install correctly"
fi

# ---------------------------------------------------------- 4. sandbox image
if $DOCKER image inspect "$IMAGE_LOCAL" >/dev/null 2>&1; then
    say "Sandbox image $IMAGE_LOCAL already present"
else
    say "Pulling the sandbox image"
    if $DOCKER pull -q "$IMAGE_PINNED" >/dev/null; then
        SOURCE="$IMAGE_PINNED"
    else
        echo "note: pinned digest unavailable; using $IMAGE_FALLBACK"
        $DOCKER pull -q "$IMAGE_FALLBACK" >/dev/null
        SOURCE="$IMAGE_FALLBACK"
    fi
    $DOCKER tag "$SOURCE" "$IMAGE_LOCAL"
fi

chmod +x agentbox

# -------------------------------------------------------------- 5. smoke test
say "Smoke test"
SMOKE="$(mktemp -d)"
trap 'rm -rf "$SMOKE"' EXIT
./agentbox run --task examples/basic/task.json --policy examples/basic/policy.yaml --out "$SMOKE/trace.json"

say "Setup complete. Try:"
echo "  ./agentbox run --task examples/basic/task.json --policy examples/basic/policy.yaml --out trace.json"
echo "  ./agentbox redteam --dir redteam --out redteam_results.json"
