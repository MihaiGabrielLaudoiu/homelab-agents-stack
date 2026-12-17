from __future__ import annotations

import os
import subprocess

SSH_KEY = os.environ.get("HOST_SSH_KEY", "/secrets/host_key")
KNOWN_HOSTS = os.environ.get("HOST_SSH_KNOWN_HOSTS", "/secrets/known_hosts")
TARGET = os.environ.get("HOST_SSH_TARGET", "agent@host.docker.internal")


def run_host(command: str, timeout: int = 120) -> dict:
    import os

    env = {**os.environ, "HOME": "/tmp"}
    process = subprocess.run(
        [
            "ssh",
            "-i",
            SSH_KEY,
            "-o",
            "BatchMode=yes",
            "-o",
            f"UserKnownHostsFile={KNOWN_HOSTS}",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=10",
            TARGET,
            "bash",
            "-lc",
            command,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    return {
        "exit": process.returncode,
        "stdout": (process.stdout or "")[-32000:],
        "stderr": (process.stderr or "")[-32000:],
    }
