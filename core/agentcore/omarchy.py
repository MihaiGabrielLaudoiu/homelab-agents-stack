from __future__ import annotations

import base64
import os
import time
from pathlib import Path

import httpx


class OmarchyBridge:
    def __init__(self, url: str | None = None, token: str | None = None) -> None:
        self.url = (url or os.environ.get("CONTROL_URL", "http://control-api:8766")).rstrip("/")
        self.token = token or os.environ.get("CONTROL_TOKEN", "")
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def submit(self, kind: str, **args) -> str:
        response = httpx.post(
            f"{self.url}/jobs", headers=self.headers, json={"kind": kind, "args": args}, timeout=15
        )
        response.raise_for_status()
        return response.json()["id"]

    def wait(self, job_id: str, timeout: float = 25.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = httpx.get(f"{self.url}/jobs/{job_id}", headers=self.headers, timeout=15)
            response.raise_for_status()
            data = response.json()
            if data.get("status") == "done":
                return data.get("result", {})
            time.sleep(1)
        return {"error": "el escritorio no respondió a tiempo"}

    def run(self, kind: str, timeout: float = 25.0, **args) -> dict:
        try:
            return self.wait(self.submit(kind, **args), timeout=timeout)
        except httpx.HTTPError as exc:
            return {"error": f"puente Omarchy no disponible: {type(exc).__name__}"}

    def screenshot(self, timeout: float = 40.0) -> str:
        result = self.run("screenshot", timeout=timeout)
        data = result.get("base64")
        if not data:
            return ""
        target = Path(os.environ.get("SCREENSHOT_DIR", "/data/screenshots"))
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"desktop-{int(time.time())}.png"
        path.write_bytes(base64.b64decode(data))
        return str(path)
