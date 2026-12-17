[English](README.md) | [Español](README.es.md)

# Homelab Agents Stack

A self-hosted, security-hardened Docker Compose multi-agent ecosystem for personal operations, personal finance, systems administration, semantic graph memory, and workflow automation.

It combines **three specialized Telegram agents** running on [`NousResearch/hermes-agent`](https://github.com/NousResearch/hermes-agent) and a shared Python core (`core/agentcore`), backed by **Neo4j + Graphiti MCP** temporal knowledge graphs, **Firefly III** financial tracking, **n8n** workflows, **OpenHands**, **Paperclip**, and **network-isolated browser & cyber sandboxes**.

![Architecture Overview](docs/architecture.png)

---

## Architecture

```mermaid
flowchart TB
    User([Owner / Telegram]) -->|Allowlisted DM polling| HermesBots
    Paperclip[Paperclip Control Plane :3100] --> Shim[hermes-shim]
    Shim --> HermesBots

    subgraph AgentsNet["agents_net (172.30.3.0/24)"]
        subgraph HermesBots["Multi-Agent Bots (Hermes + AgentCore)"]
            SEC["Secretary · Marcus<br/>secretary-hermes (:8642)<br/>agents-secretary (:8770)"]
            FIN["Finance · Don Finanzas<br/>finance-hermes<br/>agents-finance (:8771)"]
            SYS["SysAdmin · Kaiman<br/>sysadmin-hermes<br/>agents-sysadmin (:8772)"]
        end

        CORE["core/agentcore<br/>Registry · Memory · Ledger · Peers · /aprobar"]
        CTRL["services/control_api (:8766)<br/>Job queue & /peer/<role> bridge"]
        N8N["n8n Workflows (:5678)"]
        OH["OpenHands (:3002)"]
        GPROXY["agents-graphiti-proxy (:8790)"]
        GMCP["agents-graphiti-mcp (:8000)"]
        NEO4J[("agents-neo4j<br/>Neo4j 5.26")]

        HermesBots <--> CORE
        HermesBots <--> CTRL
        GMCP <--> NEO4J
        GPROXY <--> NEO4J
        HermesBots --> GPROXY
        N8N <--> CTRL
    end

    subgraph FireflyNet["firefly_net (172.30.4.0/24)"]
        FF["Firefly III (:8080)"]
        FFIMP["Firefly Importer (:8081)"]
        FFDB[("MariaDB 10.11")]
        FF --> FFDB
        FFIMP --> FF
    end

    subgraph BrowserNet["browser_net (172.30.0.0/24 · LAN blocked)"]
        BR["agents-browser (172.30.0.10)<br/>Chrome + noVNC (:6080) + CDP (:9222)"]
        CHR["agents-chromium<br/>Selkies (:13001/13002)"]
    end

    subgraph CyberNet["cyber_net / cyber_link (LAN blocked)"]
        CYB["agents-cyber-worker<br/>Read-only · cap_drop ALL · 120s"]
    end

    FIN --> FF
    N8N --> FF
    SEC --> BR
    SYS --> BR
    SYS -.->|Host SSH /aprobar| Host[(Docker Host)]
```

---

## Core Components

### 1. Three Specialized Bots (Hermes + `agentcore`)
Each bot runs in its own container (`uid 1000`, non-root) with dedicated persistent state and an allowlisted Telegram user ID:

| Role | Persona | Hermes Container | AgentCore Container | Responsibilities |
|---|---|---|---|---|
| **Secretary** | Marcus | `secretary-hermes` (`:8642`) | `agents-secretary` (`:8770`) | Daily coordination, books/media management, desktop bridge, browser ops |
| **Finance** | Don Finanzas | `finance-hermes` | `agents-finance` (`:8771`) | Firefly III ledger, bank statement parsing (CSV/XLSX/PDF), matplotlib charts |
| **SysAdmin** | Kaiman | `sysadmin-hermes` | `agents-sysadmin` (`:8772`) | Host SSH (gated by `/aprobar`), container health, service catalog, web snapshots |

- **LLM & Cost Controls**: Uses DeepSeek (`deepseek-flash` / `deepseek-chat` and `deepseek-v4-pro` for `/deep`) with automatic fallback providers (`providers.py`), Groq Whisper STT/TTS (`groq.py`), and a hard global daily spend cap (`DAILY_BUDGET_USD`) tracked in `ledger.jsonl`.
- **Hermes Sync Optimization**: [`services/hermes/Dockerfile`](services/hermes/Dockerfile) installs `hermes-agent` and applies [`patch-sync-back.pl`](services/hermes/patch-sync-back.pl) so remote SSH terminal teardown syncs only `skills/`, `credentials/`, and `cache/` instead of gigabytes of tool directories.

### 2. Shared Core Library (`core/agentcore`)
The shared Python package powering the bots, watchdog, and heartbeat:
- **Tooling & Guardrails** ([`tools.py`](core/agentcore/tools.py), [`toolkit.py`](core/agentcore/toolkit.py)): Unified JSON-schema tool `Registry`, allowlisted host reads (`READ_ROOTS`), credential file blocking, and human-in-the-loop `/aprobar` confirmation ([`ops.py`](core/agentcore/ops.py)) before host SSH execution ([`host.py`](core/agentcore/host.py)).
- **3-Layer Memory** ([`memory.py`](core/agentcore/memory.py), [`docstore.py`](core/agentcore/docstore.py), [`facts.py`](core/agentcore/facts.py)): Short-term JSONL turn history, SQLite FTS5 chunked document search, and permanent markdown facts.
- **Domain Modules**: Bank statement parser ([`statements.py`](core/agentcore/statements.py)), Playwright CDP automation ([`browser.py`](core/agentcore/browser.py)), media/book integrations ([`books.py`](core/agentcore/books.py)), charts ([`charts.py`](core/agentcore/charts.py)), and peer-to-peer routing ([`peers.py`](core/agentcore/peers.py)).

### 3. Control API & Peer Bridge (`services/control_api`)
- [`app.py`](services/control_api/app.py): Lightweight HTTP API (`:8766`) protected by a `Bearer` token (`CONTROL_TOKEN`), managing an asynchronous `/jobs` queue for host/desktop pollers and routing `POST /peer/<role>` requests across bots.
- [`peer_app.py`](services/control_api/peer_app.py): Per-agent internal HTTP `/ask` and `/health` server enabling inter-agent queries (`ask_peer`).

### 4. Isolated Cyber Runner (`services/cyber_runner` + `images/cyber`)
- [`services/cyber_runner/app.py`](services/cyber_runner/app.py) executes sandboxed shell or headless OpenHands tasks inside `agents-cyber-worker` with `read_only: true`, `cap_drop: ALL`, `no-new-privileges`, `pids_limit: 512`, `1G` RAM / `1.0` CPU, resource limits (`RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_FSIZE`), and strict `iptables` egress blocks against LAN and CGNAT subnets.

### 5. Semantic Memory (`graphiti-mcp`)
- **`agents-neo4j`**: Dedicated Neo4j `5.26.0` instance (`bolt://agents-neo4j:7687`) with persistent volumes.
- **`agents-graphiti-mcp`**: Temporal knowledge-graph MCP server (`graphiti-core==0.31.1`) configured via [`config-agents.yaml`](graphiti-mcp/config/config-agents.yaml) to use **Gemini 2.5 Flash** (`GeminiClient`) and **Gemini Embeddings** (`gemini-embedding-001`, 3072 dims).
- **`agents-graphiti-proxy`**: FastAPI HTTP bridge ([`graphiti_proxy.py`](graphiti-mcp/graphiti_proxy.py)) exposing `/health`, `/add`, and `/search` on `:8790` with `Bearer` token auth (`PROXY_TOKEN`).

### 6. Workflow Automation, Coding & Finance
- **n8n** (`:5678`): Workflow engine bridging `agents_net` and `firefly_net`.
- **OpenHands** (`:3002`): Autonomous software engineering sandbox connected to shared workspaces.
- **Paperclip** (`:3100`) + **`paperclip-db`** (PostgreSQL 16) + **`hermes-shim`**: Control plane for agent goals, tasks, budgets, and approvals.
- **Firefly III** (`:8080`) + **`firefly-db`** (MariaDB 10.11) + **`firefly-importer`** (`:8081`): Personal finance ledger with automated PSD2/Enable Banking and statement imports.

### 7. Shared Browsers (`deploy/browser` & `agents-chromium`)
- **`agents-browser`** (`172.30.0.10`): Custom Chrome + Xvfb + noVNC (`:6080`) + Chrome DevTools Protocol (`:9222`) image with a persistent profile for Playwright accessibility snapshots (`browser_snapshot`).
- **`agents-chromium`**: LinuxServer Chromium with Selkies (`:13001/13002`) for interactive remote browser sessions.

### 8. Scheduled Jobs & Firewall (`deploy/`)
- **Systemd Timers** ([`deploy/systemd/`](deploy/systemd)): `agents-watchdog` (5-minute deterministic health checks; LLM invoked only on failure), `agents-heartbeat` (twice-daily server status digest), and `agents-audit` (weekly security audit via [`self-audit.sh`](deploy/audit/self-audit.sh)).
- **Firewall Isolation** ([`cyber-egress.sh`](deploy/iptables/cyber-egress.sh)): Idempotent `DOCKER-USER` rules blocking `browser_net` (`172.30.0.0/24`), `cyber_net` (`172.30.1.0/24`), and sandbox subnets from reaching `192.168.0.0/24`, `100.64.0.0/10`, and `172.16.0.0/12`.

---

## Quick Start

### Prerequisites
- Docker Engine & Docker Compose v2 (`docker compose`)
- Create the external shared network if not already present:
  ```bash
  docker network create docker_app_network
  ```

### Setup & Launch
1. **Clone and configure environment variables:**
   ```bash
   git clone https://github.com/MihaiGabrielLaudoiu/homelab-agents-stack.git
   cd homelab-agents-stack
   cp .env.example .env
   chmod 600 .env
   ```
   Fill in your API keys (`DEEPSEEK_API_KEY`, `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN_*`, `TELEGRAM_ALLOWED_USER_IDS`, database passwords, and internal tokens) in `.env`.

2. **Prepare runtime directories & optional SSH key:**
   ```bash
   mkdir -p data/workspaces data/ssh secrets scripts
   ```
   If using host SSH tools (`secretary-hermes`, `sysadmin-hermes`), place your restricted key at `data/ssh/host_key` and `data/ssh/known_hosts`.

3. **Start the core stack:**
   ```bash
   docker compose up -d
   ```

4. **Enable optional profiles as needed:**
   ```bash
   # AgentCore Python bots (legacy/companion to Hermes)
   docker compose --profile finance --profile sysadmin up -d

   # Isolated cyber sandbox
   docker compose --profile cyber up -d

   # One-shot scheduled checks (watchdog / heartbeat)
   docker compose --profile jobs run --rm --no-deps watchdog
   ```

5. **Apply network isolation rules (recommended on host):**
   ```bash
   sudo bash deploy/iptables/cyber-egress.sh
   ```

---

## Project Structure

```text
homelab-agents-stack/
├── compose.yaml                # Main multi-agent stack & 6 isolated Docker networks
├── compose.override.yaml       # Optional media mounts & hermes-shim overlay
├── .env.example                # Complete documented environment template
├── .gitignore                  # Strict exclusions for .env, data/, keys, backups
├── LICENSE                     # MIT License
├── core/
│   ├── pyproject.toml          # Core dependencies (openai, httpx, playwright, etc.)
│   ├── agentcore/              # Shared library (agents, llm, memory, tools, browsers)
│   └── tests/                  # Unit & integration test suite
├── services/
│   ├── bot/                    # Shared Telegram bot runner (services.bot.main)
│   ├── control_api/            # Job queue API (:8766) & peer HTTP server
│   ├── cyber_runner/           # Sandboxed command & OpenHands runner
│   ├── hermes/                 # Hermes agent Dockerfile & SSH sync patch
│   └── watchdog/               # Watchdog entrypoint
├── graphiti-mcp/               # Graphiti MCP server, proxy (:8790) & Neo4j config
├── deploy/
│   ├── audit/                  # Weekly host/container security audit script
│   ├── browser/                # Chrome + Xvfb + noVNC + CDP Dockerfile & entrypoint
│   ├── chromium/               # CDP helper scripts
│   ├── iptables/               # DOCKER-USER egress isolation rules
│   └── systemd/                # Watchdog, heartbeat, audit & firewall units
├── images/cyber/               # Hardened cyber-worker Dockerfile
└── docs/
    ├── architecture.png        # High-level stack architecture visual
    └── ARQUITECTURA.md         # Detailed technical architecture notes (ES)
```

---

## Credits & Upstream Projects

This stack integrates and builds upon the following open-source projects:
- **[`NousResearch/hermes-agent`](https://github.com/NousResearch/hermes-agent)** — Primary agent runtime powering `secretary-hermes`, `finance-hermes`, and `sysadmin-hermes` (installed at image build time in [`services/hermes/Dockerfile`](services/hermes/Dockerfile)).
- **[`getzep/graphiti`](https://github.com/getzep/graphiti)** — Temporal knowledge graph engine and MCP server (`graphiti-mcp/`).
- **[`firefly-iii/firefly-iii`](https://github.com/firefly-iii/firefly-iii)** — Self-hosted personal finance manager and Data Importer.
- **[`All-Hands-AI/OpenHands`](https://github.com/All-Hands-AI/OpenHands)** — Autonomous software engineering agent runtime.
- **[`n8n-io/n8n`](https://github.com/n8n-io/n8n)** — Fair-code workflow automation platform.
- **[`agencyenterprise/paperclip-ai`](https://github.com/agencyenterprise/paperclip-ai)** — Agent orchestration control plane.
- **[`linuxserver/docker-chromium`](https://github.com/linuxserver/docker-chromium)** — Remote Chromium desktop container.

---

## License

Released under the [MIT License](LICENSE) — Copyright (c) 2026 Mihai Gabriel Laudoiu.
