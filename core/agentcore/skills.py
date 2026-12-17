from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

# Redlining amarillo: Marcus puede instalar librerías para su propio uso sin
# pedir /aprobar. Escribir código/herramientas nuevas se queda en rojo (no
# implementado aquí) por el riesgo de código nuevo en un bot con SSH al host.
_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _requirements_path(data_dir: str) -> Path:
    # Namespaced per AGENT_ROLE, same as ops.OpsMixin._pending_file: the three
    # bots share the same ./data volume, so a flat filename here would let
    # Marcus's installs reinstall into sysadmin (SSH-to-host) on restart.
    role = os.environ.get("AGENT_ROLE", "secretary").strip().lower() or "secretary"
    return Path(data_dir) / f"extra-requirements-{role}.txt"


def install_python_package(data_dir: str, package: str) -> dict:
    """pip-installs a single package into the running process's user site and
    records it in ``extra-requirements.txt`` so a container rebuild reinstalls
    it too. Never raises: a bad name or a failed install comes back as a dict."""
    package = package.strip()
    if not _PACKAGE_RE.match(package):
        return {"refused": True, "error": f"nombre de paquete no válido: {package!r}"}

    proc = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--user", package],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        return {
            "executed": False,
            "package": package,
            "exit": proc.returncode,
            "stderr": proc.stderr[-2000:],
        }

    importlib.invalidate_caches()
    req_path = _requirements_path(data_dir)
    existing = set()
    if req_path.exists():
        existing = {line.strip() for line in req_path.read_text(encoding="utf-8").splitlines() if line.strip()}
    existing.add(package)
    req_path.write_text("\n".join(sorted(existing)) + "\n", encoding="utf-8")

    return {
        "executed": True,
        "package": package,
        "exit": 0,
        "stdout": proc.stdout[-2000:],
    }


def install_extra_requirements(data_dir: str) -> dict | None:
    """Reinstalls whatever install_python_package persisted, on container
    startup (the image is rebuilt from scratch on each restart/deploy).
    Returns None when there is nothing to do."""
    req_path = _requirements_path(data_dir)
    if not req_path.exists() or not req_path.read_text(encoding="utf-8").strip():
        return None
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--user", "-r", str(req_path)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode == 0:
        importlib.invalidate_caches()
    return {"executed": proc.returncode == 0, "exit": proc.returncode, "stderr": proc.stderr[-2000:]}
