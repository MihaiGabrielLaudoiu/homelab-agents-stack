from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

import httpx

from agentcore.host import KNOWN_HOSTS, SSH_KEY, TARGET, run_host
from agentcore.service_catalog import DEFAULT_DOCKER_API, ServiceCatalog

DUPLICATI_DIR = os.environ.get("DUPLICATI_DIR", "opt/docker/duplicati/backups")
DUP_FRESH_HOURS = 26.0

# systemctl list-timers columns: NEXT, LEFT, LAST, PASSED, UNIT, ACTIVATES
_TIMER_RE = re.compile(
    r"^(?P<next>.+?\S)\s+(?P<left>.+?\S)\s+(?P<last>.+?\S)\s+(?P<passed>.+?\S)\s+"
    r"(?P<unit>\S+\.timer)\s+(?P<activates>\S+)$"
)


def parse_timers(stdout: str) -> list[dict]:
    timers = []
    for line in stdout.splitlines():
        match = _TIMER_RE.match(line.strip())
        if match:
            timers.append(
                {
                    "unit": match["unit"],
                    "activates": match["activates"],
                    "next": match["next"],
                    "last": match["last"],
                }
            )
    return timers


def _memory(host_root: Path) -> dict:
    meminfo = host_root / "proc/meminfo"
    if not meminfo.exists():
        return {"error": f"no se encuentra {meminfo}"}
    values: dict[str, int] = {}
    for line in meminfo.read_text().splitlines():
        key, _, rest = line.partition(":")
        if rest.strip():
            values[key.strip()] = int(rest.strip().split()[0])  # kB
    total = values.get("MemTotal", 0)
    if not total:
        return {"error": "MemTotal ausente en /proc/meminfo"}
    available = values.get("MemAvailable", 0)
    return {
        "total_gb": round(total / 1024 / 1024, 1),
        "available_gb": round(available / 1024 / 1024, 1),
        "used_pct": round((total - available) / total * 100, 1),
    }


def _disk(host_root: Path) -> dict:
    try:
        usage = shutil.disk_usage(host_root)
    except OSError as exc:
        return {"error": str(exc)}
    return {
        "total_gb": round(usage.total / 1e9, 1),
        "used_gb": round(usage.used / 1e9, 1),
        "used_pct": round(usage.used / usage.total * 100, 1),
        "free_gb": round(usage.free / 1e9, 1),
    }


def _load() -> dict:
    if not hasattr(os, "getloadavg"):
        return {"error": "getloadavg no disponible"}
    one, five, fifteen = os.getloadavg()
    return {"load_1m": round(one, 2), "load_5m": round(five, 2), "load_15m": round(fifteen, 2)}


def _duplicati(host_root: Path) -> dict:
    backup_dir = host_root / DUPLICATI_DIR
    if not backup_dir.exists():
        return {"error": f"no se encuentra {backup_dir}"}
    try:
        files = [p for p in backup_dir.iterdir() if p.is_file()]
    except OSError as exc:
        return {"error": str(exc)}
    if not files:
        return {"error": "directorio de backups vacío"}
    newest = max(files, key=lambda p: p.stat().st_mtime)
    mtime = newest.stat().st_mtime
    age_hours = (time.time() - mtime) / 3600
    return {
        "newest_file": newest.name,
        "newest_at": datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
        "age_hours": round(age_hours, 1),
        "fresh": age_hours < DUP_FRESH_HOURS,
        "fresh_threshold_hours": DUP_FRESH_HOURS,
    }


def _http(url: str) -> dict:
    started = time.monotonic()
    try:
        response = httpx.get(url, timeout=5, follow_redirects=False)
    except httpx.HTTPError as exc:
        return {"url": url, "reachable": False, "error": f"{type(exc).__name__}: {exc}"}
    return {
        "url": url,
        "reachable": response.status_code < 400,
        "status_code": response.status_code,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


def run_host_plain(args: list[str], timeout: int = 20) -> dict:
    """Like agentcore.host.run_host, but execs `args` directly over ssh.

    Absolute paths avoid login-rc shadowing. The container has a real `agent`
    user for uid 1000, so no privilege juggling is needed; `BatchMode` keeps
    it strictly non-interactive and the host authenticates as the configured SSH user."""
    try:
        process = subprocess.run(
            [
                "ssh",
                "-i",
                SSH_KEY,
                "-o",
                "BatchMode=yes",
                "-o",
                f"UserKnownHostsFile={KNOWN_HOSTS}",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "ConnectTimeout=10",
                TARGET,
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"exit": 124, "stdout": "", "stderr": f"timeout tras {timeout}s"}
    except OSError as exc:
        return {"exit": 127, "stdout": "", "stderr": str(exc)}
    return {
        "exit": process.returncode,
        "stdout": (process.stdout or "")[-32000:],
        "stderr": (process.stderr or "")[-32000:],
    }


def _timers() -> dict:
    # Standard run_host path (bash -lc; absolute systemctl so login rc files
    # can't shadow it, head keeps output under run_host's 32 KB tail).
    command = "/usr/bin/systemctl list-timers --no-pager --all | head -60"
    result = run_host(command)
    timers = parse_timers(result["stdout"]) if result["exit"] == 0 else []
    if not timers:
        result = run_host_plain(["/usr/bin/systemctl", "list-timers", "--no-pager", "--all"])
        timers = parse_timers(result["stdout"]) if result["exit"] == 0 else []
    if result["exit"] != 0:
        return {"error": f"ssh exit={result['exit']}: {result['stderr'].strip()[:200]}"}
    return {"count": len(timers), "timers": timers}


def collect_health(
    *,
    host_root: Path = Path("/host"),
    docker_api: str = DEFAULT_DOCKER_API,
    uptime_kuma_url: str = "http://uptime-kuma:3001/",
    nextcloud_url: str = "http://nextcloud:80/status.php",
) -> dict:
    """Read-only health bundle. Every section is a dict; failures surface under
    an `error` key instead of raising."""
    services = ServiceCatalog(docker_api).get_services()
    containers = {
        s["id"]: {"state": s["state"], "status": s["status"]}
        for s in services
        if s["kind"] == "docker" and s["state"] != "absent"
    }
    if not containers:
        containers = {"error": "socket proxy o contenedores no disponibles"}

    return {
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "containers": containers,
        "disk": _disk(host_root),
        "memory": _memory(host_root),
        "load": _load(),
        "duplicati": _duplicati(host_root),
        "uptime_kuma": _http(uptime_kuma_url),
        "nextcloud": _http(nextcloud_url),
        "systemd_timers": _timers(),
    }


def not_running(containers: dict) -> list[str]:
    if "error" in containers:
        return []
    return sorted(name for name, info in containers.items() if info.get("state") != "running")


def summarize(health: dict) -> str:
    """Condensed, chat-sized summary of the health bundle."""
    containers = health["containers"]
    lines = [f"Estado del servidor ({health['checked_at']})"]

    if "error" in containers:
        lines.append(f"- Contenedores: ERROR {containers['error']}")
    else:
        stopped = not_running(containers)
        lines.append(f"- Contenedores: {len(containers) - len(stopped)}/{len(containers)} en marcha")
        if stopped:
            lines.append(f"  Caídos: {', '.join(stopped)}")

    disk = health["disk"]
    if "error" in disk:
        lines.append(f"- Disco: ERROR {disk['error']}")
    else:
        lines.append(f"- Disco: {disk['used_pct']}% usado, {disk['free_gb']} GB libres de {disk['total_gb']} GB")

    memory = health["memory"]
    if "error" in memory:
        lines.append(f"- RAM: ERROR {memory['error']}")
    else:
        lines.append(f"- RAM: {memory['used_pct']}% usado, {memory['available_gb']} GB disponibles")

    load = health["load"]
    if "error" in load:
        lines.append(f"- Carga: ERROR {load['error']}")
    else:
        lines.append(f"- Carga: {load['load_1m']} / {load['load_5m']} / {load['load_15m']}")

    dup = health["duplicati"]
    if "error" in dup:
        lines.append(f"- Duplicati: ERROR {dup['error']}")
    else:
        state = "reciente" if dup["fresh"] else "ATRASADO"
        lines.append(f"- Duplicati: {state}, último backup hace {dup['age_hours']} h")

    for key, label in (("uptime_kuma", "Uptime Kuma"), ("nextcloud", "Nextcloud")):
        check = health[key]
        if check.get("reachable"):
            lines.append(f"- {label}: OK ({check['status_code']}, {check['elapsed_ms']} ms)")
        else:
            lines.append(f"- {label}: FALLO ({check.get('error', check.get('status_code'))})")

    timers = health["systemd_timers"]
    if "error" in timers:
        lines.append(f"- Timers systemd: ERROR {timers['error']}")
    else:
        names = ", ".join(timer["unit"] for timer in timers["timers"])
        lines.append(f"- Timers systemd ({timers['count']}): {names}")

    return "\n".join(lines)
