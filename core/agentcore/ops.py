from __future__ import annotations

import json
import os
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from agentcore.host import run_host
from agentcore.omarchy import OmarchyBridge


class OpsMixin:
    def init_ops(self) -> None:
        self._pending_path = self._pending_file()
        self.pending: dict[str, str] = self._load_pending()
        self.omarchy = OmarchyBridge()
        self.tools.add(
            "propose_host_command",
            "Propone un comando para ejecutar en el servidor. NO se ejecuta hasta que el usuario envíe /aprobar <id>.",
            {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["command"],
            },
            self._propose_host,
        )
        self.tools.add(
            "omarchy_status",
            "Estado del escritorio Omarchy (ventana activa, monitores, temas).",
            {"type": "object", "properties": {}},
            lambda: self.omarchy.run("status"),
        )
        self.tools.add(
            "omarchy_theme_set",
            "Cambia el tema del escritorio Omarchy. Usa un nombre exacto de la lista de temas.",
            {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            lambda name: self.omarchy.run("theme_set", name=name),
        )
        self.tools.add(
            "omarchy_launch",
            "Abre una aplicación en Omarchy. Apps permitidas: browser, spotify, signal, discord, 1password, nautilus.",
            {
                "type": "object",
                "properties": {"app": {"type": "string"}},
                "required": ["app"],
            },
            lambda app: self.omarchy.run("launch", app=app),
        )
        self.tools.add(
            "omarchy_notify",
            "Muestra una notificación en el escritorio Omarchy.",
            {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            lambda text: self.omarchy.run("notify", text=text),
        )

    def _pending_file(self) -> Path:
        data_dir = getattr(self.settings, "data_dir", "/data")
        role = os.environ.get("AGENT_ROLE", "secretary").strip().lower() or "secretary"
        base = Path(data_dir) / "pending"
        base.mkdir(parents=True, exist_ok=True)
        return base / f"{role}.json"

    def _load_pending(self) -> dict[str, str]:
        try:
            return json.loads(self._pending_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_pending(self) -> None:
        # Atomic write so a crash mid-write never corrupts the pending store.
        fd, tmp = tempfile.mkstemp(dir=str(self._pending_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.pending, handle, ensure_ascii=False)
            os.replace(tmp, self._pending_path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def _propose_host(self, command: str, reason: str = "") -> dict:
        pending_id = secrets.token_hex(3)
        self.pending[pending_id] = command
        self._save_pending()
        return {
            "id": pending_id,
            "command": command,
            "reason": reason,
            "estado": f"pendiente de aprobación: /aprobar {pending_id}",
        }

    def _audit_path(self) -> Path:
        data_dir = getattr(self.settings, "data_dir", "/data")
        return Path(data_dir) / "audit.log"

    def _log_audit(self, note: str) -> None:
        role = os.environ.get("AGENT_ROLE", "secretary").strip().lower() or "secretary"
        ts = datetime.now(timezone.utc).isoformat()
        line = f"{ts} | {role} | {note}\n"
        with open(self._audit_path(), "a", encoding="utf-8") as handle:
            handle.write(line)

    def _execute_now(self, command: str, note: str = "") -> dict:
        """Redlining 'yellow' tier: runs immediately, no /aprobar, logged for review."""
        result = run_host(command)
        self._log_audit(f"auto-ejecutado: {command} (exit={result['exit']}) {note}".strip())
        return {
            "command": command,
            "executed": True,
            "exit": result["exit"],
            "stdout": result["stdout"],
            "stderr": result["stderr"],
        }

    def approve(self, pending_id: str) -> str:
        command = self.pending.pop(pending_id, None)
        if command is None:
            return f"No hay ningún comando pendiente con id {pending_id}."
        self._save_pending()
        result = run_host(command)
        return (
            f"Comando: {command}\n"
            f"exit={result['exit']}\n"
            f"STDOUT:\n{result['stdout']}\n"
            f"STDERR:\n{result['stderr']}"
        )

    def deny(self, pending_id: str) -> str:
        if self.pending.pop(pending_id, None) is None:
            return f"No hay ningún comando pendiente con id {pending_id}."
        self._save_pending()
        return f"Comando {pending_id} descartado."
