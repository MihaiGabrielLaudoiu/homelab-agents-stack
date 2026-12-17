"""Real command execution for the agents, inside their own container.

Safety model:
  * `run_command` executes **inside the agent container** (no approval).
    Containers are disposable: docker CLI, mounts and keys live there, not the host.
  * Anything that needs the host itself still goes through `propose_host_command`
    and `/aprobar` (see ops.py).

The output is capped so one runaway command cannot blow up the context window.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess

MAX_OUTPUT = 8000
MAX_TIMEOUT = 180
DEFAULT_TIMEOUT = 60
BLOCKED = (
    "docker.sock",
    "rm -rf /",
    "mkfs",
    "dd if=/dev",
    "shutdown",
    "reboot",
    ":(){",
    "chmod -R 777 /",
)


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    return f"{text[:half]}\n...[recortado {len(text) - MAX_OUTPUT} caracteres]...\n{text[-half:]}"


def run_command(command: str, timeout: int = DEFAULT_TIMEOUT, cwd: str | None = None) -> dict:
    command = (command or "").strip()
    if not command:
        return {"error": "comando vacío"}
    for pattern in BLOCKED:
        if pattern in command:
            return {"error": f"comando bloqueado por patrón peligroso: {pattern}"}

    timeout = max(5, min(int(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))
    try:
        process = subprocess.run(
            ["/bin/bash", "-lc", command],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd or os.environ.get("SHELL_CWD", "/data"),
            env={**os.environ, "GIT_PAGER": "cat", "PAGER": "cat", "TERM": "dumb"},
        )
    except subprocess.TimeoutExpired:
        return {"error": f"timeout tras {timeout}s", "command": command}
    except OSError as exc:
        return {"error": f"{type(exc).__name__}: {exc}", "command": command}

    return {
        "exit": process.returncode,
        "stdout": _truncate(process.stdout or ""),
        "stderr": _truncate(process.stderr or ""),
        "command": command,
    }


def register_shell(tools, root: str | None = None) -> None:
    tools.add(
        "run_command",
        "Ejecuta un comando de bash en tu propio contenedor y devuelve stdout, stderr y código de salida. "
        "Úsalo para inspeccionar ficheros, docker, python, curl y herramientas instaladas. "
        "No necesitas permiso: no toca el host.",
        {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout": {"type": "integer"},
            },
            "required": ["command"],
        },
        lambda command, timeout=DEFAULT_TIMEOUT: run_command(command, timeout),
    )
