from __future__ import annotations

import re

import httpx

DEFAULT_DOCKER_API = "http://docker-socket-proxy:2375"

# Declarative metadata for this server. Containers found live that are not
# listed here are "unclassified": status/logs only. `dangerous_stop` services
# need force=true before stop; restart always relies on the /aprobar gate.
CATALOG: dict[str, dict] = {
    "nextcloud": {"group": "web", "description": "Nextcloud files", "dangerous_stop": True},
    "nextcloud-cron": {"group": "web", "description": "Nextcloud cron worker", "dangerous_stop": False},
    "mariadb": {"group": "data", "description": "MariaDB para Nextcloud y otros", "dangerous_stop": True},
    "kaimancorp": {"group": "web", "description": "Portal KaimanCorp", "dangerous_stop": False},
    "kaimancorp-db": {"group": "data", "description": "Base de datos de KaimanCorp", "dangerous_stop": True},
    "portfolio": {"group": "web", "description": "Portfolio web", "dangerous_stop": False},
    "homepage": {"group": "web", "description": "Página de inicio", "dangerous_stop": False},
    "kimi-proxy": {"group": "infra", "description": "Proxy Kimi", "dangerous_stop": False},
    "open-design": {"group": "web", "description": "Open Design", "dangerous_stop": False},
    "open-design-nginx": {"group": "web", "description": "Nginx delante de Open Design", "dangerous_stop": False},
    "komga": {"group": "media", "description": "Servidor de cómics Komga", "dangerous_stop": False},
    "komga-proxy": {"group": "media", "description": "Proxy de Komga", "dangerous_stop": False},
    "komf": {"group": "media", "description": "Metadatos de Komga", "dangerous_stop": False},
    "readarr": {"group": "media", "description": "Gestión de libros", "dangerous_stop": False},
    "prowlarr": {"group": "media", "description": "Gestión de indexers", "dangerous_stop": False},
    "qbittorrent": {"group": "media", "description": "Cliente BitTorrent", "dangerous_stop": False},
    "flaresolverr": {"group": "media", "description": "Bypass de Cloudflare para Prowlarr", "dangerous_stop": False},
    "duplicati": {"group": "data", "description": "Backups diarios", "dangerous_stop": True},
    "uptime-kuma": {"group": "infra", "description": "Monitorización de servicios", "dangerous_stop": False},
    "adguard": {"group": "infra", "description": "DNS y bloqueo de publicidad", "dangerous_stop": True},
    "redis": {"group": "data", "description": "Redis", "dangerous_stop": False},
    "tailscale": {"group": "infra", "description": "VPN Tailscale", "dangerous_stop": True},
    "cloudflared": {"group": "infra", "description": "Túnel Cloudflare", "dangerous_stop": True},
    "watchtower": {"group": "infra", "description": "Actualizaciones automáticas", "dangerous_stop": False},
    "docker-socket-proxy": {"group": "infra", "description": "Proxy del socket Docker", "dangerous_stop": True},
    "server-dashboard": {"group": "infra", "description": "Dashboard del servidor", "dangerous_stop": False},
    "agents-sysadmin": {"group": "agents", "description": "Este bot", "dangerous_stop": True},
    "agents-secretary": {"group": "agents", "description": "Agente secretario", "dangerous_stop": False},
    "agents-finance": {"group": "agents", "description": "Agente de finanzas", "dangerous_stop": False},
    "agents-watchdog": {"group": "agents", "description": "Agente watchdog", "dangerous_stop": False},
    "agents-browser": {"group": "agents", "description": "Automatización de navegador", "dangerous_stop": False},
    "agents-chromium": {"group": "agents", "description": "Chromium de los agentes", "dangerous_stop": False},
    "agents-control-api": {"group": "agents", "description": "API de control de agentes", "dangerous_stop": False},
    "agents-cyber-worker": {"group": "agents", "description": "Worker de ciberseguridad aislado", "dangerous_stop": False},
    "firefly": {"group": "data", "description": "Finanzas personales Firefly III", "dangerous_stop": False},
    "firefly-db": {"group": "data", "description": "Base de datos de Firefly", "dangerous_stop": True},
    "firefly-importer": {"group": "data", "description": "Importador de Firefly", "dangerous_stop": False},
}

# Systemd units shown alongside containers. Read-only: status only.
SYSTEMD_CATALOG: dict[str, dict] = {
    "agents-watchdog.timer": {"group": "system", "description": "Watchdog de agentes", "dangerous_stop": False},
    "daily-reboot.timer": {"group": "system", "description": "Reinicio diario a las 02:00", "dangerous_stop": True},
    "cyber-egress.service": {"group": "system", "description": "Salida de red del cyber worker", "dangerous_stop": False},
    "agents-heartbeat.timer": {"group": "system", "description": "Heartbeat de agentes", "dangerous_stop": False},
    "agents-audit.timer": {"group": "system", "description": "Auditoría semanal de agentes", "dangerous_stop": False},
}

DOCKER_ACTIONS = ("status", "logs", "start", "stop", "restart")
_RUN_CONTAINER_RE = re.compile(r"-run-[0-9a-f]{12}$")
SYSTEMD_ACTIONS = ("status",)


def _entry(service_id: str, kind: str, meta: dict) -> dict:
    dangerous = bool(meta.get("dangerous_stop"))
    return {
        "id": service_id,
        "kind": kind,
        "group": meta.get("group", "unclassified"),
        "description": meta.get("description", ""),
        "safe_actions": list(DOCKER_ACTIONS if kind == "docker" else SYSTEMD_ACTIONS),
        "dangerous_stop": dangerous,
        "classified": True,
        "state": None,
        "status": None,
    }


def _unclassified(name: str, state: str | None, status: str | None) -> dict:
    return {
        "id": name,
        "kind": "docker",
        "group": "unclassified",
        "description": "Contenedor sin clasificar",
        "safe_actions": ["status", "logs"],
        "dangerous_stop": True,
        "classified": False,
        "state": state,
        "status": status,
    }


def service_command(entry: dict, action: str, *, force: bool = False) -> str | None:
    """Host command for an allowed action. None means the action is refused."""
    name = entry["id"]
    if action == "status":
        if entry["kind"] == "systemd":
            return f"systemctl status --no-pager {name}"
        return f"docker inspect --format '{{{{.State.Status}}}} desde {{{{.State.StartedAt}}}}' {name}"
    if action == "logs":
        if entry["kind"] == "systemd":
            return f"journalctl -u {name} -n 30 --no-pager"
        return f"docker logs --tail 30 --timestamps {name} 2>&1"
    if action not in ("start", "stop", "restart"):
        return None
    if entry["kind"] != "docker" or not entry["classified"]:
        return None
    if entry["dangerous_stop"] and not force:
        return None
    return f"docker {action} {name}"


class ServiceCatalog:
    def __init__(self, docker_api_url: str = DEFAULT_DOCKER_API):
        self.docker_api_url = docker_api_url.rstrip("/")

    def get_services(self) -> list[dict]:
        services: dict[str, dict] = {name: _entry(name, "docker", meta) for name, meta in CATALOG.items()}
        services.update({name: _entry(name, "systemd", meta) for name, meta in SYSTEMD_CATALOG.items()})

        live_names: set[str] = set()
        try:
            response = httpx.get(f"{self.docker_api_url}/containers/json?all=1", timeout=15)
            response.raise_for_status()
            for container in response.json():
                name = container["Names"][0].lstrip("/")
                # Hide ephemeral `docker compose run` containers only; unknown
                # containers stay visible (read-only) so a stopped surprise
                # service is not silently ignored.
                if _RUN_CONTAINER_RE.search(name):
                    continue
                live_names.add(name)
                if name in services:
                    services[name]["state"] = container.get("State")
                    services[name]["status"] = container.get("Status")
                else:
                    services[name] = _unclassified(name, container.get("State"), container.get("Status"))
        except (httpx.HTTPError, KeyError, IndexError, ValueError):
            # Docker unreachable: still return the static catalog. Live-only
            # containers are simply unknown in that case.
            pass

        for name, entry in services.items():
            if entry["kind"] == "docker" and name not in live_names:
                entry["state"] = "absent"
                entry["status"] = "el contenedor no existe"
        return list(services.values())

    def get_service_by_id(self, service_id: str) -> dict | None:
        for service in self.get_services():
            if service["id"] == service_id:
                return service
        return None
