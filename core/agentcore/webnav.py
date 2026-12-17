"""Browser tools shared by every agent (Playwright-MCP style with a visible cursor).

The bot sees a compact list of `[e1]`, `[e2]` references instead of a raw DOM,
and the human watching noVNC on :6080 sees a red pointer and highlight on the
element being used.
"""

from __future__ import annotations

from agentcore.browser import BrowserSession


def register_browser(tools, session: BrowserSession | None = None, role: str = "agent") -> None:
    get_session = (lambda: session) if session is not None else BrowserSession
    cache: dict[str, BrowserSession] = {}

    def browser() -> BrowserSession:
        if "session" not in cache:
            cache["session"] = get_session() if session is not None else BrowserSession()
        return cache["session"]

    tools.add(
        "browser_open",
        "Abre una URL en el navegador compartido y devuelve los elementos interactivos como [e1], [e2]…",
        {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        lambda url: _open(browser(), url),
    )
    tools.add(
        "browser_snapshot",
        "Lista los elementos interactivos de la página actual ([e1] botón Login, [e2] campo Buscar…).",
        {"type": "object", "properties": {}},
        lambda: browser().snapshot_refs(),
    )
    tools.add(
        "browser_click",
        "Hace clic en un elemento: pasa 'e3' del snapshot o un selector/texto CSS.",
        {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]},
        lambda ref: browser().click_ref(ref),
    )
    tools.add(
        "browser_type",
        "Escribe en un campo ('e2' o selector). Por defecto pulsa Enter.",
        {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "text": {"type": "string"},
                "press_enter": {"type": "boolean"},
            },
            "required": ["ref", "text"],
        },
        lambda ref, text, press_enter=True: browser().type_ref(ref, text, press_enter),
    )
    tools.add(
        "browser_scroll",
        "Desplaza la página arriba o abajo.",
        {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["down", "up"]},
                "amount": {"type": "integer"},
            },
        },
        lambda direction="down", amount=600: browser().scroll(direction, amount),
    )
    tools.add(
        "browser_press_key",
        "Pulsa una tecla (Enter, Escape, PageDown…).",
        {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]},
        lambda key: browser().press_key(key),
    )
    tools.add(
        "browser_extract_text",
        "Extrae el texto visible de la página actual en limpio.",
        {"type": "object", "properties": {}},
        lambda: browser().extract_text(),
    )
    tools.add(
        "browser_screenshot",
        "Guarda una captura de la página actual.",
        {"type": "object", "properties": {}},
        lambda: browser().screenshot(f"{role}.png"),
    )


def _open(session: BrowserSession, url: str) -> str:
    if not url.startswith(("http://", "https://")):
        return "error: la URL debe empezar por http:// o https://"
    try:
        session.open(url)
    except Exception as exc:
        return f"error al abrir la página: {type(exc).__name__}: {exc}"
    return session.snapshot_refs()
