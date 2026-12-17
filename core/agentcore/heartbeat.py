from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from agentcore.config import Settings

DOCKER_API = os.environ.get("DOCKER_API", "http://docker-socket-proxy:2375")
HOST_ROOT = Path(os.environ.get("HOST_ROOT", "/host"))
QUIET = set(
    name
    for name in os.environ.get(
        "HEARTBEAT_IGNORE", "agents-watchdog,agents-secretary,agents-finance,agents-sysadmin,watchtower,agents-control-api,agents-cyber-worker"
    ).split(",")
    if name
)
DISK_WARN = float(os.environ.get("HEARTBEAT_DISK_PCT", "85"))
ACTIVE_STATES = {"running"}


def _facts() -> dict:
    facts: dict = {"problems": [], "highlights": []}

    try:
        response = httpx.get(f"{DOCKER_API}/containers/json?all=1", timeout=15)
        response.raise_for_status()
        containers = response.json()
    except httpx.HTTPError as exc:
        facts["problems"].append(f"API de Docker no responde: {type(exc).__name__}")
        return facts

    total = 0
    running = 0
    for container in containers:
        name = container["Names"][0].lstrip("/")
        if name in QUIET or name.endswith("-run") or "-run-" in name or name.startswith("agents-heartbeat"):
            continue
        total += 1
        state = container.get("State")
        status = container.get("Status", "")
        if state in ACTIVE_STATES:
            running += 1
        if state in {"exited", "dead", "restarting", "paused"} or "(unhealthy)" in status:
            facts["problems"].append(f"{name}: {status}")
    facts["running"] = running
    facts["total"] = total

    usage = shutil.disk_usage(HOST_ROOT)
    used_pct = usage.used / usage.total * 100
    if used_pct >= DISK_WARN:
        facts["problems"].append(f"disco al {used_pct:.0f}%")

    meminfo = HOST_ROOT / "proc/meminfo"
    if meminfo.exists():
        values = {}
        for line in meminfo.read_text().splitlines():
            key, _, rest = line.partition(":")
            values[key] = int(rest.strip().split()[0])
        total_mem = values.get("MemTotal", 0)
        available = values.get("MemAvailable", 0)
        if total_mem:
            mem_pct = (total_mem - available) / total_mem * 100
            if mem_pct >= 92:
                facts["problems"].append(f"memoria al {mem_pct:.0f}%")

    backup_dir = Path(os.environ.get("BACKUP_DIR", str(HOST_ROOT / "opt/docker/duplicati/backups")))
    if backup_dir.exists():
        newest = max((p.stat().st_mtime for p in backup_dir.glob("*")), default=0)
        if newest:
            age_h = (datetime.now().timestamp() - newest) / 3600
            if age_h > 36:
                facts["problems"].append(f"último backup hace {age_h:.0f} h")
    return facts


def _compose(settings: Settings, facts: dict) -> str:
    from agentcore.llm.deepseek import DeepSeekClient
    from agentcore.ledger import Ledger
    from agentcore.persona import load

    client = DeepSeekClient(settings, Ledger(f"{settings.data_dir}/ledger.jsonl"))
    system = (
        load("secretary")
        + "\n\nTareas de este turno: redacta UN mensaje breve de Telegram para el propietario "
        "(máximo 4 líneas) con el parte del servidor. Sin saludos largos, sin Markdown, "
        "sin inventar cifras. Si no hay problemas, dilo en una sola frase."
    )
    payload = (
        f"Hora local: {datetime.now(ZoneInfo(settings.tz)).strftime('%H:%M')}\n"
        f"Contenedores: {facts.get('running')}/{facts.get('total')} en marcha\n"
        f"Problemas: {facts.get('problems') or 'ninguno'}"
    )
    turn = client.complete(
        [{"role": "system", "content": system}, {"role": "user", "content": payload}],
        model=settings.model_main,
        thinking=False,
        max_tokens=300,
    )
    return turn.content.strip()


def send(settings: Settings, text: str) -> bool:
    chat_id = sorted(settings.allowed_user_ids)[0]
    response = httpx.post(
        f"https://api.telegram.org/bot{settings.token_for('secretary')}/sendMessage",
        json={"chat_id": chat_id, "text": text[:3500], "disable_web_page_preview": True},
        timeout=20,
    )
    return response.status_code == 200


def run(settings: Settings, *, dry_run: bool = False) -> dict:
    from agentcore.windows import in_suppression

    local_now = datetime.now(ZoneInfo(settings.tz))
    facts = _facts()
    if in_suppression(local_now):
        return {"sent": False, "reason": "ventana de supresión", **facts}
    if dry_run:
        return {"sent": False, "reason": "dry-run", **facts}
    message = _compose(settings, facts)
    ok = send(settings, message)
    return {"sent": ok, "message": message, **facts}


if __name__ == "__main__":
    import json
    import sys

    from agentcore.config import Settings

    result = run(Settings.from_env(), dry_run="--dry-run" in sys.argv)
    print(json.dumps(result, ensure_ascii=False, indent=2))
