from __future__ import annotations

import json

import httpx
import os
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA = Path(os.environ.get("CONTROL_DATA", "/data/control"))
JOBS = DATA / "jobs"
RESULTS = DATA / "results"
TOKEN = os.environ.get("CONTROL_TOKEN", "")
PORT = int(os.environ.get("CONTROL_PORT", "8766"))


def _load(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


class Handler(BaseHTTPRequestHandler):
    server_version = "control-api/1.0"

    def log_message(self, fmt, *args):
        pass

    def _auth(self) -> bool:
        return TOKEN and self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def _send(self, code: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length))

    def do_POST(self):
        if self.path.startswith("/peer/"):
            role = self.path.split("/")[2]
            payload = self._body()
            port = {"secretary": 8770, "finance": 8771, "sysadmin": 8772}.get(role)
            if port is None:
                return self._send(404, {"error": "agente desconocido"})
            try:
                reply = httpx.post(
                    f"http://agents-{role}:{port}/ask",
                    json={"message": payload.get("message", "")},
                    timeout=180,
                )
                reply.raise_for_status()
                return self._send(200, reply.json())
            except httpx.HTTPError as exc:
                return self._send(502, {"error": f"{role} no responde: {type(exc).__name__}"})
        if not self._auth():
            return self._send(401, {"error": "no autorizado"})
        if self.path == "/jobs":
            payload = self._body()
            job_id = uuid.uuid4().hex[:12]
            job = {
                "id": job_id,
                "kind": payload.get("kind", ""),
                "args": payload.get("args", {}),
                "status": "pending",
                "created": time.time(),
            }
            JOBS.mkdir(parents=True, exist_ok=True)
            (JOBS / f"{job_id}.json").write_text(json.dumps(job, ensure_ascii=False))
            return self._send(201, {"id": job_id})
        if self.path.startswith("/jobs/") and self.path.endswith("/result"):
            job_id = self.path.split("/")[2]
            payload = self._body()
            RESULTS.mkdir(parents=True, exist_ok=True)
            (RESULTS / f"{job_id}.json").write_text(
                json.dumps({"result": payload, "finished": time.time()}, ensure_ascii=False)
            )
            job_path = JOBS / f"{job_id}.json"
            job = _load(job_path, {})
            job["status"] = "done"
            job_path.write_text(json.dumps(job, ensure_ascii=False))
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "ruta desconocida"})

    def do_GET(self):
        if not self._auth():
            return self._send(401, {"error": "no autorizado"})
        if self.path == "/jobs/next":
            JOBS.mkdir(parents=True, exist_ok=True)
            for path in sorted(JOBS.glob("*.json")):
                job = _load(path, {})
                if job.get("status") == "pending":
                    job["status"] = "running"
                    job["taken"] = time.time()
                    path.write_text(json.dumps(job, ensure_ascii=False))
                    return self._send(200, job)
            return self._send(204, {})
        if self.path.startswith("/jobs/"):
            job_id = self.path.split("/")[2]
            job = _load(JOBS / f"{job_id}.json", {})
            result = _load(RESULTS / f"{job_id}.json", {})
            return self._send(200, {"job": job, "result": result.get("result")})
        return self._send(404, {"error": "ruta desconocida"})


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
