from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from playwright.sync_api import sync_playwright

AGENT_OVERLAY_JS = """
(() => {
  if (window.__agentOverlay) return;
  window.__agentOverlay = true;
  const style = document.createElement('style');
  style.textContent = `
    #__agent_cursor{position:fixed;width:22px;height:22px;z-index:2147483647;pointer-events:none;
      transition:transform .35s cubic-bezier(.2,.8,.2,1),opacity .2s;opacity:0}
    #__agent_cursor::before{content:'';position:absolute;left:0;top:0;border-left:12px solid #ff3b30;
      border-bottom:12px solid transparent;filter:drop-shadow(0 0 3px rgba(0,0,0,.6))}
    .__agent_hl{outline:3px solid #ff3b30 !important;outline-offset:2px !important;
      box-shadow:0 0 0 6px rgba(255,59,48,.25) !important;transition:outline .15s}
    .__agent_hl::after{content:attr(data-agent-ref);position:absolute;transform:translateY(-120%);
      background:#ff3b30;color:#fff;font:600 11px monospace;padding:1px 5px;border-radius:3px;z-index:2147483647}
  `;
  document.documentElement.appendChild(style);
  const cursor = document.createElement('div');
  cursor.id = '__agent_cursor';
  document.documentElement.appendChild(cursor);
  window.__agentMoveCursor = function (el) {
    if (!el) return;
    el.scrollIntoView({behavior: 'smooth', block: 'center'});
    const r = el.getBoundingClientRect();
    cursor.style.opacity = '1';
    cursor.style.transform = `translate(${r.left + r.width / 2 - 6}px, ${r.top + r.height / 2 - 6}px)`;
    document.querySelectorAll('.__agent_hl').forEach((n) => n.classList.remove('__agent_hl'));
    el.classList.add('__agent_hl');
    setTimeout(() => { cursor.style.opacity = '0'; }, 1400);
  };
})();
"""

INTERACTIVE_SELECTOR = "a, button, input, textarea, select, [role=button], [role=link], [contenteditable=true]"



class BrowserSession:
    """Persistent Playwright session attached to the shared Chromium over CDP.

    All work runs on one dedicated thread because the sync Playwright API is
    not thread-safe and the bot calls tools from a thread pool.
    """

    def __init__(self, cdp_url: str | None = None, screenshot_dir: str | None = None) -> None:
        self.cdp_url = cdp_url or os.environ.get("BROWSER_CDP", "http://172.30.0.10:9222")
        self.screenshot_dir = Path(screenshot_dir or os.environ.get("SCREENSHOT_DIR", "/data/screenshots"))
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="browser")
        self._lock = threading.Lock()
        self._playwright = None
        self._browser = None
        self._page = None

    def _page_sync(self):
        """Attach to the shared Chrome, but never hijack the user's own tab.

        The owner may keep Gemini open in the browser; navigating that tab would wipe
        their session mid-thought. So the agent works in a dedicated tab and only
        reuses a page that is clearly its own.
        """
        if self._browser is None:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.connect_over_cdp(self.cdp_url)
            contexts = self._browser.contexts
            context = contexts[0] if contexts else self._browser.new_context()
            self._context = context
            agent_page = None
            for page in context.pages:
                url = page.url or ""
                if url in ("about:blank", "") or "duckduckgo" in url or "example.com" in url:
                    agent_page = page
                    break
            self._page = agent_page or context.new_page()
            self._page.set_default_timeout(20000)
        return self._page

    def _fresh_page(self):
        """A new tab for a fresh navigation, leaving the user's tabs untouched."""
        page = self._page_sync()
        self._context = page.context
        new_page = self._context.new_page()
        new_page.set_default_timeout(20000)
        self._page = new_page
        return new_page

    def _run(self, action):
        return self._executor.submit(self._locked, action).result(timeout=120)

    def _locked(self, action):
        with self._lock:
            return action()

    @staticmethod
    def _snapshot(page, max_chars: int = 12000) -> str:
        try:
            text = page.locator("body").aria_snapshot()
        except Exception:
            text = page.inner_text("body")
        return text[:max_chars]

    def open(self, url: str) -> str:
        def action():
            page = self._fresh_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(700)
            return self._snapshot_refs(page)

        return self._run(action)

    def snapshot(self) -> str:
        return self._run(lambda: self._snapshot(self._page_sync()))

    def click(self, selector: str) -> str:
        def action():
            page = self._page_sync()
            page.click(selector, timeout=15000)
            page.wait_for_timeout(500)
            return self._snapshot(page)

        return self._run(action)

    def type_text(self, selector: str, text: str, submit: bool = False) -> str:
        def action():
            page = self._page_sync()
            page.fill(selector, text)
            if submit:
                page.press(selector, "Enter")
                page.wait_for_timeout(1200)
            return self._snapshot(page)

        return self._run(action)

    def screenshot(self, name: str = "shot.png") -> str:
        def action():
            self.screenshot_dir.mkdir(parents=True, exist_ok=True)
            path = self.screenshot_dir / name
            self._page_sync().screenshot(path=str(path), full_page=False)
            return str(path)

        return self._run(action)

    def url(self) -> str:
        return self._run(lambda: self._page_sync().url)

    # -- Gemini Web as a free, huge-context coprocessor -------------------

    GEMINI_URL = "https://gemini.google.com/app"

    def _gemini_page(self):
        """Return the Gemini tab, reusing the logged-in profile when possible."""
        page = self._page_sync()
        context = page.context
        for candidate in context.pages:
            if "gemini.google.com" in (candidate.url or ""):
                return candidate
        page.goto(self.GEMINI_URL, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        return page

    @staticmethod
    def _gemini_logged_in(page) -> bool:
        try:
            body = page.inner_text("body", timeout=8000).lower()
        except Exception:
            return False
        markers = ("iniciar sesión", "sign in", "inicia sesión")
        return not any(marker in body[:4000] for marker in markers)

    @staticmethod
    def _select_gemini_pro(page) -> str:
        """Pick the most capable model available (Pro / Thinking / Deep Research)."""
        try:
            trigger = page.locator(
                "button:has-text('Flash'), button:has-text('Pro'), [aria-label*='modelo'], [aria-label*='model']"
            ).first
            if not trigger.count():
                return "sin selector de modelo"
            trigger.click(timeout=5000)
            page.wait_for_timeout(900)
            for label in ("Pro", "Thinking", "Razonamiento", "Deep Research", "2.5 Pro", "3 Pro"):
                option = page.locator(f"[role=menuitem]:has-text('{label}'), li:has-text('{label}')").first
                if option.count() and option.is_visible():
                    option.click(timeout=5000)
                    page.wait_for_timeout(800)
                    return f"modelo: {label}"
            page.keyboard.press("Escape")
        except Exception as exc:
            return f"no se pudo cambiar el modelo ({type(exc).__name__})"
        return "selector abierto sin opción Pro"

    def ask_gemini(self, prompt: str, context_text: str = "", wait_seconds: int = 90) -> dict:
        """Send a prompt to Gemini Web and return its answer.

        The browser profile must already be signed in (log in once through
        noVNC on :8445). No API key, no token cost on our side.
        """
        prompt = (prompt or "").strip()
        if not prompt:
            return {"error": "prompt vacío"}

        def action():
            page = self._gemini_page()
            model_note = self._select_gemini_pro(page)
            if not self._gemini_logged_in(page):
                return {
                    "error": "sesión de Gemini no iniciada",
                    "hint": "Entra en http://localhost:8445 (o tu host noVNC) e inicia sesión en gemini.google.com.",
                    "model": model_note,
                }

            box = None
            for selector in (
                'div[contenteditable="true"]',
                "rich-textarea div[contenteditable='true']",
                "textarea",
            ):
                try:
                    candidate = page.locator(selector).last
                    if candidate.count() and candidate.is_visible():
                        box = candidate
                        break
                except Exception:
                    continue
            if box is None:
                return {"error": "no encuentro el cuadro de texto de Gemini", "url": page.url}

            payload = prompt if not context_text else f"{prompt}\n\n---\n{context_text[:60000]}"
            box.click()
            page.keyboard.insert_text(payload[:100000])
            page.wait_for_timeout(300)
            page.keyboard.press("Enter")

            deadline = wait_seconds * 1000
            waited = 0
            previous = ""
            stable = 0
            answer = ""
            while waited < deadline:
                page.wait_for_timeout(1500)
                waited += 1500
                try:
                    answer = page.inner_text("body", timeout=5000)
                except Exception:
                    continue
                if answer == previous and len(answer) > 200:
                    stable += 1
                    if stable >= 2:
                        break
                else:
                    stable = 0
                previous = answer

            # Keep only the tail: the page includes the whole conversation.
            tail = answer[-4000:] if answer else ""
            return {"ok": True, "url": page.url, "model": model_note, "answer": tail}

        return self._run(action)

    # -- Playwright-MCP style interaction ----------------------------------

    def _inject_overlay(self, page) -> None:
        try:
            page.evaluate(AGENT_OVERLAY_JS)
        except Exception:
            pass

    @staticmethod
    def _label(element) -> str:
        try:
            text = (element.inner_text() or "").strip()
        except Exception:
            text = ""
        if not text:
            try:
                text = element.get_attribute("aria-label") or element.get_attribute("placeholder") or ""
            except Exception:
                text = ""
        if not text:
            try:
                text = element.get_attribute("name") or element.get_attribute("id") or ""
            except Exception:
                text = ""
        return " ".join(text.split())[:60]

    def _snapshot_refs(self, page, max_elements: int = 60) -> str:
        """Tag visible interactive elements as e1..eN and return a compact list."""
        self._inject_overlay(page)
        try:
            handles = page.query_selector_all(INTERACTIVE_SELECTOR)
        except Exception:
            handles = []
        lines = []
        index = 0
        for handle in handles:
            if index >= max_elements:
                break
            try:
                if not handle.is_visible():
                    continue
                tag = (handle.evaluate("el => el.tagName.toLowerCase()") or "").strip()
                ref = f"e{index + 1}"
                handle.evaluate("(el, ref) => el.setAttribute('data-agent-ref', ref)", ref)
                role = tag if tag in {"button", "input", "textarea", "select", "a"} else "element"
                label = self._label(handle)
                if not label and not handle.is_enabled():
                    continue
                lines.append(f'[{ref}] {role} "{label}"')
                index += 1
            except Exception:
                continue
        try:
            text = page.inner_text("body", timeout=5000)
        except Exception:
            text = ""
        condensed = " ".join(text.split())[:1500]
        return "ELEMENTOS\n" + ("\n".join(lines) if lines else "(ninguno)") + "\n\nTEXTO\n" + condensed

    def _resolve(self, page, ref_or_selector: str):
        """Accept an `e12` ref from the snapshot or a CSS/text selector."""
        value = (ref_or_selector or "").strip()
        if value.startswith("e") and value[1:].isdigit():
            handle = page.query_selector(f'[data-agent-ref="{value}"]')
            if handle is not None:
                return handle, value
        return None, value

    def snapshot_refs(self) -> str:
        def action():
            page = self._page_sync()
            return self._snapshot_refs(page)

        return self._run(action)

    def click_ref(self, ref_or_selector: str) -> str:
        def action():
            page = self._page_sync()
            handle, selector = self._resolve(page, ref_or_selector)
            if handle is not None:
                handle.evaluate("el => window.__agentMoveCursor && window.__agentMoveCursor(el)")
                page.wait_for_timeout(700)
                handle.click(timeout=15000)
            else:
                page.locator(selector).first.evaluate(
                    "el => window.__agentMoveCursor && window.__agentMoveCursor(el)"
                )
                page.wait_for_timeout(500)
                page.click(selector, timeout=15000)
            page.wait_for_timeout(600)
            return self._snapshot_refs(page)

        return self._run(action)

    def type_ref(self, ref_or_selector: str, text: str, press_enter: bool = True) -> str:
        def action():
            page = self._page_sync()
            handle, selector = self._resolve(page, ref_or_selector)
            target = handle if handle is not None else page.locator(selector).first
            target.evaluate("el => window.__agentMoveCursor && window.__agentMoveCursor(el)")
            page.wait_for_timeout(500)
            try:
                target.click(timeout=15000)
            except Exception:
                # The tagged node may be a wrapper that intercepts pointer events.
                inner = target.query_selector("input, textarea, [contenteditable=true]")
                if inner is not None:
                    inner.evaluate("el => window.__agentMoveCursor && window.__agentMoveCursor(el)")
                    inner.click(timeout=15000)
            page.keyboard.insert_text(text)
            if press_enter:
                page.keyboard.press("Enter")
                page.wait_for_timeout(1500)
            return self._snapshot_refs(page)

        return self._run(action)

    def scroll(self, direction: str = "down", amount: int = 600) -> str:
        def action():
            page = self._page_sync()
            delta = amount if direction != "up" else -amount
            page.mouse.wheel(0, delta)
            page.wait_for_timeout(500)
            return "scroll aplicado"

        return self._run(action)

    def press_key(self, key: str) -> str:
        def action():
            page = self._page_sync()
            page.keyboard.press(key)
            page.wait_for_timeout(500)
            return self._snapshot_refs(page)

        return self._run(action)

    def extract_text(self) -> str:
        def action():
            page = self._page_sync()
            try:
                return page.inner_text("body", timeout=8000)[:12000]
            except Exception as exc:
                return f"error: {type(exc).__name__}"

        return self._run(action)
