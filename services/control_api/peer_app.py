"""HTTP bridge so the agents can talk to each other.

Each bot runs a tiny server on the agents network; the control API routes
POST /peer/<role> to the target's server and returns its reply.
"""
from __future__ import annotations

import json
import os
import threading
import uuid

import httpx
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROLE = os.environ.get("PEER_ROLE", "")
PORT = int(os.environ.get("PEER_PORT", "8770"))
DATA = Path(os.environ.get("AGENTS_DATA", "/data")) / "peer"
AGENT = None


def _handle_message(message: str) -> str:
    user_id = int(os.environ.get("PEER_USER_ID", "100000000"))
    prefix = os.environ.get("PEER_CONTEXT", "")
    text = f"{prefix}\n\n{message}" if prefix else message
    return AGENT.chat(user_id, text)


class Handler(BaseHTTPRequestHandler):
    server_version = "peer/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"role": ROLE, "ok": AGENT is not None})
        return self._send(404, {"error": "ruta desconocida"})

    def do_POST(self):
        if self.path.rstrip("/") != "/ask":
            return self._send(404, {"error": "ruta desconocida"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._send(400, {"error": "json inválido"})
        message = str(payload.get("message", ""))[:4000]
        try:
            reply = _handle_message(message)
        except Exception as exc:
            return self._send(500, {"error": f"{type(exc).__name__}: {exc}"})
        return self._send(200, {"reply": reply})


def serve(agent) -> None:
    global AGENT
    AGENT = agent
    DATA.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="peer-server")
    thread.start()
