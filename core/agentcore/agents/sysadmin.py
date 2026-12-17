from __future__ import annotations

import os
import shutil
from pathlib import Path

import httpx

from agentcore import health as healthmod
from agentcore import memory
from agentcore.browser import BrowserSession
from agentcore.config import Settings
from agentcore.host import run_host
from agentcore.ledger import Ledger
from agentcore.llm.deepseek import DeepSeekClient, assistant_message
from agentcore.ops import OpsMixin
from agentcore.service_catalog import DEFAULT_DOCKER_API, ServiceCatalog, service_command
from agentcore.openhands_bridge import register_openhands
from agentcore.shell import register_shell
from agentcore.webnav import register_browser
from agentcore.toolkit import register_shared
from agentcore import peers
from agentcore.tools import Registry

DOCKER_API = os.environ.get("DOCKER_API", DEFAULT_DOCKER_API)
HOST_ROOT = Path(os.environ.get("HOST_ROOT", "/host"))

OVERVIEW_GROUPS = ("media", "web", "data", "infra", "agents", "system", "unclassified")
OVERVIEW_MAX_LINES = 40

TOOL_RULES = """Herramientas:
- services_overview(): catálogo de servicios con su estado actual, agrupado (media, web, data,
  infra, agents, system, unclassified). Úsala primero cuando pregunten qué hay corriendo.
- service_health(service): estado detallado y las últimas 30 líneas de log de un servicio.
- system_status(): resumen de salud — contenedores, disco, RAM, carga, Duplicati, Uptime Kuma,
  Nextcloud y timers de systemd. Es la respuesta corta a "¿cómo está el servidor?".
- propose_service_action(service, action, force): acciones start/stop/restart.
  Valida contra el catálogo: servicios desconocidos, contenedores sin clasificar y unidades
  systemd se rechazan. Para servicios normales (no marcados peligrosos) se EJECUTA DIRECTAMENTE,
  sin pedir aprobación — queda registrado en el log de auditoría. En servicios marcados peligrosos
  (nextcloud, mariadb, redis, tailscale, cloudflared, adguard, duplicati...) stop/restart exigen
  force=true y además quedan pendientes de /aprobar <id> aunque se pase force=true.
- containers_status(), host_usage(), browser_open/click/type/snapshot.
- omarchy_status/theme_set/launch/notify para el escritorio.
- propose_host_command(command, reason): para cosas que no estén en el catálogo de servicios;
  también queda pendiente de /aprobar <id>.
- Para análisis profundo, el usuario usa /deep."""


def system_prompt() -> str:
    from agentcore.persona import load

    team = peers.describe_peers("sysadmin")
    base = f"{load('sysadmin')}\n\n{TOOL_RULES}\n\nCompañeros (usa ask_peer):\n{team}"
    from agentcore import facts as _facts

    memory_block = _facts.render_for_prompt()
    return f"{base}\n\n{memory_block}" if memory_block else base

MAX_TOOL_ROUNDS = 10


def demux_docker_logs(raw: bytes) -> str:
    """Strip Docker's 8-byte multiplexed stream frame headers.

    Not framed (TTY containers, unmultiplexed streams): decoded as-is.
    Truncated final frame: dropped."""
    out = bytearray()
    offset = 0
    while offset + 8 <= len(raw):
        stream = raw[offset]
        if stream not in (0, 1, 2) or raw[offset + 1 : offset + 4] != b"\x00\x00\x00":
            return raw.decode("utf-8", errors="replace")
        size = int.from_bytes(raw[offset + 4 : offset + 8], "big")
        payload = raw[offset + 8 : offset + 8 + size]
        if len(payload) < size:
            break
        out.extend(payload)
        offset += 8 + size
    return out.decode("utf-8", errors="replace").rstrip("\n")


def format_overview(services: list[dict], max_lines: int = OVERVIEW_MAX_LINES) -> str:
    """Grouped overview: 2-column `id state` table per group (`!` = dangerous
    stop). Stays under max_lines by placing two services per line; over the
    budget it collapses to one line per group."""
    by_group: dict[str, list[dict]] = {}
    for service in services:
        by_group.setdefault(service["group"], []).append(service)

    groups = [g for g in OVERVIEW_GROUPS if g in by_group]
    groups += sorted(g for g in by_group if g not in OVERVIEW_GROUPS)
    running = sum(1 for s in services if s.get("state") == "running")

    def label(s: dict) -> str:
        if s["kind"] == "systemd":
            return f"{s['id']} (systemd)"
        return f"{s['id']} {s.get('state') or '?'}{' !' if s['dangerous_stop'] else ''}"

    def lines_for(compact: bool) -> list[str]:
        lines = [f"Servicios: {len(services)} ({running} en marcha). ! = stop exige force"]
        for group in groups:
            items = sorted(by_group[group], key=lambda s: s["id"])
            if compact:
                lines.append(f"- {group} ({len(items)}): {', '.join(s['id'] for s in items)}")
                continue
            lines.append(f"[{group}]")
            labels = [label(s) for s in items]
            for i in range(0, len(labels), 2):
                first = labels[i]
                if i + 1 < len(labels):
                    lines.append(f"  {first.ljust(30)} {labels[i + 1]}")
                else:
                    lines.append(f"  {first}")
        return lines

    full = lines_for(compact=False)
    if len(full) <= max_lines:
        return "\n".join(full)
    compact = lines_for(compact=True)
    return "\n".join(compact[:max_lines])


class SysAdminAgent(OpsMixin):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = DeepSeekClient(settings, Ledger(f"{settings.data_dir}/ledger.jsonl"))
        self.tools = Registry()
        self.history: dict[int, list[dict]] = {}
        self.catalog = ServiceCatalog(DOCKER_API)
        self.tools.add(
            "containers_status",
            "Estado de todos los contenedores Docker.",
            {"type": "object", "properties": {}},
            self._containers,
        )
        self.tools.add(
            "host_usage",
            "Uso de memoria, disco y carga del servidor.",
            {"type": "object", "properties": {}},
            self._host_usage,
        )
        self.tools.add(
            "services_overview",
            "Catálogo de servicios del servidor (contenedores y timers) con estado actual, agrupado.",
            {"type": "object", "properties": {}},
            self._services_overview,
        )
        self.tools.add(
            "service_health",
            "Estado detallado y últimas 30 líneas de log de un servicio del catálogo.",
            {
                "type": "object",
                "properties": {"service": {"type": "string"}},
                "required": ["service"],
            },
            self._service_health,
        )
        self.tools.add(
            "propose_service_action",
            "start/stop/restart de un servicio del catálogo. Si el servicio no está marcado "
            "como peligroso se EJECUTA directamente (sin /aprobar). Si está marcado como "
            "peligroso, requiere force=true y además queda pendiente de /aprobar <id>.",
            {
                "type": "object",
                "properties": {
                    "service": {"type": "string"},
                    "action": {"type": "string", "enum": ["start", "stop", "restart"]},
                    "force": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["service", "action"],
            },
            self._propose_service_action,
        )
        self.tools.add(
            "system_status",
            "Resumen de salud del servidor: contenedores, disco, RAM, carga, backups Duplicati, "
            "Uptime Kuma, Nextcloud y timers systemd.",
            {"type": "object", "properties": {}},
            self._system_status,
        )
        self.browser = BrowserSession()
        self.tools.add(
            "chart_disk",
            "Genera un medidor gráfico del uso de disco.",
            {"type": "object", "properties": {}},
            self._chart_disk,
        )
        self.tools.add(
            "chart_memory",
            "Genera un medidor gráfico del uso de memoria.",
            {"type": "object", "properties": {}},
            self._chart_memory,
        )
        self.tools.add(
            "browser_open",
            "Abre una URL en el navegador compartido y devuelve el árbol de accesibilidad.",
            {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
            self._browser_open,
        )
        self.tools.add(
            "browser_snapshot",
            "Devuelve el árbol de accesibilidad de la página actual.",
            {"type": "object", "properties": {}},
            lambda: self.browser.snapshot(),
        )
        self.tools.add(
            "browser_click",
            "Hace clic en un selector CSS o texto (por ejemplo 'text=Entrar').",
            {
                "type": "object",
                "properties": {"selector": {"type": "string"}},
                "required": ["selector"],
            },
            lambda selector: self.browser.click(selector),
        )
        self.tools.add(
            "browser_type",
            "Escribe en un campo (selector CSS) y opcionalmente pulsa Enter.",
            {
                "type": "object",
                "properties": {
                    "selector": {"type": "string"},
                    "text": {"type": "string"},
                    "submit": {"type": "boolean"},
                },
                "required": ["selector", "text"],
            },
            lambda selector, text, submit=False: self.browser.type_text(selector, text, submit),
        )
        register_shared(self.tools, gemini=self._gemini())
        register_shell(self.tools)
        register_openhands(self.tools)
        register_browser(self.tools, role="sysadmin")
        self.tools.add(
            "ask_peer",
            "Pregunta a otro agente del equipo cuando el tema es suyo. Devuelve su respuesta.",
            {
                "type": "object",
                "properties": {
                    "peer": {"type": "string", "enum": ["secretary", "finance", "sysadmin"]},
                    "message": {"type": "string"},
                },
                "required": ["peer", "message"],
            },
            lambda peer, message: peers.ask(peer, message),
        )
        self.init_ops()

    def _browser_open(self, url: str) -> str:
        self.browser.open(url)
        return self.browser.snapshot()

    def _chart_disk(self) -> dict:
        from agentcore import charts

        path = charts.gauge(self._host_usage()["disk_used_pct"], "Disco del servidor")
        return {"file": path}

    def _chart_memory(self) -> dict:
        from agentcore import charts

        used = self._host_usage().get("memory_used_pct") or 0
        path = charts.gauge(used, "Memoria en uso")
        return {"file": path}

    def _containers(self) -> list[dict]:
        response = httpx.get(f"{DOCKER_API}/containers/json?all=1", timeout=15)
        response.raise_for_status()
        return [
            {
                "name": container["Names"][0].lstrip("/"),
                "state": container.get("State"),
                "status": container.get("Status"),
            }
            for container in response.json()
        ]

    def _host_usage(self) -> dict:
        usage = shutil.disk_usage(HOST_ROOT)
        meminfo = HOST_ROOT / "proc/meminfo"
        total = available = 0
        if meminfo.exists():
            values = {}
            for line in meminfo.read_text().splitlines():
                key, _, rest = line.partition(":")
                values[key] = int(rest.strip().split()[0])
            total = values.get("MemTotal", 0)
            available = values.get("MemAvailable", 0)
        load = os.getloadavg() if hasattr(os, "getloadavg") else (0.0, 0.0, 0.0)
        return {
            "disk_used_pct": round(usage.used / usage.total * 100, 1),
            "disk_free_gb": round(usage.free / 1e9, 1),
            "memory_used_pct": round((total - available) / total * 100, 1) if total else None,
            "memory_available_gb": round(available / 1024 / 1024, 1) if total else None,
            "load_1m": round(load[0], 2),
        }

    def services_overview(self) -> str:
        return format_overview(self.catalog.get_services())

    def _services_overview(self) -> dict:
        text = self.services_overview()
        return {"overview": text, "lines": len(text.splitlines())}

    def _docker_logs(self, entry: dict) -> dict:
        response = httpx.get(
            f"{DOCKER_API}/containers/{entry['id']}/logs",
            params={"stdout": 1, "stderr": 1, "tail": 30, "timestamps": 1},
            timeout=15,
        )
        response.raise_for_status()
        return {"logs": demux_docker_logs(response.content), "source": "socket proxy"}

    def _host_logs(self, entry: dict) -> dict:
        result = run_host(service_command(entry, "logs"))
        if result["exit"] != 0:
            return {"error": f"ssh exit={result['exit']}: {result['stderr'].strip()[:300]}"}
        return {"logs": result["stdout"].rstrip("\n"), "source": "ssh"}

    def service_health(self, name: str) -> dict:
        entry = self.catalog.get_service_by_id(name)
        if entry is None:
            return {"error": f"servicio desconocido: {name}. Usa services_overview()."}
        report = {
            "id": entry["id"],
            "kind": entry["kind"],
            "group": entry["group"],
            "description": entry["description"],
            "state": entry.get("state"),
            "status": entry.get("status"),
            "dangerous_stop": entry["dangerous_stop"],
            "safe_actions": entry["safe_actions"],
        }
        if entry["kind"] == "systemd":
            report.update(self._host_logs(entry))
            return report
        try:
            report.update(self._docker_logs(entry))
        except httpx.HTTPError as exc:
            fallback = self._host_logs(entry)
            fallback["socket_proxy_error"] = f"{type(exc).__name__}: {exc}"
            report.update(fallback)
        return report

    def _service_health(self, service: str) -> dict:
        return self.service_health(service)

    def propose_service_action(
        self, service: str, action: str, force: bool = False, reason: str = ""
    ) -> dict:
        entry = self.catalog.get_service_by_id(service)
        if entry is None:
            return {"refused": True, "error": f"servicio desconocido: {service}. No está en el catálogo."}
        if action not in ("start", "stop", "restart"):
            return {"refused": True, "error": f"acción no permitida: {action}. Solo start/stop/restart."}
        if entry["kind"] != "docker" or not entry["classified"]:
            return {
                "refused": True,
                "error": (
                    f"{service} no admite acciones de ciclo de vida desde aquí "
                    "(unidad systemd o contenedor sin clasificar: solo status/logs)."
                ),
            }
        if entry["dangerous_stop"] and not force:
            return {
                "refused": True,
                "error": (
                    f"{service} está marcado como crítico: {action} requiere force=true. "
                    "Confirma antes con el usuario y explica el impacto."
                ),
            }
        command = service_command(entry, action, force=force)
        if command is None:  # defensive: never propose outside the catalog
            return {"refused": True, "error": f"comando no permitido para {service}/{action}"}
        note = f"{reason.strip()} " if reason.strip() else ""
        tag = f"{note}[servicio {service}] {action}"
        if not entry["dangerous_stop"]:
            # Redlining amarillo: servicio no crítico, se ejecuta ya y se audita.
            result = self._execute_now(command, tag)
            return {**result, "service": service, "action": action, "estado": "ejecutado (servicio no crítico, sin aprobación)"}
        proposal = self._propose_host(command, tag)
        return {
            **proposal,
            "service": service,
            "action": action,
            "estado": f"pendiente de aprobación: /aprobar {proposal['id']} (nada se ha ejecutado todavía)",
        }

    def _propose_service_action(
        self, service: str, action: str, force: bool = False, reason: str = ""
    ) -> dict:
        return self.propose_service_action(service, action, force=force, reason=reason)

    def system_status(self) -> str:
        return healthmod.summarize(
            healthmod.collect_health(host_root=HOST_ROOT, docker_api=DOCKER_API)
        )

    def _system_status(self) -> dict:
        text = self.system_status()
        return {"status": text, "lines": len(text.splitlines())}

    def _gemini(self):
        """Lazy BrowserSession; connecting is deferred until it is actually used."""
        if not hasattr(self, "_gemini_session"):
            from agentcore.browser import BrowserSession

            self._gemini_session = BrowserSession()
        return self._gemini_session

    def reset(self, user_id: int) -> None:
        self.history.pop(user_id, None)
        memory.reset("sysadmin", user_id, self.settings.data_dir + "/memory")

    def chat(self, user_id: int, text: str, *, deep: bool = False) -> str:
        history = memory.load("sysadmin", user_id, self.settings.data_dir + "/memory")
        messages = [
            {"role": "system", "content": system_prompt()},
            *history,
            {"role": "user", "content": text},
        ]
        model = self.settings.model_deep if deep else self.settings.model_main

        turn = self.client.complete(messages, tools=self.tools.specs(), model=model, thinking=deep)
        rounds = 0
        while turn.tool_calls and rounds < MAX_TOOL_ROUNDS:
            messages.append(assistant_message(turn, with_tools=True))
            for call in turn.tool_calls:
                output = self.tools.call(call.name, call.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": output})
            turn = self.client.complete(
                messages, tools=self.tools.specs(), model=model, thinking=deep
            )
            rounds += 1

        answer = turn.content.strip() or "(sin respuesta)"
        memory.save_exchange(
            "sysadmin",
            user_id,
            text,
            answer,
            reasoning=turn.reasoning if deep else None,
            root=self.settings.data_dir + "/memory",
        )
        return answer
