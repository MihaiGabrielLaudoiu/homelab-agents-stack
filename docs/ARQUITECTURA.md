# Arquitectura del stack de agentes — Homelab

> Repo local: `/opt/homelab-agents/` · Servidor: `192.168.1.100` (ejemplo LAN) · Actualizado: 2026-10-20
> Este documento describe cómo está montado todo: servicios, redes, código, herramientas y flujos.

---

## 1. Visión general

Una única base de código (`agentcore`) sirve a **tres bots de Telegram con personalidad propia**,
más dos tareas programadas (watchdog y heartbeat). Todos hablan con **DeepSeek** (con fallback a
otros proveedores gratuitos) y comparten un lenguaje común: herramientas registradas en un
`Registry`, personalidad en Markdown y memoria en disco.

```
                        ┌──────────────────────────────┐
   Telegram (móvil) ───▶│ agents-secretary  @secretary_bot│──┐
                        │ agents-finance    @finance_bot  │  │  ask_peer (HTTP directo)
                        │ agents-sysadmin   @sysadmin_bot │◀─┘
                        └───────────────┬──────────────┘
                                        │
             ┌──────────────────────────┼───────────────────────────┐
             ▼                          ▼                           ▼
     DeepSeek API             Firefly III + MariaDB          Servidor / escritorio
   (openai-compatible)          (finanzas, :8080)          (docker-socket-proxy,
                                                             SSH al host, Omarchy)
                                        ▲
                                        │
                        ┌───────────────┴───────────────┐
                        │  agents-watchdog  (5 min)     │
                        │  agents-heartbeat (09:17/20:43)│
                        │  agents-audit     (domingos)  │
                        └───────────────────────────────┘
```

---

## 2. Servicios (Docker Compose, proyecto `agents`)

| Servicio | Contenedor | Imagen | Perfil | Puertos | Función |
|---|---|---|---|---|---|
| `secretary` | `agents-secretary` | `agents-bot:latest` | — | 8770 (peer) | Marcus: gestor, libros, escritorio, navegador |
| `finance` | `agents-finance` | `agents-bot:latest` | `finance` | 8771 (peer) | Contabilidad en Firefly III |
| `sysadmin` | `agents-sysadmin` | `agents-bot:latest` | `sysadmin` | 8772 (peer) | Servidor, servicios, navegador, ciber |
| `watchdog` | `agents-watchdog` | `agents-bot:latest` | `jobs` | — | Chequeo determinista cada 5 min |
| `heartbeat` | `agents-heartbeat` | `agents-bot:latest` | `jobs` | — | Parte proactivo 2×/día |
| `firefly-db` | `firefly-db` | `mariadb:10.11` | — | — | Base de Firefly |
| `firefly` | `firefly` | `fireflyiii/core` | — | `127.0.0.1:8080` | Gestor financiero |
| `firefly-importer` | `firefly-importer` | `fireflyiii/data-importer` | — | `127.0.0.1:8081` | Importación bancaria |
| `chromium` | `agents-chromium` | `lscr.io/linuxserver/chromium` | — | `127.0.0.1:13001/13002` | Escritorio remoto visual (Selkies) |
| `browser` | `agents-browser` | `agents-browser:latest` | — | `127.0.0.1:6080`, CDP 9222 | Chrome con noVNC + CDP para Playwright |
| `control-api` | `agents-control-api` | `agents-control-api:latest` | — | `0.0.0.0:8766` | Puente de trabajos con el escritorio |
| `cyber-worker` | `agents-cyber-worker` | `agents-cyber:latest` | `cyber` | — | Ejecuta comandos aislados |

**Redes** (subredes fijas para poder aplicar firewall):
- `agents_net` — 172.30.3.0/24 — donde viven los bots.
- `browser_net` — 172.30.0.0/24 — navegador. **Bloqueado hacia la LAN** por iptables.
- `cyber_net` — 172.30.1.0/24 — worker de ciberseguridad. **Bloqueado hacia la LAN.**
- `cyber_link` — 172.30.2.0/24 — interna, sin salida.
- `firefly_net` — 172.30.4.0/24 — Firefly y su base.
- `docker_app_network` — red externa compartida con el resto del servidor (Prowlarr, qBittorrent, socket-proxy).

---

## 3. Estructura del código

```
agents/
├── compose.yaml                # 12 servicios, 6 redes fijas
├── compose.override.yaml       # montajes extra del secretario (libros/descargas)
├── .env                        # claves (600). Nunca se commitea
├── core/                       # librería compartida
│   ├── pyproject.toml          # openai, httpx, playwright, matplotlib, pypdf
│   ├── agentcore/
│   │   ├── config.py           # Settings.from_env(): todas las variables
│   │   ├── llm/                # deepseek.py (cliente principal), groq.py (voz), base.py
│   │   ├── agents/             # secretary.py, finance.py, sysadmin.py, watchdog.py
│   │   ├── tools.py            # Registry: registro y ejecución de herramientas
│   │   ├── toolkit.py          # herramientas compartidas (archivos, web, GitHub)
│   │   ├── providers.py        # catálogo y sondeo de proveedores IA
│   │   ├── statements.py       # parser de extractos bancarios
│   │   ├── books.py            # Prowlarr + qBittorrent + biblioteca
│   │   ├── browser.py          # Playwright sobre CDP
│   │   ├── charts.py           # gráficos matplotlib
│   │   ├── memory.py           # memoria persistente por usuario
│   │   ├── persona.py + personas/*.md
│   │   ├── peers.py            # comunicación entre agentes
│   │   ├── inbox.py            # puente Marcus ↔ Claude
│   │   ├── ops.py              # aprobaciones (/aprobar)
│   │   ├── omarchy.py, host.py # escritorio y SSH al servidor
│   │   ├── service_catalog.py, health.py
│   │   ├── heartbeat.py, watchdog.py, windows.py
│   │   ├── ledger.py, pricing.py  # contabilidad de coste
│   │   └── ocr.py, redact.py, smoke.py
│   └── tests/                  # 51 tests en verde
├── services/
│   ├── bot/main.py             # arranque compartido de los tres bots (418 líneas)
│   ├── watchdog/run.py
│   ├── control_api/app.py      # puente de trabajos
│   ├── control_api/peer_app.py # servidor /ask de cada agente
│   └── cyber_runner/app.py
├── images/cyber/Dockerfile
├── deploy/
│   ├── systemd/                # watchdog, heartbeat, audit, cyber-egress
│   ├── iptables/cyber-egress.sh
│   ├── audit/self-audit.sh
│   └── browser/                # Dockerfile + entrypoint de Chrome/noVNC
└── docs/
```

Cifras: **~3.300 líneas** de `agentcore` + **~730** de servicios + **1.750** de tests.

---

## 4. Cómo se ejecuta un mensaje

1. `services/bot/main.py` recibe el mensaje (polling de Telegram, sin webhook).
2. `authorized()` comprueba **usuario permitido y chat privado**; si falla, lo registra y descarta.
3. Se elige el agente según `AGENT_ROLE` (`secretary` / `finance` / `sysadmin`).
4. Imagen o documento → OCR/extracción de texto (`ocr.py`, `statements.py`).
5. `agent.chat()` monta los mensajes: **personalidad** (`personas/<rol>.md`) + reglas de herramientas + historial cargado de `memory.py`.
6. El cliente DeepSeek envía `tools` y ejecuta el bucle de llamadas a herramientas.
7. La respuesta se guarda en memoria y se envía; si contiene una ruta `/data/charts/*.png`, se manda como foto.

---

## 5. El cliente DeepSeek (`llm/deepseek.py`) — lo delicado

Tres reglas que costaron encontrar y que hay que mantener:

1. **Nunca enviar `tool_choice`** cuando el modo pensamiento está activo: DeepSeek responde 400.
2. **Con herramientas, hay que devolver `reasoning_content`** de cada turno anterior del asistente,
   o la API responde 400.
3. **La temperatura no tiene efecto** en modo pensamiento.

Además: reintentos con backoff en 429/5xx, contabilidad de caché (hit/miss), tope diario de gasto
**global** (corta, no salta a otro proveedor) y fallback entre proveedores cuando hay error transitorio.

---

## 6. Herramientas por agente

**Secretario (Marcus) — 21 herramientas**
`search_books`, `download_book`, `search_media`, `download_media`, `download_queue`,
`organize_downloads`, `containers_status`, `host_usage`, `current_time`,
`omarchy_status`, `omarchy_theme_set`, `omarchy_launch`, `omarchy_notify`,
`propose_host_command`, `ask_peer`, `read_file`, `list_dir`, `grep_files`,
`web_search`, `web_fetch`, `github_search`.

**Finanzas — 18 herramientas**
`import_statement`, `import_movements`, `search_transactions`, `log_expense`, `log_income`,
`log_transfer`, `financial_summary`, `account_balances`, `list_categories`,
`chart_categories`, `chart_weekly`, `ask_peer`, y las seis compartidas de lectura/web.

**SysAdmin — 24 herramientas**
`containers_status`, `host_usage`, `services_overview`, `service_health`, `system_status`,
`propose_service_action`, `propose_host_command`, `browser_open/click/type/snapshot`,
`omarchy_status/theme_set/launch/notify`, `chart_disk`, `chart_memory`, `ask_peer`,
y las seis compartidas.

Reglas transversales en `toolkit.py`: solo se leen rutas permitidas, y se rechazan `.env`,
claves SSH y ficheros de credenciales.

---

## 7. Comunicación entre agentes

Cada bot levanta un servidor HTTP interno (`peer_app.py`) en su puerto. La herramienta `ask_peer`
(`peers.py`) llama **directo** a `http://agents-<rol>:<puerto>/ask` (no pasa por `control-api`,
que no comparte su red). Los prompts incluyen la descripción de los compañeros, así que Marcus
sabe que "Don Finanzas" lleva las cuentas y puede consultarle.

Flujo de ejemplo, ya verificado: «Marcus, ¿cuánto he gastado?» → Marcus usa `ask_peer(finance)` →
Finanzas consulta Firefly → responde a Marcus → Marcus te contesta.

---

## 8. Memoria, personalidad y coste

- **Personalidad**: `data/personas/<rol>.md`, editable **en caliente** (se relee al cambiar el mtime).
  En la imagen hay copias en `core/agentcore/personas/`.
- **Memoria**: `data/memory/<rol>-<user>.jsonl`, últimos 16 turnos, sobrevive a reinicios.
- **Coste**: `data/ledger.jsonl` con tokens de caché y coste por llamada; tope diario en `DAILY_BUDGET_USD`.
- **Puente con Claude**: `/claude <texto>` en Marcus escribe en `data/inbox/`; la sesión de Claude
  lo lee con `~/bin/claude-bridge watch` y responde en `data/outbox/`.

---

## 9. Tareas programadas (systemd)

| Unidad | Cuándo | Qué hace |
|---|---|---|
| `agents-watchdog.timer` | cada 5 min | Contenedores, RAM, disco, backups, certificados. LLM **solo** si hay incidencia |
| `agents-heartbeat.timer` | 09:17 y 20:43 | Parte breve del servidor por Telegram |
| `agents-audit.timer` | domingos 12:07 | Puertos expuestos, privilegios, secretos en logs, backups, aislamiento |
| `cyber-egress.service` | al arrancar | Reglas iptables que aíslan navegador y ciber de la LAN |

Todas respetan **ventanas de supresión**: 01:45–02:30 (reinicio), 02:50–03:30 (backup), 04:50–05:30 (Watchtower).

---

## 10. Accesos

| Qué | Dónde |
|---|---|
| Firefly III | `http://homelab-server:8443` (Tailscale) |
| Escritorio remoto | `http://homelab-server:8444` (Selkies) |
| Chrome del bot por noVNC | `http://homelab-server:8445` (contraseña en `.env`, `NOVNC_PASSWORD`) |
| Control API | `:8766`, token Bearer en `.env` |
| SSH al servidor | clave propia del bot en `data/ssh/host_key`, **sólo** con `/aprobar` |

---

## 11. Seguridad

- Ejecución como **uid 1000** (usuario `agent`), nunca root.
- `read_file` y compañía: lista blanca de rutas y bloqueo de credenciales.
- Worker de ciber: `cap_drop: ALL`, raíz de solo lectura, 1 GB / 1 CPU, timeout de 120 s, sin LAN.
- Reglas `DOCKER-USER` persistentes al arranque.
- Telegram: solo tu ID y solo chats privados.
- Auditoría semanal automática.

---

## 12. Gemini y el navegador

Hay **dos navegadores** a propósito:

1. `agents-chromium` (Selkies, `:8444`) — escritorio remoto para ver y tocar a mano.
2. `agents-browser` (Chrome + Xvfb + noVNC, `:8445`) — **perfil persistente** en `data/browser-profile`,
   con CDP en 9222. Este es el que usa Playwright (`browser.py`).

El flujo previsto: entras por `:8445`, inicias sesión en Gemini **una vez**, y el bot de sysadmin
usa esa misma sesión con `browser_open` / `browser_snapshot` (árbol de accesibilidad, barato en tokens).
Chrome rechaza CDP con nombre de host, por eso se conecta por IP fija `172.30.0.10`.

---

## 13. Estado actual y límites conocidos

**Funciona y está probado:** bots, libros, gráficos, memoria, heartbeat, watchdog, auditoría,
Firefly con 136 movimientos importados desde tu CSV real y saldos por cuenta.

**Pendiente:**
- Reimportar el mismo fichero vuelve a escribir ~20 movimientos (transferencias entre la misma
  cuenta que Firefly rechaza con 422). Plan: índice local de duplicados + registrar esos casos
  como movimiento simple.
- El PDF de 84 páginas no llegó a guardarse cuando estaba roto el guardado; hay que reenviarlo.
- Rotar los tokens de los tres bots (pasaron por el chat).
