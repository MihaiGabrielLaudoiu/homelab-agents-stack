from __future__ import annotations

import json
import os
import shutil
import socket
import ssl
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from agentcore.config import Settings
from agentcore.ledger import Ledger
from agentcore.llm.deepseek import DeepSeekClient
from agentcore.windows import in_suppression

DOCKER_API = os.environ.get("DOCKER_API", "http://docker-socket-proxy:2375")
HOST_ROOT = Path(os.environ.get("HOST_ROOT", "/host"))
BACKUP_DIR = Path(
    os.environ.get(
        "BACKUP_DIR",
        str(HOST_ROOT / "opt/docker/duplicati/backups"),
    )
)
DISK_WARN_PCT = float(os.environ.get("DISK_WARN_PCT", "85"))
MEM_WARN_PCT = float(os.environ.get("MEM_WARN_PCT", "90"))
BACKUP_MAX_HOURS = float(os.environ.get("BACKUP_MAX_HOURS", "36"))
CERT_MIN_DAYS = int(os.environ.get("CERT_MIN_DAYS", "10"))
IGNORE = {name for name in os.environ.get("WATCHDOG_IGNORE_CONTAINERS", "agents-watchdog").split(",") if name}
DOMAINS = [d for d in os.environ.get("WATCHDOG_DOMAINS", "example.com").split(",") if d]
BAD_STATES = {"exited", "dead", "restarting", "paused"}

SYSTEM_PROMPT = """Eres un SRE senior diagnosticando un servidor doméstico Ubuntu.
Recibes incidencias detectadas por un watchdog determinista, con métricas y logs.
Responde en español, breve y concreto, con este formato:
1) Causa raíz probable (una o dos frases).
2) Impacto (una frase).
3) Diagnóstico y remediación: comandos bash numerados, seguros e idempotentes.
No ejecutes nada. No inventes datos que no aparezcan en la entrada."""


def _demux(data: bytes) -> str:
    frames, index = [], 0
    while index + 8 <= len(data):
        size = int.from_bytes(data[index + 4 : index + 8], "big")
        if size < 0 or index + 8 + size > len(data):
            break
        frames.append(data[index + 8 : index + 8 + size])
        index += 8 + size
    if not frames:
        return data.decode("utf-8", "replace")
    return b"".join(frames).decode("utf-8", "replace")


def check_containers(client: httpx.Client, issues: list[dict]) -> None:
    response = client.get(f"{DOCKER_API}/containers/json?all=1")
    response.raise_for_status()
    for container in response.json():
        name = container["Names"][0].lstrip("/")
        if name in IGNORE:
            continue
        state = container.get("State", "")
        status = container.get("Status", "")
        bad = state in BAD_STATES or "(unhealthy)" in status
        if not bad:
            continue
        issue = {"check": "container", "name": name, "state": state, "status": status}
        try:
            logs = client.get(
                f"{DOCKER_API}/containers/{container['Id']}/logs",
                params={"stdout": 1, "stderr": 1, "tail": 40, "timestamps": 1},
            )
            if logs.status_code == 200:
                issue["logs"] = _demux(logs.content)[-4000:]
        except httpx.HTTPError:
            pass
        issues.append(issue)


def check_disk(issues: list[dict]) -> None:
    usage = shutil.disk_usage(HOST_ROOT)
    pct = usage.used / usage.total * 100
    if pct >= DISK_WARN_PCT:
        issues.append(
            {
                "check": "disk",
                "used_pct": round(pct, 1),
                "free_gb": round(usage.free / 1e9, 1),
                "threshold": DISK_WARN_PCT,
            }
        )


def check_memory(issues: list[dict]) -> None:
    meminfo = HOST_ROOT / "proc/meminfo"
    if not meminfo.exists():
        return
    values = {}
    for line in meminfo.read_text().splitlines():
        key, _, rest = line.partition(":")
        values[key] = int(rest.strip().split()[0])
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", 0)
    if total:
        pct = (total - available) / total * 100
        if pct >= MEM_WARN_PCT:
            issues.append(
                {
                    "check": "memory",
                    "used_pct": round(pct, 1),
                    "available_gb": round(available / 1024 / 1024, 1),
                    "threshold": MEM_WARN_PCT,
                }
            )


def check_backup(issues: list[dict]) -> None:
    if not BACKUP_DIR.exists():
        issues.append({"check": "backup", "error": f"directorio ausente: {BACKUP_DIR}"})
        return
    newest = max((p.stat().st_mtime for p in BACKUP_DIR.glob("*")), default=0)
    if not newest:
        issues.append({"check": "backup", "error": "sin ficheros de backup"})
        return
    age_hours = (datetime.now(timezone.utc).timestamp() - newest) / 3600
    if age_hours > BACKUP_MAX_HOURS:
        issues.append(
            {
                "check": "backup",
                "age_hours": round(age_hours, 1),
                "threshold_hours": BACKUP_MAX_HOURS,
            }
        )


def check_domains(issues: list[dict]) -> None:
    for domain in DOMAINS:
        try:
            with socket.create_connection((domain, 443), timeout=10) as raw:
                with ssl.create_default_context().wrap_socket(raw, server_hostname=domain) as tls:
                    cert = tls.getpeercert()
            expires = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(
                tzinfo=timezone.utc
            )
            days = (expires - datetime.now(timezone.utc)).days
            if days < CERT_MIN_DAYS:
                issues.append({"check": "certificate", "domain": domain, "days_left": days})
        except OSError as exc:
            issues.append({"check": "tls", "domain": domain, "error": f"{type(exc).__name__}: {exc}"})
            continue
        try:
            response = httpx.get(f"https://{domain}", timeout=15, follow_redirects=True)
            if response.status_code >= 500:
                issues.append(
                    {"check": "http", "domain": domain, "status_code": response.status_code}
                )
        except httpx.HTTPError as exc:
            issues.append({"check": "http", "domain": domain, "error": type(exc).__name__})


def collect() -> list[dict]:
    issues: list[dict] = []
    with httpx.Client(timeout=20) as client:
        try:
            check_containers(client, issues)
        except httpx.HTTPError as exc:
            issues.append({"check": "docker_api", "error": f"{type(exc).__name__}: {exc}"})
    check_disk(issues)
    check_memory(issues)
    check_backup(issues)
    check_domains(issues)
    return issues


def analyze(settings: Settings, issues: list[dict]) -> str:
    client = DeepSeekClient(settings, Ledger(f"{settings.data_dir}/ledger.jsonl"))
    payload = json.dumps(
        {
            "host": socket.gethostname(),
            "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "issues": issues,
        },
        ensure_ascii=False,
        indent=2,
    )
    turn = client.complete(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": payload},
        ],
        model=settings.model_deep,
        thinking=True,
        effort="high",
        max_tokens=2000,
    )
    return turn.content.strip()


def send_telegram(settings: Settings, text: str) -> None:
    chat_id = sorted(settings.allowed_user_ids)[0]
    response = httpx.post(
        f"https://api.telegram.org/bot{settings.telegram_token}/sendMessage",
        json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
        timeout=20,
    )
    response.raise_for_status()


def _state_path(settings: Settings) -> Path:
    return Path(settings.data_dir) / "watchdog-state.json"


def _recently_alerted(settings: Settings, fingerprint: str) -> bool:
    path = _state_path(settings)
    if not path.exists():
        return False
    try:
        state = json.loads(path.read_text())
    except ValueError:
        return False
    if state.get("fingerprint") != fingerprint:
        return False
    last = state.get("at")
    if not last:
        return False
    age = datetime.now(timezone.utc) - datetime.fromisoformat(last)
    return age.total_seconds() < 30 * 60


def _save_state(settings: Settings, fingerprint: str) -> None:
    path = _state_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"fingerprint": fingerprint, "at": datetime.now(timezone.utc).isoformat()},
            ensure_ascii=False,
        )
    )


def run(settings: Settings, *, dry_run: bool = False, no_llm: bool = False) -> int:
    issues = collect()
    print(json.dumps({"issues": len(issues), "detail": issues}, ensure_ascii=False, indent=2))
    if not issues:
        return 0
    if dry_run or no_llm:
        return 0

    local_now = datetime.now(ZoneInfo(settings.tz))
    if in_suppression(local_now):
        print("ventana de supresión activa; no se alerta")
        return 0

    fingerprint = json.dumps(
        sorted((issue.get("check", ""), issue.get("name", ""), issue.get("domain", "")) for issue in issues)
    )
    if _recently_alerted(settings, fingerprint):
        print("alerta idéntica reciente; se omite")
        return 0

    analysis = analyze(settings, issues)
    header = f"ALERTA homelab ({len(issues)} incidencia/s)\n\n"
    send_telegram(settings, header + analysis)
    _save_state(settings, fingerprint)
    print("alerta enviada")
    return 0
