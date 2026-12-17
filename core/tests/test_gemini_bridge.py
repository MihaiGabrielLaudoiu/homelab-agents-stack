from __future__ import annotations

from unittest import mock

from agentcore.browser import BrowserSession


def test_empty_prompt_is_rejected_without_touching_browser():
    session = BrowserSession()
    assert "error" in session.ask_gemini("   ")


def test_logged_out_session_returns_actionable_hint():
    session = BrowserSession()
    fake_page = mock.MagicMock()
    fake_page.url = "https://gemini.google.com/app"
    fake_page.inner_text.return_value = "Iniciar sesión Inicia sesión para continuar"
    with mock.patch.object(session, "_gemini_page", return_value=fake_page):
        result = session.ask_gemini("hola")
    assert result["error"].startswith("sesión de Gemini no iniciada")
    assert "8445" in result["hint"]


def test_logged_in_detection_reads_body():
    page = mock.MagicMock()
    page.inner_text.return_value = "Buenas tardes, usuario. Pregunta algo."
    assert BrowserSession._gemini_logged_in(page) is True

    page.inner_text.return_value = "Sign in to continue"
    assert BrowserSession._gemini_logged_in(page) is False


def test_delegate_tool_registered_without_network():
    from agentcore.tools import Registry
    from agentcore.toolkit import register_shared

    tools = Registry()
    fake = mock.MagicMock()
    fake.ask_gemini.return_value = {"ok": True, "answer": "resumen"}
    register_shared(tools, gemini=fake)
    assert any(spec["function"]["name"] == "delegate_to_gemini_web" for spec in tools.specs())
