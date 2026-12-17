[English](README.md) | [Español](README.es.md)

# Homelab Agents Stack

Ecosistema multi-agente autoalojado y endurecido con Docker Compose para operaciones personales, finanzas personales, administración de sistemas, memoria semántica en grafo y automatización de flujos.

Combina **tres agentes especializados en Telegram** sobre [`NousResearch/hermes-agent`](https://github.com/NousResearch/hermes-agent) y un núcleo compartido en Python (`core/agentcore`), respaldados por grafos de conocimiento temporal con **Neo4j + Graphiti MCP**, contabilidad con **Firefly III**, flujos **n8n**, **OpenHands**, **Paperclip** y **sandboxes aislados de navegador y ciberseguridad**.

![Vista general de la arquitectura](docs/architecture.png)

---

## Arquitectura

```mermaid
flowchart TB
    User([Propietario / Telegram]) -->|Polling DM con lista blanca| HermesBots
    Paperclip[Paperclip Control Plane :3100] --> Shim[hermes-shim]
    Shim --> HermesBots

    subgraph AgentsNet["agents_net (172.30.3.0/24)"]
        subgraph HermesBots["Bots Multi-Agente (Hermes + AgentCore)"]
            SEC["Secretario · Marcus<br/>secretary-hermes (:8642)<br/>agents-secretary (:8770)"]
            FIN["Finanzas · Don Finanzas<br/>finance-hermes<br/>agents-finance (:8771)"]
            SYS["SysAdmin · Kaiman<br/>sysadmin-hermes<br/>agents-sysadmin (:8772)"]
        end

        CORE["core/agentcore<br/>Registry · Memoria · Ledger · Peers · /aprobar"]
        CTRL["services/control_api (:8766)<br/>Cola de trabajos y puente /peer/<rol>"]
        N8N["Flujos n8n (:5678)"]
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

    subgraph BrowserNet["browser_net (172.30.0.0/24 · sin acceso LAN)"]
        BR["agents-browser (172.30.0.10)<br/>Chrome + noVNC (:6080) + CDP (:9222)"]
        CHR["agents-chromium<br/>Selkies (:13001/13002)"]
    end

    subgraph CyberNet["cyber_net / cyber_link (sin acceso LAN)"]
        CYB["agents-cyber-worker<br/>Solo lectura · cap_drop ALL · 120s"]
    end

    FIN --> FF
    N8N --> FF
    SEC --> BR
    SYS --> BR
    SYS -.->|SSH al host /aprobar| Host[(Host Docker)]
```

---

## Componentes principales

### 1. Tres bots especializados (Hermes + `agentcore`)
Cada bot se ejecuta en su propio contenedor (`uid 1000`, sin privilegios de root) con estado persistente propio y control de acceso estricto por ID de Telegram:

| Rol | Personalidad | Contenedor Hermes | Contenedor AgentCore | Responsabilidades |
|---|---|---|---|---|
| **Secretary** | Marcus | `secretary-hermes` (`:8642`) | `agents-secretary` (`:8770`) | Coordinación diaria, biblioteca y descargas, escritorio, operaciones de navegador |
| **Finance** | Don Finanzas | `finance-hermes` | `agents-finance` (`:8771`) | Contabilidad en Firefly III, parser de extractos (CSV/XLSX/PDF), gráficos matplotlib |
| **SysAdmin** | Kaiman | `sysadmin-hermes` | `agents-sysadmin` (`:8772`) | SSH al host (bajo `/aprobar`), salud de contenedores, catálogo de servicios, snapshots web |

- **LLM y control de gasto**: Utiliza DeepSeek (`deepseek-flash` / `deepseek-chat` y `deepseek-v4-pro` para `/deep`) con proveedores de respaldo automáticos (`providers.py`), transcripción/voz con Groq Whisper (`groq.py`) y un tope diario global de gasto (`DAILY_BUDGET_USD`) registrado en `ledger.jsonl`.
- **Optimización de sincronización Hermes**: [`services/hermes/Dockerfile`](services/hermes/Dockerfile) instala `hermes-agent` y aplica [`patch-sync-back.pl`](services/hermes/patch-sync-back.pl) para que el cierre de la herramienta de terminal por SSH sincronice solo `skills/`, `credentials/` y `cache/` en lugar de gigabytes de herramientas.

### 2. Librería compartida (`core/agentcore`)
Paquete Python común que da soporte a los bots, al watchdog y al heartbeat:
- **Herramientas y seguridad** ([`tools.py`](core/agentcore/tools.py), [`toolkit.py`](core/agentcore/toolkit.py)): `Registry` unificado con esquemas JSON, lista blanca de lectura en el host (`READ_ROOTS`), bloqueo de ficheros de credenciales y puerta humana `/aprobar` ([`ops.py`](core/agentcore/ops.py)) antes de ejecutar comandos por SSH ([`host.py`](core/agentcore/host.py)).
- **Memoria en 3 capas** ([`memory.py`](core/agentcore/memory.py), [`docstore.py`](core/agentcore/docstore.py), [`facts.py`](core/agentcore/facts.py)): Historial reciente en JSONL, búsqueda por texto completo con SQLite FTS5 para documentos largos y hechos permanentes en Markdown.
- **Módulos de dominio**: Parser determinista de extractos bancarios ([`statements.py`](core/agentcore/statements.py)), automatización Playwright sobre CDP ([`browser.py`](core/agentcore/browser.py)), gestión de libros y descargas ([`books.py`](core/agentcore/books.py)), gráficos ([`charts.py`](core/agentcore/charts.py)) y comunicación entre agentes ([`peers.py`](core/agentcore/peers.py)).

### 3. Control API y puente entre agentes (`services/control_api`)
- [`app.py`](services/control_api/app.py): API HTTP ligera (`:8766`) protegida con token `Bearer` (`CONTROL_TOKEN`) que gestiona la cola asíncrona `/jobs` para pollers del host/escritorio y enruta peticiones `POST /peer/<rol>` entre bots.
- [`peer_app.py`](services/control_api/peer_app.py): Servidor HTTP interno `/ask` y `/health` por cada agente para consultas directas (`ask_peer`).

### 4. Cyber Runner aislado (`services/cyber_runner` + `images/cyber`)
- [`services/cyber_runner/app.py`](services/cyber_runner/app.py) ejecuta comandos de shell o tareas OpenHands en modo headless dentro de `agents-cyber-worker` con sistema de archivos raíz de solo lectura (`read_only: true`), `cap_drop: ALL`, `no-new-privileges`, `pids_limit: 512`, `1 GB` RAM / `1.0` CPU, límites de recursos (`RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_FSIZE`) y reglas `iptables` que bloquean la salida hacia la LAN y subredes CGNAT.

### 5. Memoria semántica (`graphiti-mcp`)
- **`agents-neo4j`**: Instancia dedicada de Neo4j `5.26.0` (`bolt://agents-neo4j:7687`) con volúmenes persistentes.
- **`agents-graphiti-mcp`**: Servidor MCP de grafo temporal (`graphiti-core==0.31.1`) configurado en [`config-agents.yaml`](graphiti-mcp/config/config-agents.yaml) con **Gemini 2.5 Flash** (`GeminiClient`) y **Gemini Embeddings** (`gemini-embedding-001`, 3072 dimensiones).
- **`agents-graphiti-proxy`**: Puente HTTP FastAPI ([`graphiti_proxy.py`](graphiti-mcp/graphiti_proxy.py)) que expone `/health`, `/add` y `/search` en `:8790` protegido por `Bearer` (`PROXY_TOKEN`).

### 6. Automatización de flujos, código y finanzas
- **n8n** (`:5678`): Motor de flujos conectado a `agents_net` y `firefly_net`.
- **OpenHands** (`:3002`): Sandbox autónomo de programación conectado al volumen compartido `/workspaces`.
- **Paperclip** (`:3100`) + **`paperclip-db`** (PostgreSQL 16) + **`hermes-shim`**: Plano de control para objetivos, tareas, presupuestos y aprobaciones.
- **Firefly III** (`:8080`) + **`firefly-db`** (MariaDB 10.11) + **`firefly-importer`** (`:8081`): Gestor de finanzas personales con importación bancaria PSD2/Enable Banking y CSV.

### 7. Navegadores compartidos (`deploy/browser` y `agents-chromium`)
- **`agents-browser`** (`172.30.0.10`): Imagen personalizada de Chrome + Xvfb + noVNC (`:6080`) + Chrome DevTools Protocol (`:9222`) con perfil persistente para snapshots de accesibilidad mediante Playwright (`browser_snapshot`).
- **`agents-chromium`**: Contenedor LinuxServer Chromium con Selkies (`:13001/13002`) para sesiones visuales remotas.

### 8. Tareas programadas y firewall (`deploy/`)
- **Timers systemd** ([`deploy/systemd/`](deploy/systemd)): `agents-watchdog` (chequeo determinista cada 5 min; solo invoca LLM ante fallos), `agents-heartbeat` (parte de estado 2 veces al día) y `agents-audit` (auditoría semanal de seguridad con [`self-audit.sh`](deploy/audit/self-audit.sh)).
- **Aislamiento de red** ([`cyber-egress.sh`](deploy/iptables/cyber-egress.sh)): Reglas idempotentes en `DOCKER-USER` que bloquean el tráfico desde `browser_net` (`172.30.0.0/24`), `cyber_net` (`172.30.1.0/24`) y subredes sandbox hacia `192.168.0.0/24`, `100.64.0.0/10` y `172.16.0.0/12`.

---

## Arranque rápido (Quick Start)

### Requisitos previos
- Docker Engine y Docker Compose v2 (`docker compose`)
- Crear la red externa compartida si aún no existe:
  ```bash
  docker network create docker_app_network
  ```

### Instalación y despliegue
1. **Clonar el repositorio y configurar variables de entorno:**
   ```bash
   git clone https://github.com/MihaiGabrielLaudoiu/homelab-agents-stack.git
   cd homelab-agents-stack
   cp .env.example .env
   chmod 600 .env
   ```
   Rellena en `.env` tus claves API (`DEEPSEEK_API_KEY`, `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN_*`, `TELEGRAM_ALLOWED_USER_IDS`, contraseñas de bases de datos y tokens internos).

2. **Preparar directorios de trabajo y clave SSH opcional:**
   ```bash
   mkdir -p data/workspaces data/ssh secrets scripts
   ```
   Si usas herramientas SSH hacia el host (`secretary-hermes`, `sysadmin-hermes`), coloca tu clave restringida en `data/ssh/host_key` y `data/ssh/known_hosts`.

3. **Levantar el stack principal:**
   ```bash
   docker compose up -d
   ```

4. **Activar perfiles opcionales según necesidad:**
   ```bash
   # Bots Python AgentCore (acompañantes/respaldo de Hermes)
   docker compose --profile finance --profile sysadmin up -d

   # Sandbox aislado de ciberseguridad
   docker compose --profile cyber up -d

   # Tareas programadas puntuales (watchdog / heartbeat)
   docker compose --profile jobs run --rm --no-deps watchdog
   ```

5. **Aplicar reglas de aislamiento de red (recomendado en el host):**
   ```bash
   sudo bash deploy/iptables/cyber-egress.sh
   ```

---

## Estructura del proyecto

```text
homelab-agents-stack/
├── compose.yaml                # Stack principal y 6 redes Docker aisladas
├── compose.override.yaml       # Montajes opcionales de media y overlay hermes-shim
├── .env.example                # Plantilla documentada de variables de entorno
├── .gitignore                  # Exclusión estricta de .env, data/, claves y backups
├── LICENSE                     # Licencia MIT
├── core/
│   ├── pyproject.toml          # Dependencias base (openai, httpx, playwright, etc.)
│   ├── agentcore/              # Librería compartida (agents, llm, memory, tools, browsers)
│   └── tests/                  # Suite de tests unitarios y de integración
├── services/
│   ├── bot/                    # Arranque compartido de los bots Telegram (services.bot.main)
│   ├── control_api/            # API de cola de trabajos (:8766) y servidor HTTP peer
│   ├── cyber_runner/           # Ejecutor aislado de comandos y OpenHands
│   ├── hermes/                 # Dockerfile de Hermes y parche de sincronización SSH
│   └── watchdog/               # Punto de entrada del watchdog
├── graphiti-mcp/               # Servidor MCP Graphiti, proxy (:8790) y config Neo4j
├── deploy/
│   ├── audit/                  # Script semanal de auditoría de seguridad
│   ├── browser/                # Dockerfile y entrypoint de Chrome + Xvfb + noVNC + CDP
│   ├── chromium/               # Scripts auxiliares de CDP
│   ├── iptables/               # Reglas de aislamiento DOCKER-USER
│   └── systemd/                # Unidades systemd para watchdog, heartbeat, audit y firewall
├── images/cyber/               # Dockerfile endurecido para cyber-worker
└── docs/
    ├── architecture.png        # Diagrama visual de la arquitectura del stack
    └── ARQUITECTURA.md         # Notas técnicas detalladas de la arquitectura
```

---

## Créditos y proyectos base

Este stack integra y se apoya en los siguientes proyectos de código abierto:
- **[`NousResearch/hermes-agent`](https://github.com/NousResearch/hermes-agent)** — Runtime principal de los agentes `secretary-hermes`, `finance-hermes` y `sysadmin-hermes` (instalado durante la construcción de [`services/hermes/Dockerfile`](services/hermes/Dockerfile)).
- **[`getzep/graphiti`](https://github.com/getzep/graphiti)** — Motor de grafo de conocimiento temporal y servidor MCP (`graphiti-mcp/`).
- **[`firefly-iii/firefly-iii`](https://github.com/firefly-iii/firefly-iii)** — Gestor de finanzas personales autoalojado y Data Importer.
- **[`All-Hands-AI/OpenHands`](https://github.com/All-Hands-AI/OpenHands)** — Runtime autónomo de ingeniería de software.
- **[`n8n-io/n8n`](https://github.com/n8n-io/n8n)** — Plataforma de automatización de flujos de trabajo.
- **[`agencyenterprise/paperclip-ai`](https://github.com/agencyenterprise/paperclip-ai)** — Plano de control para orquestación de agentes.
- **[`linuxserver/docker-chromium`](https://github.com/linuxserver/docker-chromium)** — Contenedor Chromium para escritorio remoto.

---

## Licencia

Publicado bajo la [Licencia MIT](LICENSE) — Copyright (c) 2026 Mihai Gabriel Laudoiu.
