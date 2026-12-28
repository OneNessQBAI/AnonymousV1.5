# Anonymous V1.5 - Kali container with Ollama and the platform runtime.
#
#   docker build -f docker/Dockerfile -t anonymous-v15 .
#   docker run --rm -it -p 8000:8000 anonymous-v15
#
# The image carries the whole tool corpus: 280+ security binaries installed
# from Kali, Ollama for the local model, and the FastAPI service that drives
# the agents.

FROM kalilinux/kali-rolling AS base

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    KALI_USER=anon15 \
    WORK_ROOT=/work \
    DB_PATH=/data/anonymous_v15.db

RUN apt-get update -qq && \
    apt-get upgrade -yqq && \
    apt-get install -y --no-install-recommends \
        ca-certificates curl wget git gnupg jq openssl \
        python3 python3-pip python3-venv python3-dev \
        build-essential pkg-config \
        libssl-dev libffi-dev libxml2-dev libxslt1-dev zlib1g-dev \
        unzip p7zip-full file binutils procps net-tools iproute2 \
        iputils-ping dnsutils netcat-openbsd socat openssh-client telnet \
        systemd-timesyncd && \
    rm -rf /var/lib/apt/lists/*

# -- the front end --------------------------------------------------------
#
# The PWA is a static export served by the FastAPI process, so it is built
# here with Node and copied into the runtime image as plain files.

FROM node:22-bookworm-slim AS web

WORKDIR /web

COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY web/ ./
RUN node scripts/make-icons.mjs && npm run export

# -- the tool corpus ------------------------------------------------------

# The tool corpus.  This is the long pole of the build; it is cached by
# Docker until the corpus itself changes.  It lives in its own stage so that
# changing the Ollama version or the front end does not invalidate it.
FROM base AS corpus

ARG INSTALL_WORDLISTS=1

WORKDIR /opt/anon15

COPY docker/install-tools.sh ./docker/install-tools.sh
COPY app/tools/manifest.json ./app/tools/manifest.json

RUN chmod +x docker/install-tools.sh && \
    mkdir -p /work /data && \
    INSTALL_WORDLISTS="${INSTALL_WORDLISTS}" ./docker/install-tools.sh --install

# -- the platform ---------------------------------------------------------

FROM corpus AS runtime

WORKDIR /opt/anon15

# The VM screen.  Xvfb is the display, x11vnc publishes it, noVNC serves the
# browser viewer and openbox gives the screen a window manager.  This layer is
# in the runtime stage on purpose: the tool corpus above stays cached.
#
# tini is the container's init.  The API replaces the shell as PID 1 when it
# starts, and a process that is PID 1 has to reap the orphans its children
# leave behind: the X server, the VNC server and the window manager are
# started and stopped as the display is rebuilt, and every one of them that
# is not reaped stays in the process table as a zombie for the life of the
# container.
RUN apt-get update -qq && \
    apt-get install -y --no-install-recommends \
        xvfb x11vnc x11-utils novnc openbox xterm tini && \
    rm -rf /var/lib/apt/lists/*

# Kali rolling ships Python 3.14 as its default interpreter, but the pinned
# pydantic-core 2.27.2 has no 3.14 wheel and cannot be built from source
# without a Rust toolchain.  Python 3.13 is still in the archive and every
# pinned dependency publishes a 3.13 wheel, so the platform runs on a 3.13
# virtual environment.  The interpreter is pinned here rather than upgraded
# so that the image and the host install the same dependency set.
RUN apt-get update -qq && \
    apt-get install -y --no-install-recommends \
        python3.13 python3.13-venv && \
    rm -rf /var/lib/apt/lists/* && \
    python3.13 -m venv /opt/anon15/.venv && \
    /opt/anon15/.venv/bin/python -m pip install --no-cache-dir --upgrade pip

COPY requirements.txt ./
# The package index is reached over the network and the DNS resolver in a
# long build occasionally drops a lookup, so the install is retried rather
# than losing the whole image to a transient failure.
RUN set -eux; \
    attempt=1; \
    until /opt/anon15/.venv/bin/python -m pip install --no-cache-dir \
            --retries 10 --timeout 60 -r requirements.txt; do \
        if [ "$attempt" -ge 5 ]; then \
            echo "pip install failed after ${attempt} attempts" >&2; \
            exit 1; \
        fi; \
        echo "pip attempt ${attempt} failed; retrying in $((attempt * 10))s" >&2; \
        sleep $((attempt * 10)); \
        attempt=$((attempt + 1)); \
    done

# Ollama.  The release assets moved to GitHub and the file extension changed
# with the format, so the URL is assembled from the version and the
# architecture rather than hard coded.
#
# The model is installed before the application source is copied.  The tool
# corpus, the Python environment and the model are the expensive parts of the
# image and they change on their own schedule, while the application source
# changes on every change.  Keeping them apart means that a change to the
# application rebuilds in seconds instead of downloading the model again.
ARG OLLAMA_VERSION=0.11.10
ARG TARGETARCH
RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
        amd64) asset="ollama-linux-amd64.tgz" ;; \
        arm64) asset="ollama-linux-arm64.tgz" ;; \
        *) echo "unsupported architecture: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 5 --retry-delay 5 --retry-all-errors \
        "https://github.com/ollama/ollama/releases/download/v${OLLAMA_VERSION}/${asset}" -o /tmp/ollama.tgz; \
    tar -xzf /tmp/ollama.tgz -C /usr/local; \
    rm -f /tmp/ollama.tgz; \
    ln -sf /usr/local/bin/ollama /usr/bin/ollama; \
    ollama --version

# The application.  It is copied after the parts of the image that are
# expensive to build, so that changing it does not build them again.
COPY app ./app
COPY scripts ./scripts
COPY pytest.ini ./
COPY docker ./docker

# The front end is built in its own stage and copied in as static files.
COPY --from=web /web/out ./web/out

# A non-root operator account.  The container needs elevated privileges for
# raw sockets, so NET_RAW and NET_ADMIN are granted at run time.
RUN useradd --create-home --shell /bin/bash "${KALI_USER}" && \
    mkdir -p /work /data && \
    chown -R "${KALI_USER}:${KALI_USER}" /work /data /opt/anon15/app /opt/anon15/scripts /opt/anon15/web

COPY docker/entrypoint.sh /usr/local/bin/anon15-entrypoint
RUN chmod +x /usr/local/bin/anon15-entrypoint

ENV PATH="/opt/anon15/.venv/bin:/opt/anon15/.local/bin:${PATH}" \
    PYTHONPATH=/opt/anon15 \
    WEB_DIST=/opt/anon15/web/out \
    VNC_WEB_DIR=/usr/share/novnc \
    EVENT_LOG_PATH=/work/console.log

EXPOSE 8000 11434

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

# tini is PID 1 and reaps the orphans the display leaves behind.  The entry
# point replaces itself with the API, so without an init every stopped X
# client would stay in the process table as a zombie.
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/anon15-entrypoint"]
CMD ["serve"]
