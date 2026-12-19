#!/usr/bin/env bash
# Install the Anonymous V1.5 tool corpus into a Kali container.
#
# The script is idempotent and grouped by category.  Run it with --verify to
# assert that the corpus is present; the check counts the binaries that the
# manifest names, not the packages that were installed.
#
#   ./docker/install-tools.sh            # install
#   ./docker/install-tools.sh --verify   # assert >= MINIMUM_TOOLS binaries
#   ./docker/install-tools.sh --list     # show the corpus

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
MANIFEST="${REPO_ROOT}/app/tools/manifest.json"

MINIMUM_TOOLS="${MINIMUM_TOOLS:-160}"
MODE="install"
export DEBIAN_FRONTEND=noninteractive

log()  { printf '\033[00;32m[anon15]\033[0m %s\n' "$*"; }
warn() { printf '\033[00;33m[anon15]\033[0m %s\n' "$*" >&2; }
fail() { printf '\033[00;31m[anon15]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'USAGE'
Usage: install-tools.sh [--install|--verify|--list]

  --install   Install every tool in the manifest (default).
  --verify    Check that at least MINIMUM_TOOLS binaries are installed.
  --list      Print the corpus grouped by category.
  --help      Show this message.
USAGE
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --install) MODE="install" ;;
        --verify)  MODE="verify" ;;
        --list)    MODE="list" ;;
        --help|-h) usage; exit 0 ;;
        *) fail "unknown argument: $1" ;;
    esac
    shift
done

[[ -f "${MANIFEST}" ]] || fail "manifest not found: ${MANIFEST}"

# -- corpus helpers -------------------------------------------------------

corpus_packages() {
    python3 - "$MANIFEST" <<'PY'
import json, sys
manifest = json.load(open(sys.argv[1], encoding="utf-8"))
seen = []
for tool in manifest["tools"]:
    package = tool["package"]
    if package not in seen:
        seen.append(package)
sys.stdout.write("\n".join(seen) + "\n")
PY
}

corpus_binaries() {
    python3 - "$MANIFEST" <<'PY'
import json, sys
manifest = json.load(open(sys.argv[1], encoding="utf-8"))
sys.stdout.write("\n".join(tool["binary"] for tool in manifest["tools"]) + "\n")
PY
}

corpus_by_category() {
    python3 - "$MANIFEST" <<'PY'
import json, sys
from collections import defaultdict
manifest = json.load(open(sys.argv[1], encoding="utf-8"))
groups = defaultdict(list)
for tool in manifest["tools"]:
    groups[tool["category"]].append(tool)
for category in sorted(groups):
    print(f"\n== {category} ({len(groups[category])}) ==")
    for tool in groups[category]:
        print(f"  {tool['binary']:<24} {tool['package']}")
PY
}

# -- modes ----------------------------------------------------------------

if [[ "${MODE}" == "list" ]]; then
    corpus_by_category
    exit 0
fi

if [[ "${MODE}" == "verify" ]]; then
    missing=0
    present=0
    while read -r binary; do
        # Strip any carriage return: some hosts emit CRLF.
        binary="${binary%$'\r'}"
        [[ -n "${binary}" ]] || continue
        if command -v "${binary}" >/dev/null 2>&1; then
            present=$((present + 1))
        else
            missing=$((missing + 1))
            printf 'missing: %s\n' "${binary}" >&2
        fi
    done < <(corpus_binaries)

    log "binaries present: ${present}"
    if [[ ${present} -lt ${MINIMUM_TOOLS} ]]; then
        fail "only ${present} tools installed, at least ${MINIMUM_TOOLS} are required"
    fi
    log "tool corpus verified: ${present} >= ${MINIMUM_TOOLS}"
    exit 0
fi

# -- install ---------------------------------------------------------------

log "updating package lists"
apt-get update -qq

log "installing base packages"
apt-get install -y --no-install-recommends \
    ca-certificates curl wget git gnupg jq python3 python3-pip python3-venv \
    build-essential pkg-config libssl-dev libffi-dev libxml2-dev libxslt1-dev \
    zlib1g-dev unzip p7zip-full file binutils procps net-tools iproute2 iputils-ping \
    dnsutils netcat-openbsd socat openssh-client telnet >/dev/null

log "installing corpus packages"
PIP_PACKAGES=()
APT_PACKAGES=()
while read -r package; do
    [[ -n "${package}" ]] || continue
    if [[ "${package}" == pip:* ]]; then
        PIP_PACKAGES+=("${package#pip:}")
    else
        APT_PACKAGES+=("${package}")
    fi
done < <(corpus_packages)

if [[ ${#APT_PACKAGES[@]} -gt 0 ]]; then
    # shellcheck disable=SC2086
    apt-get install -y --no-install-recommends ${APT_PACKAGES[@]} >/dev/null || \
        warn "some apt packages were unavailable; continuing to verify"
fi

if [[ ${#PIP_PACKAGES[@]} -gt 0 ]]; then
    log "installing python packages: ${PIP_PACKAGES[*]}"
    python3 -m pip install --no-cache-dir --break-system-packages \
        "${PIP_PACKAGES[@]}" >/dev/null || warn "some pip packages failed to install"
fi

log "refreshing the exploit database"
searchsploit --update >/dev/null 2>&1 || true

log "installing wordlists"
mkdir -p /usr/share/wordlists
for list in dirb medium big; do
    apt-get install -y --no-install-recommends "wordlists${list}" >/dev/null 2>&1 || true
done
if [[ ! -e /usr/share/wordlists/dirb ]]; then
    git clone --depth 1 https://github.com/decalage2/wordlists.git /usr/share/wordlists >/dev/null 2>&1 || true
fi

log "installing seclists"
git clone --depth 1 https://github.com/danielmiessler/SecLists.git /opt/SecLists >/dev/null 2>&1 || true
ln -sfn /opt/SecLists /usr/share/wordlists/seclists 2>/dev/null || true

log "tool install complete - run with --verify to check the corpus"
"${BASH_SOURCE[0]}" --verify
