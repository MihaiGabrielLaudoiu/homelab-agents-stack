from __future__ import annotations

import tempfile
from pathlib import Path
from unittest import mock

from agentcore import skills
from agentcore.agents.secretary import Secretary
from agentcore.config import Settings


def make_agent() -> Secretary:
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
    return Secretary(settings)


def test_install_python_package_executes_without_approval_and_audits(monkeypatch):
    monkeypatch.setenv("AGENT_ROLE", "secretary")
    agent = make_agent()
    proc = mock.Mock(returncode=0, stdout="Successfully installed pypdf2\n", stderr="")

    with mock.patch("agentcore.skills.subprocess.run", return_value=proc):
        result = agent._install_python_package("pypdf2", reason="leer PDFs mejor")

    assert "refused" not in result
    assert result["executed"] is True
    assert agent.pending == {}  # yellow tier: nunca pasa por /aprobar

    req = skills._requirements_path(agent.settings.data_dir).read_text()
    assert "pypdf2" in req

    # Critical fix: sysadmin shares the same /data volume but must never see
    # secretary's installs on its own restart.
    monkeypatch.setenv("AGENT_ROLE", "sysadmin")
    assert skills.install_extra_requirements(agent.settings.data_dir) is None

    audit = Path(agent.settings.data_dir, "audit.log").read_text()
    assert "pip install pypdf2" in audit
    assert "leer PDFs mejor" in audit


def test_install_python_package_bad_name_is_refused_and_audited():
    agent = make_agent()
    result = agent._install_python_package("pypdf2; rm -rf /")
    assert result["refused"] is True
    audit = Path(agent.settings.data_dir, "audit.log").read_text()
    assert "pip install pypdf2; rm -rf /" in audit


def test_set_preference_persists_and_is_audited():
    agent = make_agent()
    result = agent._set_preference("voice_default", True)
    assert result == {"saved": True, "key": "voice_default", "value": True}

    from agentcore import preferences

    assert preferences.get(agent.settings.data_dir, "secretary") == {"voice_default": True}
    audit = Path(agent.settings.data_dir, "audit.log").read_text()
    assert "preferencia voice_default=True" in audit


def test_set_preference_rejects_unknown_key():
    agent = make_agent()
    result = agent._set_preference("borrar_disco", True)
    assert result["refused"] is True
