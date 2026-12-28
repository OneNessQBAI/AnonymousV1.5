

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
| **Mission salvo** | The default engine. The Captain fixes the shape of the engagement and the specialists fire a deterministic, target-scoped corpus of **1000 commands** (`MISSION_COMMAND_BUDGET`). Every command and every line of its output is streamed to the console as it runs. |
| **Hermes loop** | The model-driven tool-calling loop, kept for experiments (`MISSION_MODE=hermes`): parallel tool calls and prose coercion so a model that answers with a shell block still gets to run it. |
| **Captain** | Plans the engagement, assigns each step to the specialist that fits it, narrates while the mission runs, and answers the operator from mission state. |
| **Five specialists** | `VULN` (enumeration and CVE mapping), `EXPLOIT` (proof of concept), `PEN` (credentials and privilege), `CODING` (scripts and payloads), `WEBAPP` (routes, injection, auth). |
| **Dedup engine** | Normalizes a command, hashes it, and skips an operation that has already run in the same scope - returning the cached result instead. A retry must *mutate* the command. |
| **Executor** | Runs commands in a per-task working directory, streams stdout/stderr line by line, injects non-interactive flags so nothing ever waits on a prompt, and kills the whole process group on cancel. |
| **Tool corpus** | 284 binaries across 15 categories, installed from Kali. `install-tools.sh --verify` asserts at least 160 are present. |
| **VM screen** | Xvfb + x11vnc inside the container, noVNC served at `/vnc` and proxied over the platform's own websocket. A terminal tails the mission's console log, so the same commands appear inside a real Kali session. |
| **PWA** | Terminal-futurist console: live transcript, agent ribbon, collapsible plan, VM screen and matrix rain. Installable from the browser. |

---

## Missions

A mission is a sweep, not a conversation. With `MISSION_MODE=salvo` (the
default) the Captain decides *what* to establish and the specialists fire the
whole corpus:

- The command list is **built from the engagement scope**, so every command
  names the target. It does not depend on the model and cannot come back
  short.
- The default budget is `MISSION_COMMAND_BUDGET=1000`. The salvo is drawn
  round-robin across `VULN`, `EXPLOIT`, `PEN`, `CODING` and `WEBAPP`, so every
  specialist has real work and the early evidence covers every phase.
- Commands run on `SALVO_CONCURRENCY` lanes, each bounded by
  `SALVO_COMMAND_TIMEOUT`; the whole mission is bounded by
  `SALVO_TIME_BUDGET`. A wedged request costs one slot for a few seconds
  instead of freezing the mission.
- `command.start`, `command.output` and `command.end` events stream to the
  console, and the same lines are mirrored to `EVENT_LOG_PATH` for the VM's
  terminal. `EVENT_HISTORY` is large enough that a reload replays the whole
  engagement.
- `GET /api/tasks/{id}/transcript` returns the record: every command with the
  tail of its recorded output, for a page that reloaded or an operator who
  wants the transcript without a websocket.

`MISSION_MODE=hermes` keeps the older model-driven tool loop described under
[The agent loop](#the-agent-loop), for experiments with a larger model.

---

## Quick start

### One command

The installer provisions everything the platform needs - Docker, Python,
Ollama and the model - builds the image and launches it:

```bash
git clone https://github.com/OneNessQBAI/AnonymousV1.5.git
cd AnonymousV1.5

./scripts/install.sh            # Linux and macOS
```

```powershell
git clone https://github.com/OneNessQBAI/AnonymousV1.5.git
cd AnonymousV1.5
.\scripts\install.ps1            # Windows
```

Either script is idempotent: whatever is already installed is left alone.
It ends by opening the console at <http://127.0.0.1:8000>.

| Flag | Effect |
| --- | --- |
| `--skip-image` / `-SkipImage` | Use the image that is already built |
| `--no-browser` / `-NoBrowser` | Do not open a browser |
| `--skip-model` / `-SkipModel` | Do not download the model |

### Docker (recommended)

```bash
docker compose up -d --build
open http://127.0.0.1:8000
```

The image is Kali-based, carries the whole tool corpus, builds the PWA and
runs Ollama alongside the API. The first build is slow (it installs 280+
tools); after that the layer is cached.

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
    hermes.py        the tool-calling loop (MISSION_MODE=hermes)
    salvo.py         the mission corpus, runner and finding rules
    captain.py       plan, dispatch, re-plan
    agents.py        the five specialists
    dedup.py         normalization, hashing, per-target locks
  routes/            chat, commands, targets, tasks, events, vnc
docker/
  Dockerfile         kali-rolling + ollama + noVNC + the platform
  install-tools.sh   the corpus installer and verifier
  entrypoint.sh      serve / ollama / verify / shell, and the VM display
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
| `GET` | `/api/tasks/{id}/transcript` | Every command with the tail of its output |
| `POST` | `/api/commands` | Run a command directly |
| `GET` | `/api/commands` | Command history |
| `GET` | `/api/commands/operations` | The dedup registry |
| `POST` | `/api/commands/{id}/cancel` | Cancel a running command |
| `GET`/`POST`/`DELETE` | `/api/targets` | The target registry |
| `WS` | `/api/events?cursor=N` | The live event stream |
| `GET` | `/api/events/recent` | Buffered events |
| `GET` | `/api/vnc` | VM screen availability |
| `WS` | `/api/vnc/ws` | The noVNC websocket proxy |
| `GET` | `/vnc/vnc.html` | The noVNC viewer |

The event stream is replayable: a client reconnects with the last sequence
number it saw and receives everything it missed before the live feed
resumes.

---

## The PWA

```bash
make icons       # regenerate the PWA icons
make web-build   # build web/out
```

The side panel has two tabs: the plan and the **VM screen**. The VM tab
embeds noVNC's viewer and connects to `/api/vnc/ws`; the container's `xterm`
tails `EVENT_LOG_PATH`, so the commands streaming into the transcript also
appear in the Kali session. The transcript appends in animation-frame batches
and uses `content-visibility` for old lines, so a thousand-command mission
stays scrollable.

The FastAPI process serves the bundle when `web/out` exists, so the console
and the API share an origin - which is what the service worker wants. The
console is installable from the browser: it is a standard PWA with a
manifest, icons and a service worker, and the browser offers the install
prompt once the page has settled.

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
| `MISSION_MODE` | `salvo` | `salvo` fires the command corpus; `hermes` uses the model loop |
| `MISSION_COMMAND_BUDGET` | `1000` | Commands one mission fires |
| `SALVO_CONCURRENCY` | `8` | Concurrent mission commands |
| `SALVO_COMMAND_TIMEOUT` | `20` | Ceiling on one mission command, in seconds |
| `SALVO_TIME_BUDGET` | `1800` | Ceiling on the whole mission, in seconds |
| `EVENT_HISTORY` | `50000` | Events kept so a reload can replay the mission |
| `EVENT_LOG_PATH` | `<WORK_ROOT>/console.log` | Console mirror tailed by the VM |
| `VNC_ENABLED` | `1` | Serve noVNC and start the display |
| `VNC_PORT` | `5900` | x11vnc port, bound to loopback |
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
the salvo (scope parsing, an exact and unique 1000-command budget, finding
rules, the concurrent runner and the Captain's mission), the Captain
(planning, fallback, reassignment) and the HTTP API, including the transcript
and VM-screen endpoints.

---

## A note on scope

This platform executes offensive tooling against whatever target an
operator gives it. It is built for engagements you are authorized to run.
The authorization model here is deliberately advisory: the platform records
what it was told to do and does not second-guess it. Use it accordingly.
