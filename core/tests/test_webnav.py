from __future__ import annotations

from unittest import mock

from agentcore.browser import BrowserSession
from agentcore.tools import Registry
from agentcore.webnav import register_browser


def test_browser_tools_registered_for_every_role():
    for role in ("secretary", "finance", "sysadmin"):
        tools = Registry()
        register_browser(tools, session=mock.MagicMock(), role=role)
        names = {spec["function"]["name"] for spec in tools.specs()}
        assert {"browser_open", "browser_snapshot", "browser_click", "browser_type",
                "browser_scroll", "browser_press_key", "browser_extract_text"} <= names


def test_click_accepts_ref_and_routes_to_session():
    session = mock.MagicMock()
    session.click_ref.return_value = "[e1] button \"Ok\""
    tools = Registry()
    register_browser(tools, session=session)
    out = tools.call("browser_click", '{"ref": "e1"}')
    assert "e1" in out


def test_open_rejects_non_http_urls():
    session = mock.MagicMock()
    tools = Registry()
    register_browser(tools, session=session)
    out = tools.call("browser_open", '{"url": "file:///etc/passwd"}')
    assert "error" in out


def test_overlay_script_defines_cursor_helper():
    from agentcore.browser import AGENT_OVERLAY_JS

    assert "__agentMoveCursor" in AGENT_OVERLAY_JS
    assert "__agent_cursor" in AGENT_OVERLAY_JS


def test_ref_resolution_prefers_snapshot_refs():
    session = BrowserSession()
    page = mock.MagicMock()
    page.query_selector.return_value = "handle"
    handle, selector = session._resolve(page, "e7")
    assert handle == "handle"
    assert page.query_selector.call_args[0][0].endswith('"e7"]')

    handle2, selector2 = session._resolve(page, "#login")
    assert handle2 is None and selector2 == "#login"
