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

model_present() {
    local model="${OLLAMA_MODEL:-hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M}"
    curl -fsS http://127.0.0.1:11434/api/tags 2>/dev/null | grep -qF "${model}"
}

# Loading the weights takes far longer than answering a question.  Warming the
# model once at startup means the operator's first mission does not pay for it.
warm_model() {
    local model="${OLLAMA_MODEL:-hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M}"
    log "warming the model"
    curl -fsS http://127.0.0.1:11434/api/chat \
        -H 'Content-Type: application/json' \
        -d "{\"model\":\"${model}\",\"messages\":[{\"role\":\"user\",\"content\":\"ready\"}],\"think\":false,\"stream\":false,\"options\":{\"num_predict\":1}}" \
        >/dev/null 2>&1 || true
}

start_ollama() {
    if ! command -v ollama >/dev/null 2>&1; then
        log "ollama is not installed in this image"
        return 1
    fi
    log "starting ollama"
    # A bounded context is the single biggest speed factor for a small model on
    # a long transcript, and a second parallel slot lets the operator's
    # questions be answered while a mission is generating.
    OLLAMA_HOST=0.0.0.0:11434 \
    OLLAMA_CONTEXT_LENGTH="${OLLAMA_CONTEXT_LENGTH:-4096}" \
    OLLAMA_NUM_PARALLEL="${OLLAMA_NUM_PARALLEL:-2}" \
    OLLAMA_KEEP_ALIVE="${OLLAMA_KEEP_ALIVE:-30m}" \
    ollama serve &
    OLLAMA_PID=$!
    for _ in $(seq 1 60); do
        if curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
            log "ollama is ready"
            break
        fi
        sleep 1
    done
    if [[ "${ANON15_PULL_MODEL:-1}" == "1" ]]; then
        # The model is fetched in the background so the API - and therefore the
        # console - is reachable while the download runs.  The agent loop
        # reports a transport error until the model lands.
        if model_present; then
            log "the model is already present"
            ( warm_model || true ) &
        else
            ( pull_model && warm_model || true ) &
        fi
    fi
}

# The VM screen: an X server inside the container, x11vnc on it, and a
# terminal that tails the mission's console log.  noVNC serves the viewer and
# the platform proxies it over its own port, so the operator watches the same
# commands the console shows arrive inside a real Kali session.
#
# Every stage is checked: Xvfb is waited for, x11vnc is waited for, and each
# client writes its errors to $WORK_ROOT/vm-display.log instead of discarding
# them.  A display that cannot start is reported by /api/vnc rather than left
# as a silent blank screen.
# The window manager has to be answering on the display before anything is
# started on it.  A window that is mapped before the manager has claimed the
# root is never managed: it is left unmapped, nothing is painted, and the
# operator is left looking at a black screen even though the display is
# perfectly alive.
wm_is_ready() {
    xprop -root -notype _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id'
}

# A window manager that has died stays in the process table as a zombie,
# because the API process is the container's init and does not reap its
# children.  A zombie is not running, so it does not count here.
#
# The name is matched as a pattern and not spelled out: a process that looks
# for the window manager by name - pkill -f openbox, for instance - would
# otherwise match this check itself and kill it half way through.
wm_is_running() {
    ps -eo stat=,comm= 2>/dev/null \
        | awk '$2 ~ /^op.nbox$/ && $1 !~ /^Z/ { found = 1 } END { exit !found }'
}

# Put the windows back on the screen with the platform's own repair.  A
# terminal the window manager missed is left unmapped, and a window manager
# that is restarted withdraws the windows it was holding.
#
# The repair only touches a window that is hidden, so it is safe to run it
# over and over: it costs nothing when the screen is already right.
put_windows_back() {
    local display="$1"
    local vm_log="$2"
    local attempts="${3:-12}"
    local delay="${4:-0.5}"
    local python="/opt/anon15/.venv/bin/python"
    if [[ ! -x "$python" ]]; then
        return 0
    fi
    DISPLAY="$display" "$python" -c '
import sys
sys.path.insert(0, "/opt/anon15")
from app.vm.screen import restore
result = restore(attempts=int(sys.argv[1]), delay=float(sys.argv[2]))
if result["restored"] or result["failed"]:
    print(result)
' "$attempts" "$delay" >>"$vm_log" 2>&1 || true
}

repair_viewer() {
    local vm_log="$1"
    local patcher="/opt/anon15/docker/novnc_patch.py"
    local python="/opt/anon15/.venv/bin/python"
    if [[ ! -f "$patcher" ]]; then
        return 0
    fi
    if [[ ! -x "$python" ]]; then
        python="$(command -v python3 || true)"
    fi
    if [[ -z "$python" ]]; then
        log "there is no python to repair the browser viewer with"
        return 0
    fi
    VNC_WEB_DIR="${VNC_WEB_DIR:-/usr/share/novnc}" "$python" "$patcher" \
        >>"$vm_log" 2>&1 || true
}

start_window_manager() {
    local display="$1"
    local vm_log="$2"
    if wm_is_running; then
        return 0
    fi
    log "starting the window manager on ${display}"
    ( DISPLAY="$display" openbox >>"$vm_log" 2>&1 & )
    for _ in $(seq 1 75); do
        if wm_is_ready; then
            log "the window manager is managing ${display}"
            return 0
        fi
        sleep 0.2
    done
    log "the window manager did not take the display; see ${vm_log}"
    printf '[%s] the window manager did not take %s\n' \
        "$(date -u +%H:%M:%SZ)" "$display" >>"$vm_log"
    return 1
}

# The screen is supervised.  A window manager that goes away leaves the
# windows it was holding withdrawn and the screen black, so the manager is
# started again and the windows are put back.
#
# The supervisor is the last line of defence for the screen, so nothing in it
# is allowed to end it: every command is allowed to fail and the loop goes
# on.  It also watches the screen itself, because a manager that is running
# can still leave a window it decided to iconify, and an iconified window is
# not drawn.
watch_window_manager() {
    local display="$1"
    local vm_log="$2"
    set +e
    while true; do
        sleep 5
        if ! wm_is_running; then
            log "the window manager is gone; starting it again"
            start_window_manager "$display" "$vm_log" || true
            put_windows_back "$display" "$vm_log" 12 0.5
        else
            put_windows_back "$display" "$vm_log" 1 0.1
        fi
    done
}

start_display() {
    if [[ "${VNC_ENABLED:-1}" != "1" ]]; then
        log "vm screen disabled"
        return 0
    fi
    if ! command -v Xvfb >/dev/null 2>&1 || ! command -v x11vnc >/dev/null 2>&1 \
        || ! command -v xdpyinfo >/dev/null 2>&1; then
        log "Xvfb/x11vnc/xdpyinfo are not installed; the vm screen will report unavailable"
        return 0
    fi
    local display="${VNC_DISPLAY:-:1}"
    local rfb_port="${VNC_PORT:-5900}"
    local work="${WORK_ROOT:-/work}"
    local feed="${EVENT_LOG_PATH:-${work}/console.log}"
    local vm_log="${work}/vm-display.log"
    local geometry="${VNC_GEOMETRY:-1280x800x24}"

    mkdir -p "$(dirname "$feed")" "$work" /tmp/.X11-unix
    touch "$feed" "$vm_log"
    # The browser's own context menu covers the screen when the operator
    # right-clicks in it, and a right click that a trackpad reports on its
    # own never reaches the machine.  The viewer is repaired before it is
    # served, and what was repaired is written to the log.
    repair_viewer "$vm_log"
    # Xvfb refuses to start when its socket directory is missing or private to
    # another uid; the mode below is the one an X server expects.
    chmod 1777 /tmp/.X11-unix 2>/dev/null || true
    if [[ ! -s "$feed" ]]; then
        printf 'Anonymous V1.5 - mission console\nCommands and responses appear here as they are fired.\n\n' >>"$feed"
    fi
    printf '\n[%s] vm screen: display=%s rfb=%s geometry=%s\n' \
        "$(date -u +%H:%M:%SZ)" "$display" "$rfb_port" "$geometry" >>"$vm_log"

    # Clients launched below inherit this; each launch repeats DISPLAY so a
    # window does not depend on how the function was reached.
    export DISPLAY="$display"

    if xdpyinfo -display "$display" >/dev/null 2>&1; then
        log "the vm display ${display} is already running"
    else
        # A container restart leaves the X lock and socket behind even though
        # no server is running, and Xvfb then refuses to start ("server is
        # already active").  The display has just been probed and found dead,
        # so the stale files belong to a server that no longer exists.
        local display_number="${display#:}"
        if ! pgrep -f "Xvfb ${display} " >/dev/null 2>&1; then
            rm -f "/tmp/.X${display_number}-lock" "/tmp/.X11-unix/X${display_number}"
        fi
        log "starting the vm screen on ${display} (vnc ${rfb_port})"
        Xvfb "$display" -screen 0 "$geometry" -nolisten tcp -ac -noreset \
            >>"$vm_log" 2>&1 &
        local xvfb_pid=$!
        local ready=0
        for _ in $(seq 1 50); do
            if xdpyinfo -display "$display" >/dev/null 2>&1; then
                ready=1
                break
            fi
            if ! kill -0 "$xvfb_pid" 2>/dev/null; then
                break
            fi
            sleep 0.2
        done
        if [[ "$ready" != "1" ]]; then
            log "the vm display did not come up; see ${vm_log}"
            printf '[%s] Xvfb did not accept a connection on %s\n' \
                "$(date -u +%H:%M:%SZ)" "$display" >>"$vm_log"
            return 0
        fi
        log "the vm display is answering on ${display}"
    fi

    if ! (exec 3<>/dev/tcp/127.0.0.1/"${rfb_port}") >/dev/null 2>&1; then
        x11vnc -display "$display" -forever -shared -nopw -rfbport "$rfb_port" \
            -localhost -quiet >>"$vm_log" 2>&1 &
        local vnc_pid=$!
        local vnc_ready=0
        for _ in $(seq 1 50); do
            if (exec 3<>/dev/tcp/127.0.0.1/"${rfb_port}") >/dev/null 2>&1; then
                vnc_ready=1
                break
            fi
            if ! kill -0 "$vnc_pid" 2>/dev/null; then
                break
            fi
            sleep 0.2
        done
        if [[ "$vnc_ready" == "1" ]]; then
            log "the vnc server is answering on ${rfb_port}"
        else
            log "the vnc server did not come up; see ${vm_log}"
            printf '[%s] x11vnc did not listen on %s\n' \
                "$(date -u +%H:%M:%SZ)" "$rfb_port" >>"$vm_log"
        fi
    fi

    if command -v openbox >/dev/null 2>&1; then
        # The window manager is started and waited for before the terminals
        # are: a terminal that maps its window while the manager is still
        # starting up is never managed, and a window that is not managed is
        # never drawn.
        start_window_manager "$display" "$vm_log" || true
        # The screen is supervised, because a manager that goes away leaves
        # the windows it was holding withdrawn and the screen black.  The
        # supervisor is given a session of its own, so that a signal aimed
        # at the service does not stop it.
        setsid bash "$0" watch "$display" "$vm_log" >>"$vm_log" 2>&1 &
    fi

    if command -v xterm >/dev/null 2>&1; then
        # One window tails the console mirror; the other is a shell on the
        # same display, so the operator can type inside the VM.
        if ! pgrep -f "xterm -T anon15 mission feed" >/dev/null 2>&1; then
            ( DISPLAY="$display" xterm -T "anon15 mission feed" \
                -fa Monospace -fs 10 -bg black -fg "#00ff9c" \
                -geometry 150x40+8+8 -e tail -n +1 -F "$feed" \
                >>"$vm_log" 2>&1 & )
        fi
        if ! pgrep -f "xterm -T anon15 shell" >/dev/null 2>&1; then
            ( DISPLAY="$display" xterm -T "anon15 shell" \
                -fa Monospace -fs 10 -bg black -fg "#00d4ff" \
                -geometry 130x24+8+560 -e bash -l \
                >>"$vm_log" 2>&1 & )
        fi
        local feed_open=0
        for _ in $(seq 1 15); do
            if pgrep -f "xterm -T anon15 mission feed" >/dev/null 2>&1; then
                feed_open=1
                break
            fi
            sleep 0.2
        done
        if [[ "$feed_open" == "1" ]]; then
            log "the mission feed is open on ${display}"
        else
            log "the mission feed did not open; see ${vm_log}"
            printf '[%s] xterm did not start on %s\n' \
                "$(date -u +%H:%M:%SZ)" "$display" >>"$vm_log"
        fi
        # The terminals have had a moment to map their windows.  Any that
        # the window manager missed are mapped again, so the screen is never
        # left black.
        put_windows_back "$display" "$vm_log"
    fi
}

serve() {
    start_ollama || true
    start_display || true
    log "starting the Anonymous V1.5 API"
    mkdir -p "${WORK_ROOT:-/work}" "$(dirname "${DB_PATH:-/data/anonymous_v15.db}")"
    exec uvicorn app.main:app \
        --host 0.0.0.0 \
        --port "${PORT:-8000}" \
        --workers 1 \
        --proxy-headers
}

# Rebuild the display from scratch.
#
# Putting a window back is enough when the display is healthy and a single
# window was withdrawn.  It is not enough when the display itself is in a
# bad state: the X server is wedged, the VNC server has died, or the window
# manager is running but not drawing.  Then everything that touches the
# display is stopped and started again.
#
# The screen can be black while the display is perfectly alive, and that is
# the case this is for.  The browser is told to reconnect by the platform,
# which reloads the frame after the display is back.
restart_display() {
    local display="${VNC_DISPLAY:-:1}"
    local rfb_port="${VNC_PORT:-5900}"
    local work="${WORK_ROOT:-/work}"
    local vm_log="${work}/vm-display.log"
    local display_number="${display#:}"

    log "restarting the vm display on ${display}"
    mkdir -p "$work" /tmp/.X11-unix
    touch "$vm_log"

    # The supervisor is stopped first.  It watches the window manager and
    # would start another one while the display is being rebuilt, and two
    # window managers on one display fight over the same windows.
    pkill -f "anon15-entrypoint watch" 2>/dev/null || true

    # The clients go first and the server they talk to goes last: a client
    # that is killed after its server has gone leaves a stale lock behind.
    pkill -f "xterm -T anon15" 2>/dev/null || true
    pkill -f "x11vnc .*-rfbport ${rfb_port}" 2>/dev/null || true
    pkill -x openbox 2>/dev/null || true
    pkill -x Xvfb 2>/dev/null || true

    # The X server is gone, so the lock and the socket it left behind
    # belong to a server that no longer exists and would stop a new one
    # from starting.
    rm -f "/tmp/.X${display_number}-lock" "/tmp/.X11-unix/X${display_number}"

    # The same code that starts the display at boot starts it here, so the
    # two paths cannot drift apart.
    export VNC_DISPLAY="$display"
    export VNC_PORT="$rfb_port"
    export WORK_ROOT="$work"
    start_display

    log "the vm display on ${display} has been restarted"
}

case "${1:-serve}" in
    serve)
        serve
        ;;
    restart-display)
        restart_display
        ;;
    watch)
        # The screen supervisor.  It is started as a process of its own so
        # that it survives the service and keeps the screen alive.
        watch_window_manager "${2:-:1}" \
            "${3:-${WORK_ROOT:-/work}/vm-display.log}"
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
