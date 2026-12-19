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

# -- ollama ---------------------------------------------------------------

FROM base AS ollama

ARG OLLAMA_VERSION=0.5.7
RUN curl -fsSL "https://ollama.com/download/ollama-linux-${OLLAMA_VERSION}.tgz" \
        | tar -xz -C /usr/local && \
    ln -sf /usr/local/bin/ollama /usr/bin/ollama && \
    ollama --version

# -- the platform ---------------------------------------------------------

FROM ollama AS runtime

WORKDIR /opt/anon15

COPY requirements.txt ./
RUN python3 -m pip install --no-cache-dir --break-system-packages -r requirements.txt

COPY app ./app
COPY scripts ./scripts
COPY docker ./docker
COPY pytest.ini ./

RUN chmod +x docker/install-tools.sh && \
    mkdir -p /work /data /opt/anon15/web

# The tool corpus.  This is the long pole of the build; it is cached by
# Docker until the corpus itself changes.
RUN ./docker/install-tools.sh --install

# A non-root operator account.  The container needs elevated privileges for
# raw sockets, so NET_RAW and NET_ADMIN are granted at run time.
RUN useradd --create-home --shell /bin/bash "${KALI_USER}" && \
    mkdir -p /work /data && \
    chown -R "${KALI_USER}:${KALI_USER}" /work /data /opt/anon15

COPY docker/entrypoint.sh /usr/local/bin/anon15-entrypoint
RUN chmod +x /usr/local/bin/anon15-entrypoint

ENV PATH="/opt/anon15/.local/bin:${PATH}" \
    PYTHONPATH=/opt/anon15

EXPOSE 8000 11434

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

ENTRYPOINT ["/usr/local/bin/anon15-entrypoint"]
CMD ["serve"]
