from __future__ import annotations

import json
import os
import resource
import shutil
import subprocess
import time
from pathlib import Path

DATA = Path(os.environ.get("CYBER_DATA", "/data/cyber"))
JOBS = DATA / "jobs"
RESULTS = DATA / "results"
TIMEOUT = int(os.environ.get("CYBER_TIMEOUT", "120"))
MAX_OUTPUT = 64_000
POLL_SECONDS = 2

WORKDIR = "/home/student"
BASE_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": WORKDIR,
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "TERM": "dumb",
}


def apply_limits() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (TIMEOUT, TIMEOUT))
    resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (10 * 1024**2, 10 * 1024**2))
    resource.setrlimit(resource.RLIMIT_NPROC, (256, 256))


def _output(process: subprocess.CompletedProcess) -> dict:
    return {
        "exit": process.returncode,
        "stdout": (process.stdout or "")[-MAX_OUTPUT:],
        "stderr": (process.stderr or "")[-MAX_OUTPUT:],
    }


def run_job(job: dict) -> dict:
    mode = job.get("mode", "shell")
    task = str(job.get("task", ""))[:8000]
    if not task:
        return {"error": "tarea vacía"}

    if mode == "openhands":
        if shutil.which("openhands") is None:
            return {"error": "OpenHands no está instalado en esta imagen"}
        try:
            process = subprocess.run(
                ["openhands", "--headless", "-t", task, "--json"],
                capture_output=True,
                text=True,
                timeout=max(TIMEOUT, 900),
                preexec_fn=apply_limits,
                cwd=WORKDIR,
                env={**BASE_ENV, **{k: v for k, v in os.environ.items() if k.startswith(("LLM_", "OPENAI_"))}},
            )
        except subprocess.TimeoutExpired:
            return {"error": "timeout de OpenHands"}
        return _output(process)

    try:
        process = subprocess.run(
            ["/bin/bash", "-c", task],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            preexec_fn=apply_limits,
            cwd=WORKDIR,
            env=BASE_ENV,
        )
    except subprocess.TimeoutExpired:
        return {"error": f"timeout tras {TIMEOUT}s"}
    return _output(process)


def main() -> None:
    JOBS.mkdir(parents=True, exist_ok=True)
    RESULTS.mkdir(parents=True, exist_ok=True)
    while True:
        for path in sorted(JOBS.glob("*.json")):
            claimed = path.with_suffix(".running")
            try:
                path.rename(claimed)
            except OSError:
                continue
            result_path = RESULTS / (claimed.stem + ".json")
            try:
                job = json.loads(claimed.read_text())
                result = run_job(job)
            except Exception as exc:
                result = {"error": f"{type(exc).__name__}: {exc}"}
            result["finished_at"] = time.time()
            result_path.write_text(json.dumps(result, ensure_ascii=False))
            claimed.unlink(missing_ok=True)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
