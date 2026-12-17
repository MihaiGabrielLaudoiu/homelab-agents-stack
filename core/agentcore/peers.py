from __future__ import annotations

import os

import httpx

PEERS = {
    "secretary": {
        "name": "Marcus",
        "url_env": "PEER_SECRETARY_URL",
        "default": "http://agents-secretary:8770",
        "role": "secretario central: libros, escritorio, navegador, servidor, coordinación",
    },
    "finance": {
        "name": "Don Finanzas",
        "url_env": "PEER_FINANCE_URL",
        "default": "http://agents-finance:8771",
        "role": "gastos, presupuestos, informes semanales y gráficos de Firefly III",
    },
    "sysadmin": {
        "name": "Kaiman SysAd",
        "url_env": "PEER_SYSADMIN_URL",
        "default": "http://agents-sysadmin:8772",
        "role": "Docker, logs, servicios, escritorio, navegador y ciberseguridad",
    },
}


def describe_peers(exclude: str) -> str:
    lines = []
    for role, meta in PEERS.items():
        if role == exclude:
            continue
        lines.append(f"- {meta['name']} ({role}): {meta['role']}")
    return "\n".join(lines)


def ask(peer: str, message: str, timeout: float = 120.0) -> str:
    meta = PEERS.get(peer)
    if meta is None:
        return f"Agente desconocido: {peer}. Disponibles: {', '.join(PEERS)}"
    base = os.environ.get(meta["url_env"], meta["default"]).rstrip("/")
    try:
        response = httpx.post(
            f"{base}/ask",
            json={"message": message[:4000]},
            timeout=timeout,
        )
        response.raise_for_status()
        return str(response.json().get("reply", "")).strip()
    except httpx.HTTPError as exc:
        return f"{meta['name']} no responde ahora mismo ({type(exc).__name__})."
