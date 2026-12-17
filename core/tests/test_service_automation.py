from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from unittest import mock

import httpx
import pytest

from agentcore import health
from agentcore.agents import sysadmin as sysadmin_mod
from agentcore.agents.sysadmin import SysAdminAgent, demux_docker_logs, format_overview
from agentcore.config import Settings
from agentcore.service_catalog import CATALOG, ServiceCatalog, service_command

PROXY = "http://proxy.test"
LOGS_MARKER = "/logs"


def frame(stream: int, text: str) -> bytes:
    payload = text.encode()
    return bytes([stream, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


def logs_response(*lines: tuple[int, str]) -> httpx.Response:
    body = b"".join(frame(stream, line) for stream, line in lines)
    return httpx.Response(200, content=body, request=httpx.Request("GET", PROXY))


DEFAULT_LOGS = [(1, "2026-10-20T01:00:00.000Z app log\n")]


def fake_proxy(containers: list[dict], log_lines: list[tuple[int, str]] | None = None):
    """Return an httpx.get replacement backed by `containers` and canned logs."""
    log_lines = DEFAULT_LOGS if log_lines is None else log_lines

    def fake_get(url, *args, **kwargs):
        if "proxy.test" not in str(url):
            raise AssertionError(f"host HTTP call in test: {url}")
        url = str(url)
        if url.endswith("/containers/json?all=1"):
            return httpx.Response(
                200, json=containers, request=httpx.Request("GET", url)
            )
        if LOGS_MARKER in url:
            return logs_response(*log_lines)
        raise AssertionError(f"unexpected URL {url}")

    return fake_get


@pytest.fixture
def proxy(monkeypatch):
    """(containers) -> installs a hermetic socket proxy on httpx.get."""
    def install(containers: list[dict], log_lines=None):
        monkeypatch.setattr(httpx, "get", fake_proxy(containers, log_lines))
        # Agent instances built after this call talk to the fake proxy too.
        monkeypatch.setattr(sysadmin_mod, "DOCKER_API", PROXY)
        return containers
    return install


def docker(entries: dict[str, tuple[str, str]]) -> list[dict]:
    return [
        {"Names": [f"/{name}"], "State": state, "Status": status}
        for name, (state, status) in entries.items()
    ]


def make_agent(containers: list[dict]) -> SysAdminAgent:
    settings = Settings(
        deepseek_api_key="test",
        deepseek_base_url="http://localhost:1",
        model_main="m",
        model_deep="m",
        daily_budget_usd=1.0,
        groq_api_key="",
        groq_base_url="",
        stt_model="",
        telegram_token_secretary="",
        telegram_token_finance="",
        telegram_token_sysadmin="",
        allowed_user_ids=frozenset(),
        firefly_url="",
        firefly_token="",
        data_dir=tempfile.mkdtemp(),
        tz="Europe/Madrid",
    )
    return SysAdminAgent(settings)


# --- catalog ---------------------------------------------------------------


def test_unknown_containers_are_unclassified_and_read_only(proxy):
    proxy(docker({"komf": ("running", "Up 1 hour"), "mystery": ("exited", "Exited (1)")}))
    services = {s["id"]: s for s in ServiceCatalog(PROXY).get_services()}
    assert services["mystery"]["classified"] is False
    assert services["mystery"]["group"] == "unclassified"
    assert services["mystery"]["safe_actions"] == ["status", "logs"]
    assert services["mystery"]["state"] == "exited"
    assert services["komf"]["classified"] is True
    assert "restart" in services["komf"]["safe_actions"]


def test_catalog_marks_known_critical_services(proxy):
    proxy(docker({}))
    services = {s["id"]: s for s in ServiceCatalog(PROXY).get_services()}
    for name in ("nextcloud", "mariadb", "tailscale", "cloudflared", "adguard", "duplicati"):
        assert services[name]["dangerous_stop"] is True, name
    assert services["mariadb"]["state"] == "absent"
    assert services["agents-watchdog.timer"]["kind"] == "systemd"
    assert services["agents-watchdog.timer"]["safe_actions"] == ["status"]


def test_catalog_survives_docker_down(monkeypatch):
    monkeypatch.setattr(httpx, "get", mock.Mock(side_effect=httpx.ConnectError("x")))
    services = {s["id"]: s for s in ServiceCatalog(PROXY).get_services()}
    assert len(services) >= len(CATALOG)


def test_service_command_only_builds_allowlisted_commands():
    entry = {"id": "komf", "kind": "docker", "classified": True, "dangerous_stop": False}
    assert service_command(entry, "restart") == "docker restart komf"
    assert service_command(entry, "rm") is None
    assert service_command(entry, "exec") is None
    critical = {**entry, "dangerous_stop": True}
    assert service_command(critical, "stop") is None
    assert service_command(critical, "stop", force=True) == "docker stop komf"
    assert service_command({**entry, "classified": False}, "restart") is None
    systemd = {"id": "x.timer", "kind": "systemd", "classified": True, "dangerous_stop": False}
    assert service_command(systemd, "restart") is None


# --- logs demux ------------------------------------------------------------


def test_demux_strips_frame_headers():
    raw = frame(1, "2026-10-20T01:00:00Z hello\n") + frame(2, "2026-10-20T01:00:01Z warning\n")
    assert demux_docker_logs(raw) == "2026-10-20T01:00:00Z hello\n2026-10-20T01:00:01Z warning"


def test_demux_plain_stream_is_unchanged():
    assert demux_docker_logs(b"plain log line\n") == "plain log line\n"


def test_demux_drops_truncated_trailing_frame():
    raw = frame(1, "complete\n") + frame(1, "partial")[:11]
    assert demux_docker_logs(raw) == "complete"


# --- overview --------------------------------------------------------------


def test_overview_is_compact_and_lists_groups(proxy):
    proxy(docker({"komf": ("running", "Up"), "mystery": ("running", "Up")}))
    text = format_overview(ServiceCatalog(PROXY).get_services())
    lines = text.splitlines()
    assert len(lines) <= 40
    assert "Servicios:" in text
    assert "unclassified" in text and "mystery" in text


# --- approval gate ---------------------------------------------------------


def test_propose_service_action_executes_immediately_for_safe_services(proxy):
    """Redlining: a non-critical service (dangerous_stop=False) runs right away,
    no /aprobar, and the action lands in the audit log."""
    proxy(docker({"komf": ("running", "Up 1 hour")}))
    agent = make_agent(docker({"komf": ("running", "Up 1 hour")}))

    with mock.patch("agentcore.ops.run_host", return_value={"exit": 0, "stdout": "komf\n", "stderr": ""}) as run:
        result = agent.propose_service_action("komf", "restart")

    run.assert_called_once_with("docker restart komf")
    assert "refused" not in result
    assert result["executed"] is True
    assert result["exit"] == 0
    assert agent.pending == {}

    audit = (Path(agent.settings.data_dir) / "audit.log").read_text()
    assert "komf" in audit and "restart" in audit


def test_propose_service_action_pending_then_approve_for_dangerous_service(proxy):
    """Redlining: a critical service (dangerous_stop=True) still needs /aprobar
    even with force=True — only the refusal is lifted, not the approval gate."""
    mariadb = docker({"mariadb": ("running", "Up (healthy)")})
    proxy(mariadb)
    agent = make_agent(mariadb)
    proposal = agent.propose_service_action("mariadb", "restart", force=True)
    assert "refused" not in proposal
    pending_id = proposal["id"]
    assert proposal["command"] == "docker restart mariadb"
    assert f"/aprobar {pending_id}" in proposal["estado"]
    assert agent.pending == {pending_id: "docker restart mariadb"}

    with mock.patch("agentcore.ops.run_host", return_value={"exit": 0, "stdout": "mariadb\n", "stderr": ""}) as run:
        result = agent.approve(pending_id)
    run.assert_called_once_with("docker restart mariadb")
    assert "exit=0" in result
    assert agent.pending == {}


def test_propose_refuses_unknown_service(proxy):
    proxy(docker({}))
    agent = make_agent(docker({}))
    proposal = agent.propose_service_action("not-a-service", "restart")
    assert proposal["refused"] is True
    assert agent.pending == {}


def test_propose_refuses_unclassified_container(proxy):
    proxy(docker({"mystery": ("running", "Up")}))
    agent = make_agent(docker({"mystery": ("running", "Up")}))
    proposal = agent.propose_service_action("mystery", "restart")
    assert proposal["refused"] is True
    assert agent.pending == {}


def test_propose_requires_force_for_critical_stop(proxy):
    mariadb = docker({"mariadb": ("running", "Up (healthy)")})
    proxy(mariadb)
    agent = make_agent(mariadb)
    proposal = agent.propose_service_action("mariadb", "stop")
    assert proposal["refused"] is True
    assert "force=true" in proposal["error"]
    assert agent.pending == {}

    forced = agent.propose_service_action("mariadb", "stop", force=True)
    assert forced["command"] == "docker stop mariadb"
    assert len(agent.pending) == 1


def test_propose_rejects_systemd_and_bad_actions(proxy):
    proxy(docker({}))
    agent = make_agent(docker({}))
    assert agent.propose_service_action("agents-watchdog.timer", "restart")["refused"] is True
    assert agent.propose_service_action("komf", "rm")["refused"] is True
    assert agent.pending == {}


def test_deny_discards_pending(proxy):
    # komf is non-critical now: it would auto-execute, so there'd be nothing to
    # deny. Use a dangerous service (still gated) to exercise deny().
    mariadb = docker({"mariadb": ("running", "Up (healthy)")})
    proxy(mariadb)
    agent = make_agent(mariadb)
    pending_id = agent.propose_service_action("mariadb", "restart", force=True)["id"]
    agent.deny(pending_id)
    assert agent.pending == {}


# --- service health --------------------------------------------------------


def test_service_health_demuxes_logs_from_proxy(proxy):
    komf = docker({"komf": ("running", "Up 1 hour")})
    proxy(komf, [(1, "2026-10-20T01:00:00.000Z line one\n"), (2, "2026-10-20T01:00:01.000Z err line\n")])
    agent = make_agent(komf)
    with mock.patch.object(sysadmin_mod.httpx, "get", wraps=httpx.get) as get:
        report = agent.service_health("komf")
    assert "line one" in report["logs"] and "err line" in report["logs"]
    assert "\x01" not in report["logs"] and "\x00" not in report["logs"]
    assert report["source"] == "socket proxy"
    params = get.call_args.kwargs["params"]
    assert params == {"stdout": 1, "stderr": 1, "tail": 30, "timestamps": 1}
    assert get.call_args.args[0].endswith("/containers/komf/logs")


def test_service_health_falls_back_to_ssh_when_proxy_fails(proxy):
    komf = docker({"komf": ("running", "Up")})
    proxy(komf)
    agent = make_agent(komf)

    def only_containers(url, *args, **kwargs):
        if LOGS_MARKER in str(url):
            raise httpx.ConnectError("proxy down")
        return fake_proxy(komf)(url)

    with mock.patch.object(sysadmin_mod.httpx, "get", side_effect=only_containers), mock.patch.object(
        sysadmin_mod, "run_host", return_value={"exit": 0, "stdout": "ssh log\n", "stderr": ""}
    ):
        report = agent.service_health("komf")
    assert report["logs"] == "ssh log"
    assert report["source"] == "ssh"
    assert "socket_proxy_error" in report


def test_service_health_unknown(proxy):
    proxy(docker({}))
    agent = make_agent(docker({}))
    assert "error" in agent.service_health("nope")


# --- health bundle ---------------------------------------------------------


def test_timers_parser():
    out = (
        "Tue 2026-10-20 04:48:38 CEST 3min 38s Tue 2026-10-20 04:43:20 CEST 1min 39s ago "
        "agents-watchdog.timer agents-watchdog.service\n"
        "Wed 2026-10-21 02:00:00 CEST 21h Tue 2026-10-20 02:00:01 CEST 23h ago "
        "daily-reboot.timer daily-reboot.service"
    )
    timers = health.parse_timers(out)
    assert [t["unit"] for t in timers] == ["agents-watchdog.timer", "daily-reboot.timer"]


def test_collect_health_structure(proxy, tmp_path):
    proxy(docker({"komf": ("running", "Up")}))
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/meminfo").write_text("MemTotal: 16000000 kB\nMemAvailable: 12000000 kB\n")
    dup_dir = tmp_path / health.DUPLICATI_DIR
    dup_dir.mkdir(parents=True)
    (dup_dir / "old.aes").write_text("x")
    old = time.time() - 3600 * 24 * 5
    os.utime(dup_dir / "old.aes", (old, old))

    with mock.patch.object(
        health, "_http", return_value={"reachable": True, "status_code": 200, "elapsed_ms": 5}
    ) as http_mock, mock.patch.object(
        health, "run_host", return_value={"exit": 0, "stdout": "", "stderr": ""}
    ):
        bundle = health.collect_health(host_root=tmp_path, docker_api="http://proxy.test")

    assert bundle["containers"] == {"komf": {"state": "running", "status": "Up"}}
    assert bundle["memory"]["used_pct"] == 25.0
    assert bundle["duplicati"]["fresh"] is False
    assert bundle["duplicati"]["newest_file"] == "old.aes"
    timers = bundle["systemd_timers"]
    assert "count" in timers or "error" in timers
    assert http_mock.call_count == 2

    summary = health.summarize(bundle)
    assert "Duplicati: ATRASADO" in summary
    assert "1/1 en marcha" in summary


def test_collect_health_reports_errors_without_raising(monkeypatch, tmp_path):
    monkeypatch.setattr(httpx, "get", mock.Mock(side_effect=httpx.ConnectError("x")))
    with mock.patch.object(
        health, "_http", return_value={"reachable": False, "error": "boom"}
    ), mock.patch.object(
        health, "run_host", return_value={"exit": 255, "stdout": "", "stderr": "ssh: no route"}
    ):
        bundle = health.collect_health(host_root=tmp_path, docker_api="http://proxy.test")
    assert "error" in bundle["containers"]
    assert "error" in bundle["memory"]
    assert "error" in bundle["duplicati"]
    timers = bundle["systemd_timers"]
    assert "count" in timers or "error" in timers
    assert "ERROR" in health.summarize(bundle)
