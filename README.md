

<img width="1672" height="941" alt="Anonymous V1 5 Cybersecurity Command Centre" src="https://github.com/user-attachments/assets/f90df106-bc41-46d7-addd-a1719ce0ddcb" />



# Anonymous V1.5

An autonomous offensive-security agent platform. A **Captain** plans the
engagement, five specialists execute it, and every command is recorded.

```
                  ┌──────────────┐
   operator ───▶  │   CAPTAIN    │  plan · dispatch · re-plan
                  └──────┬───────┘
                         │
      ┌──────────┬───────┴───────┬──────────┬──────────┐
      ▼          ▼               ▼          ▼          ▼
   ┌─────┐   ┌───────┐      ┌──────┐   ┌─────┐   ┌───────┐
   │VULN │   │EXPLOIT│      │ PEN  │   │CODING│  │ WEBAPP│
   └─────┘   └───────┘      └──────┘   └─────┘   └───────┘
      └──────────┴───────┬───────┴──────────┴──────────┘
                         ▼
              ┌─────────────────────┐
              │  280+ tool corpus   │  Kali · one container
              │  dedup · blackboard │
              └─────────────────────┘
```

> **Authorization is a record and a badge.** The platform records the scope
> an operator claims, attaches a badge to the work, and gets out of the way.
> There is no scope engine, no refusal path and no confirmation prompt. The
> only refusals that exist are the ones the operator or the model produces.

---

## What it does

| Piece | What it is |
| --- | --- |
| **Hermes loop** | The tool-calling loop that drives every agent: up to 8 rounds, parallel tool calls, and prose coercion so a model that answers with a shell block still gets to run it. |
| **Captain** | Plans the engagement, assigns each step to the specialist that fits it, and re-plans when a step comes back empty. |
| **Five specialists** | `VULN` (enumeration and CVE mapping), `EXPLOIT` (proof of concept), `PEN` (credentials and privilege), `CODING` (scripts and payloads), `WEBAPP` (routes, injection, auth). |
| **Dedup engine** | Normalizes a command, hashes it, and skips an operation that has already run in the same scope - returning the cached result instead. A retry must *mutate* the command. |
| **Executor** | Runs commands in a per-task working directory, streams stdout/stderr line by line, injects non-interactive flags so nothing ever waits on a prompt, and kills the whole process group on cancel. |
| **Tool corpus** | 284 binaries across 15 categories, installed from Kali. `install-tools.sh --verify` asserts at least 160 are present. |
| **PWA** | Terminal-futurist console: live transcript, agent ribbon, collapsible plan, matrix rain. Installable, and shippable as an Android app through a Bubblewrap TWA. |

---

## Quick start

### Docker (recommended)

```bash
git clone https://github.com/OneNessQBAI/AnonymousV1.5.git
cd AnonymousV1.5
docker compose up -d --build
open http://127.0.0.1:8000
```

The image is Kali-based, carries the whole tool corpus and runs Ollama
alongside the API. The first build is slow (it installs 280+ tools); after
that the layer is cached.

### Local development

```bash
make install          # venv + python dependencies
make web-install      # front-end dependencies
make manifest         # rebuild app/tools/manifest.json
make test             # run the test-suite
make serve            # API on :8000
make web-dev          # front end on :3000
```

You need an OpenAI-compatible model endpoint. The default configuration
points at a local Ollama:

```bash
OLLAMA_BASE_URL=http://127.0.0.1:11434/v1
OLLAMA_MODEL=hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M
```

```bash
ollama pull hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M
```

### The tool corpus

```bash
./docker/install-tools.sh --list     # what will be installed
./docker/install-tools.sh --install  # install it
./docker/install-tools.sh --verify   # assert >= 160 binaries
```

The corpus lives in [`app/tools/corpus.txt`](app/tools/corpus.txt) and is
compiled into [`app/tools/manifest.json`](app/tools/manifest.json) by
`scripts/build_manifest.py`. Editing the corpus and rebuilding the manifest
is the supported way to change the tool set; CI fails if the two drift.

---

## Layout

```
app/
  main.py            FastAPI application
  config.py          environment-driven settings
  db.py              SQLModel + SQLite (WAL)
  bus.py             event bus with replayable cursors
  executor.py        subprocess execution and streaming
  security/authz.py  advisory authorization records and badges
  tools/             the tool corpus and the manifest
  orchestrator/
    hermes.py        the tool-calling loop
    captain.py       plan, dispatch, re-plan
    agents.py        the five specialists
    dedup.py         normalization, hashing, per-target locks
  routes/            chat, commands, targets, tasks, events, download
docker/
  Dockerfile         kali-rolling + ollama + the platform
  install-tools.sh   the corpus installer and verifier
  entrypoint.sh      serve / ollama / verify / shell
web/                 the Next.js PWA
tests/               the test-suite
```

---

## The agent loop

Every agent runs the same loop:

1. The model is asked for the next action, with the tool schema attached.
2. Tool calls in a round run **concurrently**, bounded by
   `MAX_PARALLEL_TOOL_CALLS`.
3. A `shell` call is checked against the dedup registry first. A hit
   returns the cached output and tells the agent to vary the command.
4. A surviving command runs in `WORK_ROOT/<task_id>`, streams to the bus,
   and is written to a transcript file next to the task.
5. The loop repeats for at most `MAX_TOOL_ROUNDS` rounds.

Small models answer tool requests with prose. When that happens the prose
is **coerced**: a fenced shell block or a leading command line is turned
back into a tool call and executed, so the model still drives the tools
instead of describing them.

### Deduplication

```
nmap -sV 10.0.0.1 -o /tmp/a.txt
nmap -sV 10.0.0.1 -o /tmp/b.txt   →  same operation
```

The normalizer collapses whitespace, sorts order-insensitive flag
clusters, and replaces volatile values (output paths, timestamps) with
placeholders. The result is hashed with the target scope. The same command
against a different target is a different operation.

### Per-target locks

Agents that reach for the same `host:port` serialize on a lock keyed by
scope, so two specialists cannot run conflicting tools against one host at
the same time.

---

## The API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness probe |
| `GET` | `/api/status` | Model, tool count, roster, counters |
| `GET` | `/api/agents` | The Captain and the five specialists |
| `GET` | `/api/tools` | The tool manifest |
| `GET` | `/api/tools/categories` | Tool counts per category |
| `POST` | `/api/chat` | Start an engagement |
| `GET` | `/api/tasks` · `/api/tasks/{id}` | Task state, plan and transcript |
| `GET` | `/api/tasks/{id}/logs` | The agent transcript on its own |
| `POST` | `/api/commands` | Run a command directly |
| `GET` | `/api/commands` | Command history |
| `GET` | `/api/commands/operations` | The dedup registry |
| `POST` | `/api/commands/{id}/cancel` | Cancel a running command |
| `GET`/`POST`/`DELETE` | `/api/targets` | The target registry |
| `WS` | `/api/events?cursor=N` | The live event stream |
| `GET` | `/api/events/recent` | Buffered events |
| `GET` | `/download/apk` | The TWA build |
| `GET` | `/.well-known/assetlinks.json` | Digital Asset Links |

The event stream is replayable: a client reconnects with the last sequence
number it saw and receives everything it missed before the live feed
resumes.

---

## The PWA

```bash
make icons       # regenerate the PWA icons
make web-build   # build web/out
```

The FastAPI process serves the bundle when `web/out` exists, so the console
and the API share an origin - which is what the TWA and the service worker
both want.

**Android.** The PWA is wrapped as an app with Bubblewrap:

```bash
export ASSETLINKS_ORIGIN=https://your-host
export ANDROID_SHA256=<the signing certificate fingerprint>
make apk
```

The APK lands in `artifacts/AnonymousV1.5.apk` and is served at
`/download/apk`. The asset links are generated from the same values, so
the app and the site agree.

---

## Configuration

Everything is environment driven; see [`.env.example`](.env.example).

| Variable | Default | Meaning |
| --- | --- | --- |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434/v1` | OpenAI-compatible endpoint |
| `OLLAMA_MODEL` | `hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M` | The model |
| `MAX_TOOL_ROUNDS` | `8` | Rounds per agent |
| `MAX_PARALLEL_TOOL_CALLS` | `4` | Concurrent tool calls in a round |
| `MAX_PARALLEL_AGENTS` | `3` | Concurrent specialists |
| `WORK_ROOT` | `data/work` | Where task directories live |
| `DB_PATH` | `data/anonymous_v15.db` | The SQLite database |
| `COMMAND_TIMEOUT` | `3600` | Ceiling on a single command, in seconds |
| `CORPUS_MIN_TOOLS` | `160` | The minimum the verifier accepts |

---

## Deployment

**Docker.** `docker compose up -d --build`.

**Render.** [`render.yaml`](render.yaml) describes a Docker-backed web
service with a persistent disk at `/data`. The container needs raw socket
privileges, so use the Docker runtime rather than the native Python one.

**CI.** [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the
backend tests, type-checks and builds the front end, then builds the
container and asserts the tool corpus is complete. The manifest is checked
against the corpus so the two cannot drift.

---

## Testing

```bash
make test
```

The suite covers the deduplication normalizer and registry, the event bus
and its replay, the executor (streaming, timeouts, injection, process
groups), the Hermes loop (tool dispatch, prose coercion, dedup skipping),
the Captain (planning, fallback, reassignment) and the HTTP API.

---

## A note on scope

This platform executes offensive tooling against whatever target an
operator gives it. It is built for engagements you are authorized to run.
The authorization model here is deliberately advisory: the platform records
what it was told to do and does not second-guess it. Use it accordingly.
