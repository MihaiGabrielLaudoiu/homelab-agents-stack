# Homelab Agents Stack

[English](README.md) | [Español](README.es.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED.svg)](https://docker.com)
[![Hermes](https://img.shields.io/badge/Hermes-Agent%20Runtime-6E40C9.svg)](https://github.com/NousResearch/hermes-agent)
[![Graphiti](https://img.shields.io/badge/Graphiti-Temporal%20Knowledge%20Graph-00D4AA.svg)](https://github.com/getzep/graphiti)
[![Firefly III](https://img.shields.io/badge/Firefly%20III-Finance-FF6B35.svg)](https://firefly-iii.org)
[![n8n](https://img.shields.io/badge/n8n-Workflow%20Automation-EA4B71.svg)](https://n8n.io)
[![OpenHands](https://img.shields.io/badge/OpenHands-Autonomous%20SWE-1A1A2E.svg)](https://github.com/All-Hands-AI/OpenHands)

**Self-hosted multi-agent Docker Compose stack** — Production-ready infrastructure for running AI agents, workflow automation, knowledge graphs, and cyber sandboxes on a home lab server.

---

## 🎯 What is this?

A complete **Docker Compose stack** that runs on a single home lab server (Ubuntu 24.04) providing:

- **3× Hermes Agents** — `sysadmin-hermes`, `finance-hermes`, `secretary-hermes` (NousResearch/hermes-agent)
- **Graphiti MCP + Neo4j** — Temporal knowledge graph with MCP server at `:8790` (Tailscale) and HTTP at `:8000`
- **Firefly III** — Personal finance manager + Data Importer (MariaDB backend)
- **n8n** — Fair-code workflow automation at `:5678` (localhost)
- **OpenHands** — Autonomous software engineering agent (via cyber runner)
- **Paperclip AI** — Agent orchestration control plane at `:3100`
- **Isolated Chromium/Browser** — Remote desktop + CDP at `:6080`/`:9222` and `:13001`/`:13002`
- **Control API** — Job queue & peer HTTP server at `:8766`
- **Watchdog & Heartbeat** — Systemd-managed health monitoring
- **Security** — DOCKER-USER iptables egress isolation, non-root containers, read-only mounts

---

## 🏗 Architecture

```mermaid
flowchart TB
    subgraph Internet["🌐 Internet / Tailscale"]
        TS["Tailscale Mesh VPN\nAccess to :8790 (Graphiti MCP)"]
    end

    subgraph LAN["🏠 Local Network"]
        SSH["SSH Access\nPort 22"]
        PORTS["Localhost-only ports:\n:3010 SysPortal\n:3081 Portfolio\n:8095 LifeOS\n:8080 Firefly III\n:5678 n8n\n:8766 Control API\n:8642 Secretary Hermes"]
    end

    subgraph Stack["🐳 Docker Compose Stack (agents_agents_net)"]
        subgraph Agents["🤖 Hermes Agents"]
            SYS["sysadmin-hermes\nSystem monitoring\nAuto-restart unhealthy"]
            FIN["finance-hermes\nFinance automation\nFirefly III integration"]
            SEC["secretary-hermes\nTelegram bot\nTask management\n:8642"]
        end

        subgraph Knowledge["🧠 Knowledge Graph"]
            GMCP["graphiti-mcp\nMCP Server :8000"]
            GPROXY["agents-graphiti-proxy\nMCP HTTP :8790 (Tailscale)"]
            NEO4J[("agents-neo4j\nNeo4j 5.26\nbolt://:7687")]
        end

        subgraph Finance["💰 Finance"]
            FF["firefly\nFirefly III :8080/:8443"]
            FFI["firefly-importer\nData Importer :8443/:9000"]
            FDB[("firefly-db\nMariaDB 10.11")]
        end

        subgraph Automation["⚙️ Automation"]
            N8N["n8n\nWorkflows :5678"]
            CTRL["control-api\nJob Queue :8766"]
            OH["OpenHands\nvia cyber-runner"]
        end

        subgraph Orchestration["🎛 Orchestration"]
            PC["paperclip\nControl Plane :3100"]
            PCDB[("paperclip-db\nPostgreSQL")]
        end

        subgraph Sandbox["🔒 Cyber Sandboxes"]
            CHROM["agents-chromium\nCDP :13001/:13002"]
            BROW["agents-browser\nnoVNC :6080 + CDP :9222"]
            CYBER["cyber-worker\nHardened container"]
        end

        subgraph Security["🛡 Security"]
            IPT["iptables\nDOCKER-USER egress rules"]
            SYSTEMD["systemd units\nwatchdog, heartbeat, audit"]
        end
    end

    TS --> GPROXY
    SSH --> Stack
    PORTS --> Stack
    Agents --> CTRL
    Knowledge --> NEO4J
    Finance --> FDB
    Automation --> CTRL
    Orchestration --> PCDB
    Sandbox --> CYBER
    Security --> Stack
```

---

## 📦 Services Overview

| Service | Container | Port(s) | Purpose |
|---------|-----------|---------|---------|
| **sysadmin-hermes** | `agents-hermes:latest` | — | System monitoring, auto-restart, alerts |
| **finance-hermes** | `agents-hermes:latest` | — | Finance automation, Firefly III sync |
| **secretary-hermes** | `agents-hermes:latest` | `127.0.0.1:8642` | Telegram bot, task management |
| **agents-graphiti-mcp** | `graphiti-mcp:latest` | `8000` | Graphiti MCP server (internal) |
| **agents-graphiti-proxy** | `agents-graphiti-proxy` | `8790` (Tailscale) | MCP HTTP proxy for remote access |
| **agents-neo4j** | `neo4j:5.26` | `7687` (bolt) | Temporal knowledge graph DB |
| **firefly** | `fireflyiii/core:latest` | `127.0.0.1:8080/8443` | Personal finance manager |
| **firefly-importer** | `fireflyiii/data-importer:latest` | `8443/9000` | Bank statement importer |
| **firefly-db** | `mariadb:10.11` | `3306` | Firefly III database |
| **agents-n8n** | `n8n:latest` | `127.0.0.1:5678` | Workflow automation |
| **agents-control-api** | `agents-control-api:latest` | `8766` | Job queue & peer HTTP |
| **paperclip** | `paperclip-ai:latest` | `3100` | Agent orchestration control plane |
| **paperclip-db** | `postgres:16` | `5432` | Paperclip database |
| **agents-chromium** | `linuxserver/chromium:latest` | `127.0.0.1:13001/13002` | Remote Chromium + CDP |
| **agents-browser** | `browser:custom` | `127.0.0.1:6080/9222` | noVNC + Chrome CDP |
| **cyber-worker** | `cyber:hardened` | — | Hardened sandbox runner |

---

## 🗂 Repository Structure

```
homelab-agents-stack/
├── compose.yaml                 # Main Docker Compose (22KB)
├── compose.override.yaml        # Local overrides (ports, env)
├── .env.example                 # All required env vars (3.2KB)
├── .dockerignore / .gitignore
├── LICENSE                      # MIT License
├── README.md                    # This file (EN)
├── README.es.md                 # Spanish version
├── core/                        # Shared Python package (agentcore)
│   ├── pyproject.toml
│   ├── agentcore/               # Agents, LLM, memory, tools, browsers
│   └── tests/
├── services/
│   ├── bot/                     # Telegram bot runner
│   ├── control_api/             # Job queue API (:8766)
│   ├── cyber_runner/            # Sandboxed cmd & OpenHands runner
│   ├── hermes/                  # Hermes Dockerfile + SSH sync patch
│   └── watchdog/                # Watchdog entrypoint
├── graphiti-mcp/                # Graphiti MCP server, proxy, Neo4j config
├── deploy/
│   ├── audit/                   # Weekly security audit script
│   ├── browser/                 # Chrome + Xvfb + noVNC + CDP
│   ├── chromium/                # CDP helper scripts
│   ├── iptables/                # DOCKER-USER egress isolation
│   └── systemd/                 # Watchdog, heartbeat, audit, firewall units
├── images/cyber/                # Hardened cyber-worker Dockerfile
└── docs/
    ├── architecture.png         # High-level stack visual (398KB)
    └── ARQUITECTURA.md          # Detailed technical notes (ES)
    └── screenshots/
        └── homelab-agents-dashboard.png  # Graphiti MCP health endpoint
```

---

## 🚀 Quick Start

### Prerequisites

- Ubuntu 24.04+ (or compatible) with Docker 24+ and Docker Compose v2
- Tailscale (for Graphiti MCP remote access via `:8790`)
- 16GB+ RAM recommended (multiple agents + Neo4j + MariaDB + PostgreSQL)

### 1. Clone & Configure

```bash
git clone https://github.com/MihaiGabrielLaudoiu/homelab-agents-stack.git
cd homelab-agents-stack
cp .env.example .env
# Edit .env with all required secrets (see .env.example)
```

### 2. Required Environment Variables

Key variables (see `.env.example` for complete list):

```bash
# Hermes Agents
HERMES_GITHUB_TOKEN=ghp_xxx                    # For hermes-agent updates
HERMES_CONFIG_REPO=git@github.com:.../config   # Agent config repo (SSH)

# Graphiti + Neo4j
NEO4J_PASSWORD=your-secure-password
GRAPHITI_API_KEY=your-api-key
OD_API_TOKEN=your-open-design-token            # For proxy auth

# Firefly III
FIREFLY_APP_KEY=base64:xxx
FIREFLY_DB_PASSWORD=xxx
FIREFLY_API_TOKEN=xxx
MARIADB_ROOT_PASSWORD=xxx

# n8n
N8N_ENCRYPTION_KEY=xxx
N8N_USER_MANAGEMENT_JWT_SECRET=xxx

# Paperclip
PAPERCLIP_DB_PASSWORD=xxx
PAPERCLIP_SECRET_KEY=xxx

# Control API
CONTROL_API_TOKEN=xxx

# Security
TZ=Europe/Madrid
```

### 3. Deploy

```bash
# Build custom images (Hermes, browser, cyber-worker)
docker compose build

# Start all services
docker compose up -d

# Verify
docker compose ps
docker compose logs -f sysadmin-hermes
```

### 4. Access Points

| Service | URL | Notes |
|---------|-----|-------|
| Graphiti MCP (remote) | `http://<tailscale-ip>:8790` | Via Tailscale, Bearer token auth |
| Graphiti MCP (local) | `http://localhost:8000` | Internal only |
| Firefly III | `http://localhost:8080` | Localhost only |
| n8n | `http://localhost:5678` | Localhost only |
| Secretary Hermes | `http://localhost:8642` | Localhost only |
| Paperclip | `http://localhost:3100` | Localhost only |
| Control API | `http://localhost:8766` | Localhost only |
| Chromium noVNC | `http://localhost:6080` | Remote desktop |
| Chromium CDP | `http://localhost:9222` | DevTools Protocol |

---

## 🔒 Security Hardening

- **Network isolation** — Custom bridge `agents_agents_net`, no external exposure except Tailscale `:8790`
- **Egress control** — `DOCKER-USER` iptables rules in `deploy/iptables/` restrict outbound traffic
- **Non-root containers** — All services run as dedicated users (`www-data`, `node`, `n8n`, etc.)
- **Read-only mounts** — Config files and binaries mounted `:ro` where possible
- **Secret management** — All secrets in `.env` (gitignored), never in images or compose
- **Health checks** — Every service has `healthcheck` for orchestration reliability
- **Systemd integration** — Watchdog, heartbeat, audit, firewall as systemd units (`deploy/systemd/`)
- **Weekly audit** — Automated security audit script in `deploy/audit/`

---

## 🖼 Screenshots

| Graphiti MCP Health Endpoint |
|:----------------------------:|
| ![Homelab Agents Dashboard](docs/screenshots/homelab-agents-dashboard.png) |

> Captured at 1440×900 from live server (Graphiti MCP HTTP proxy at `:8790` via Docker network). See `docs/screenshots/` for full-size PNG.

---

## 📁 Key Configuration Files

| File | Purpose |
|------|---------|
| `compose.yaml` | Main stack definition (all services, networks, volumes) |
| `compose.override.yaml` | Local port mappings, resource limits |
| `.env.example` | Template for all required secrets |
| `services/hermes/Dockerfile` | Hermes agent build (installs hermes-agent from GitHub) |
| `graphiti-mcp/server.py` | MCP server with proxy auth |
| `deploy/iptables/` | DOCKER-USER egress rules |
| `deploy/systemd/` | Systemd units for watchdog, heartbeat, audit |

---

## 🔧 Maintenance

```bash
# View logs
docker compose logs -f sysadmin-hermes

# Restart single service
docker compose restart finance-hermes

# Update Hermes agent images
docker compose build --no-cache hermes
docker compose up -d hermes

# Backup Neo4j
docker exec agents-neo4j neo4j-admin database dump neo4j --to-path=/backups

# Backup Firefly III
docker exec firefly-db mariadb-dump -u root -p firefly > firefly_backup.sql

# Weekly audit
./deploy/audit/security-audit.sh
```

---

## 📚 Documentation

- [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md) — Detailed technical architecture (Spanish)
- [`docs/architecture.png`](docs/architecture.png) — High-level visual diagram
- [`core/agentcore/`](core/agentcore/) — Shared Python library docs
- `.env.example` — Complete environment variable reference

---

## 🙏 Credits & Upstream Projects

This stack integrates and builds upon:

- **[NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)** — Primary agent runtime
- **[getzep/graphiti](https://github.com/getzep/graphiti)** — Temporal knowledge graph + MCP
- **[firefly-iii/firefly-iii](https://github.com/firefly-iii/firefly-iii)** — Personal finance manager
- **[All-Hands-AI/OpenHands](https://github.com/All-Hands-AI/OpenHands)** — Autonomous SWE agent
- **[n8n-io/n8n](https://github.com/n8n-io/n8n)** — Workflow automation
- **[agencyenterprise/paperclip-ai](https://github.com/agencyenterprise/paperclip-ai)** — Agent orchestration
- **[linuxserver/docker-chromium](https://github.com/linuxserver/docker-chromium)** — Remote Chromium

---

## 📄 License

**MIT License** — Copyright (c) 2026 Mihai Gabriel Laudoiu.

See [LICENSE](LICENSE) for full text. Individual upstream projects retain their own licenses.

---

## 👤 Contact

Mihai Gabriel Laudoiu — mihai@laudoiu.com

---

## 📅 Origin

- **Server:** 192.168.0.250 (home lab Ubuntu 24.04)
- **Started:** November 2026
- **Network:** Custom bridge `agents_agents_net` + Tailscale mesh
- **Status:** Running in production (15+ containers)

---

## Selector

[English](README.md) | [Español](README.es.md)
