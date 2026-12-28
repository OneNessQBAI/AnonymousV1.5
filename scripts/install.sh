#!/usr/bin/env bash
# Install every dependency of Anonymous V1.5 and launch it.
#
# One command that takes a bare machine to a running platform:
#
#   1. Docker             (container runtime)
#   2. Python 3.11+       (the API and the test-suite)
#   3. Ollama             (the local model server)
#   4. the model itself   (pulled once, cached on the host)
#   5. the container image (Kali, the tool corpus and the PWA)
#
# The script is idempotent: anything already installed is left alone.
#
#   ./scripts/install.sh
#   ./scripts/install.sh --skip-image --no-browser
#
# On Windows use scripts/install.ps1 instead.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL="${OLLAMA_MODEL:-hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M}"
PORT="${PORT:-8000}"
SKIP_IMAGE=0
NO_BROWSER=0
SKIP_MODEL=0

for argument in "$@"; do
    case "$argument" in
        --skip-image) SKIP_IMAGE=1 ;;
        --no-browser) NO_BROWSER=1 ;;
        --skip-model) SKIP_MODEL=1 ;;
        --help|-h)
            sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            printf 'unknown argument: %s\n' "$argument" >&2
            exit 1
            ;;
    esac
done

log() { printf '\033[00;36m==> %s\033[0m\n' "$*"; }
ok() { printf '    \033[00;32m[ok]\033[0m %s\n' "$*"; }
skip() { printf '    \033[00;90m[skip]\033[0m %s\n' "$*"; }
warn() { printf '    \033[00;33m[warn]\033[0m %s\n' "$*" >&2; }
die() { printf '\033[00;31m[fail]\033[0m %s\n' "$*" >&2; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

SUDO=""
if [[ "$(id -u)" -ne 0 ]] && have sudo; then
    SUDO="sudo"
fi

# -- Docker ---------------------------------------------------------------

install_docker() {
    log "Docker"

    if have docker; then
        ok "docker is installed"
    else
        warn "installing Docker"
        if have apt-get; then
            $SUDO apt-get update -qq
            $SUDO apt-get install -y --no-install-recommends ca-certificates curl gnupg
            $SUDO install -m 0755 -d /etc/apt/keyrings
            curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
                | $SUDO gpg --dearmor -o /etc/apt/keyrings/docker.gpg
            $SUDO chmod a+r /etc/apt/keyrings/docker.gpg
            . /etc/os-release
            echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg]" \
                "https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
                | $SUDO tee /etc/apt/sources.list.d/docker.list >/dev/null
            $SUDO apt-get update -qq
            $SUDO apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
            $SUDO systemctl enable --now docker || true
        elif have dnf; then
            $SUDO dnf install -y dnf-plugins-core
            $SUDO dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
            $SUDO dnf install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
            $SUDO systemctl enable --now docker || true
        else
            die "install Docker manually: https://docs.docker.com/engine/install/"
        fi
        ok "Docker installed"
    fi

    if ! docker info >/dev/null 2>&1; then
        warn "the Docker daemon is not running; trying to start it"
        $SUDO systemctl start docker 2>/dev/null || true
    fi
    for _ in $(seq 1 30); do
        docker info >/dev/null 2>&1 && break
        sleep 4
    done
    docker info >/dev/null 2>&1 || die "the Docker daemon is not responding. Start it and run this script again."
    ok "the Docker daemon is running"
}

# -- Python ---------------------------------------------------------------

install_python() {
    log "Python"

    local python=""
    for candidate in python3 python; do
        if have "$candidate"; then
            if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
                python="$candidate"
                break
            fi
        fi
    done

    if [[ -z "${python}" ]]; then
        warn "installing Python 3"
        if have apt-get; then
            $SUDO apt-get update -qq
            $SUDO apt-get install -y --no-install-recommends python3 python3-pip python3-venv
        elif have dnf; then
            $SUDO dnf install -y python3 python3-pip
        elif have brew; then
            brew install python
        else
            die "install Python 3.11 or newer manually"
        fi
        python="python3"
    fi
    ok "python $("${python}" -c 'import platform; print(platform.python_version())')"

    local venv="${REPO_ROOT}/.venv"
    if [[ ! -x "${venv}/bin/python" ]]; then
        warn "creating the virtual environment"
        "${python}" -m venv "${venv}"
    fi
    local venv_python="${venv}/bin/python"
    warn "installing the Python dependencies"
    "${venv_python}" -m pip install --quiet --upgrade pip
    "${venv_python}" -m pip install --quiet -r "${REPO_ROOT}/requirements-dev.txt"
    ok "the Python dependencies are installed"
}

# -- Ollama ---------------------------------------------------------------

install_ollama() {
    log "Ollama"

    if ! have ollama; then
        warn "installing Ollama"
        curl -fsSL https://ollama.com/install.sh | sh
    fi
    have ollama || die "ollama is not on PATH. Restart the shell and run this script again."
    ok "ollama $(ollama --version 2>/dev/null | tail -n 1)"

    export OLLAMA_HOST="127.0.0.1:11434"
    if ! curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
        warn "starting the Ollama server"
        (setsid ollama serve >/tmp/ollama-serve.log 2>&1 &) || true
        for _ in $(seq 1 30); do
            curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1 && break
            sleep 2
        done
    fi
    curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1 \
        || die "the Ollama server did not come up on 127.0.0.1:11434"
    ok "the Ollama server is running"

    if [[ "${SKIP_MODEL}" -eq 1 ]]; then
        skip "skipping the model download"
        return
    fi

    if curl -fsS http://127.0.0.1:11434/api/tags 2>/dev/null | grep -qF "${MODEL}"; then
        ok "the model is already present: ${MODEL}"
        return
    fi

    warn "pulling ${MODEL} (about 400 MB, once)"
    ollama pull "${MODEL}" || die "the model could not be pulled"
    ok "the model is ready"
}

# -- image and launch -----------------------------------------------------

build_image() {
    log "The container image"
    if [[ "${SKIP_IMAGE}" -eq 1 ]]; then
        skip "skipping the image build"
        return
    fi
    warn "building anonymous-v15 (the tool corpus takes a while)"
    docker build -f "${REPO_ROOT}/docker/Dockerfile" -t anonymous-v15:latest \
        --build-arg INSTALL_WORDLISTS=0 "${REPO_ROOT}"
    ok "the image is built"
}

start_platform() {
    log "Starting the platform"

    docker compose -f "${REPO_ROOT}/docker-compose.yml" up -d

    warn "waiting for the API to become healthy"
    local healthy=0
    for _ in $(seq 1 60); do
        if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
            healthy=1
            break
        fi
        sleep 3
    done
    if [[ "${healthy}" -ne 1 ]]; then
        warn "the API did not become healthy; the container log follows"
        docker compose -f "${REPO_ROOT}/docker-compose.yml" logs --tail 40
        die "the platform did not start"
    fi

    local status
    status="$(curl -fsS "http://127.0.0.1:${PORT}/api/status")"
    ok "the API is healthy on port ${PORT}"
    printf '    tools: %s\n' "$(printf '%s' "${status}" | sed 's/.*"tools":\([0-9]*\).*/\1/')"

    printf '\n    the console is at http://127.0.0.1:%s/\n' "${PORT}"
    if [[ "${NO_BROWSER}" -ne 1 ]]; then
        if have xdg-open; then xdg-open "http://127.0.0.1:${PORT}/" || true
        elif have open; then open "http://127.0.0.1:${PORT}/" || true
        fi
        ok "the browser is open"
    fi
}

# -- run ------------------------------------------------------------------

printf '\n\033[00;37mAnonymous V1.5 - installing and launching\033[0m\n'
printf 'repository: %s\n' "${REPO_ROOT}"

install_docker
install_python
install_ollama
build_image
start_platform

printf '\n\033[00;32mDone. The platform is running.\033[0m\n'
printf 'Stop it with: docker compose down\n'
