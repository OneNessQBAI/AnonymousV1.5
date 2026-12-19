#!/usr/bin/env bash
# Container entrypoint for Anonymous V1.5.
#
#   serve     start the API (and Ollama when the image ships it)
#   ollama    start only the Ollama server
#   verify    check the tool corpus
#   shell     drop into a shell with the corpus on PATH

set -euo pipefail

log() { printf '\033[00;32m[anon15]\033[0m %s\n' "$*"; }

pull_model() {
    local model="${OLLAMA_MODEL:-hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M}"
    log "pulling model ${model}"
    ollama pull "${model}" || log "model pull failed; the platform will retry later"
}

start_ollama() {
    if ! command -v ollama >/dev/null 2>&1; then
        log "ollama is not installed in this image"
        return 1
    fi
    log "starting ollama"
    OLLAMA_HOST=0.0.0.0:11434 ollama serve &
    OLLAMA_PID=$!
    for _ in $(seq 1 60); do
        if curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
            log "ollama is ready"
            break
        fi
        sleep 1
    done
    if [[ "${ANON15_PULL_MODEL:-1}" == "1" ]]; then
        pull_model || true
    fi
}

serve() {
    start_ollama || true
    log "starting the Anonymous V1.5 API"
    mkdir -p "${WORK_ROOT:-/work}" "$(dirname "${DB_PATH:-/data/anonymous_v15.db}")"
    exec uvicorn app.main:app \
        --host 0.0.0.0 \
        --port "${PORT:-8000}" \
        --workers 1 \
        --proxy-headers
}

case "${1:-serve}" in
    serve)
        serve
        ;;
    ollama)
        start_ollama
        wait "${OLLAMA_PID}"
        ;;
    verify)
        /opt/anon15/docker/install-tools.sh --verify
        ;;
    shell)
        exec /bin/bash
        ;;
    *)
        exec "$@"
        ;;
esac
