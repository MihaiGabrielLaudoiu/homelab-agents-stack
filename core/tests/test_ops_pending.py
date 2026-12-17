from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agentcore.ops import OpsMixin
from agentcore.tools import Registry


class _Harness(OpsMixin):
    """Minimal host for OpsMixin: just the attributes init_ops needs."""

    def __init__(self, data_dir: str) -> None:
        self.settings = SimpleNamespace(data_dir=data_dir)
        self.tools = Registry()
        self.init_ops()


def test_pending_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "sysadmin")

    agent = _Harness(str(tmp_path))
    proposal = agent._propose_host("echo hola", reason="prueba")
    pid = proposal["id"]
    assert pid in agent.pending

    # Simulate a bot restart: a brand-new instance must reload the pending store.
    reborn = _Harness(str(tmp_path))
    assert reborn.pending.get(pid) == "echo hola"


def test_deny_persists_removal(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "sysadmin")

    agent = _Harness(str(tmp_path))
    pid = agent._propose_host("echo x")["id"]
    agent.deny(pid)

    reborn = _Harness(str(tmp_path))
    assert pid not in reborn.pending
    assert reborn.deny(pid).startswith("No hay")


def test_execute_now_runs_and_logs_without_pending(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "sysadmin")
    agent = _Harness(str(tmp_path))

    with mock.patch("agentcore.ops.run_host", return_value={"exit": 0, "stdout": "ok\n", "stderr": ""}) as run:
        result = agent._execute_now("docker restart komf", note="[servicio komf] restart")

    run.assert_called_once_with("docker restart komf")
    assert result == {
        "command": "docker restart komf",
        "executed": True,
        "exit": 0,
        "stdout": "ok\n",
        "stderr": "",
    }
    assert agent.pending == {}

    audit = (tmp_path / "audit.log").read_text()
    assert "sysadmin" in audit
    assert "docker restart komf" in audit
    assert "[servicio komf] restart" in audit


def test_pending_isolated_per_role(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "sysadmin")
    sysadmin = _Harness(str(tmp_path))
    pid = sysadmin._propose_host("echo solo-sysadmin")["id"]

    # A different role sharing the same /data must not see sysadmin's pending.
    monkeypatch.setenv("AGENT_ROLE", "finance")
    finance = _Harness(str(tmp_path))
    assert pid not in finance.pending
