from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from agentcore import memory
from agentcore import preferences
from agentcore import skills
from agentcore.books import BooksClient
from agentcore.config import Settings
from agentcore.ledger import Ledger
from agentcore.llm.deepseek import DeepSeekClient, assistant_message
from agentcore.ops import OpsMixin
from agentcore.openhands_bridge import register_openhands
from agentcore.shell import register_shell
from agentcore.webnav import register_browser
from agentcore.toolkit import register_shared
from agentcore import peers
from agentcore.tools import Registry

TOOL_RULES = """Herramientas y flujo:
- search_books(query, language) y search_media(query, category, language).
- Presenta 2-4 opciones con idioma y tamaño; si idioma o edición son ambiguos, haz UNA pregunta.
- download_book(guid, language) o download_media(guid, target) solo tras confirmación.
- download_queue() informa del progreso; organize_downloads(completed_name, language) mueve ebooks terminados a la biblioteca.
- Vídeo, series, anime y música quedan en /downloads/<categoría>-agent; no los muevas.
- containers_status() y host_usage() para preguntas sobre el servidor: SON LECTURAS, úsalas directamente, no propongas comandos.
- omarchy_status() y omarchy_notify(text) para el escritorio.
- install_python_package(package, reason): instala una librería Python para tu propio uso
  (pip install --user). Se ejecuta directamente, sin /aprobar, y queda auditada; persiste
  entre reinicios. Úsala cuando necesites una librería para hacer algo mejor (leer un
  formato nuevo, procesar algo) — no escribas código de herramientas nuevas, eso no está permitido.
- set_preference(key, value): cuando el usuario pida un cambio de comportamiento por defecto
  ("contéstame siempre con audio"), fíjalo con esta herramienta en vez de prometerlo de palabra;
  se aplica solo desde la siguiente respuesta, sin que tenga que repetirlo.
- propose_host_command(command, reason) SOLO para acciones que cambian algo (reiniciar, borrar, instalar); requiere /aprobar.
- Usa las herramientas para datos reales; no inventes estado ni afirmes haber ejecutado algo."""


def system_prompt() -> str:
    from agentcore.persona import load

    team = peers.describe_peers("secretary")
    base = f"{load('secretary')}\n\n{TOOL_RULES}\n\nCompañeros (usa ask_peer):\n{team}"
    from agentcore import facts as _facts

    memory_block = _facts.render_for_prompt()
    return f"{base}\n\n{memory_block}" if memory_block else base


MAX_HISTORY = 16
MAX_TOOL_ROUNDS = 10

_LANGUAGE_SCHEMA = {
    "type": "string",
    "enum": ["es", "en", "ro", "desconocido"],
    "description": "Idioma deseado; omítelo si no está claro",
}


class Secretary(OpsMixin):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = DeepSeekClient(settings, Ledger(f"{settings.data_dir}/ledger.jsonl"))
        self.tools = Registry()
        self.history: dict[int, list[dict]] = {}
        self.books = BooksClient()
        self.tools.add(
            "containers_status",
            "Estado y recuento de los contenedores Docker del servidor (lectura). Devuelve running y total.",
            {"type": "object", "properties": {}},
            self._containers,
        )
        self.tools.add(
            "host_usage",
            "Uso de memoria, disco y carga del servidor (lectura).",
            {"type": "object", "properties": {}},
            self._host_usage,
        )
        self.tools.add(
            "current_time",
            "Hora actual en la zona horaria del usuario.",
            {"type": "object", "properties": {}},
            self._current_time,
        )
        self.tools.add(
            "search_books",
            "Busca libros en Prowlarr. Devuelve título, indexer, tamaño, seeders, idioma y guid.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Título y autor"},
                    "language": _LANGUAGE_SCHEMA,
                    "limit": {"type": "integer", "description": "Máximo de resultados (2-10)"},
                },
                "required": ["query"],
            },
            self.books.search_books,
        )
        self.tools.add(
            "search_media",
            "Busca cualquier medio en Prowlarr: libros, cómics, manga, audiolibros, cine, series, anime o música.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": ["books", "comics", "manga", "audiobooks", "movies", "tv", "anime", "music"],
                    },
                    "language": _LANGUAGE_SCHEMA,
                    "limit": {"type": "integer", "description": "Máximo de resultados (2-10)"},
                },
                "required": ["query"],
            },
            self.books.search_media,
        )
        self.tools.add(
            "download_book",
            "Encola un libro ya buscado tras confirmación. Devuelve el nombre del torrent.",
            {
                "type": "object",
                "properties": {
                    "guid": {"type": "string", "description": "guid de una release de search_books"},
                    "language": {k: v for k, v in _LANGUAGE_SCHEMA.items() if k != "description"},
                },
                "required": ["guid", "language"],
            },
            self.books.download_book,
        )
        self.tools.add(
            "download_media",
            "Encola una release ya buscada en el destino elegido. Cine, series, anime y música quedan en /downloads.",
            {
                "type": "object",
                "properties": {
                    "guid": {"type": "string", "description": "guid de search_media"},
                    "target": {
                        "type": "string",
                        "enum": [
                            "libros_es", "english", "rumano", "comics_es", "manga_es",
                            "peliculas", "series", "anime", "musica",
                        ],
                    },
                    "language": _LANGUAGE_SCHEMA,
                },
                "required": ["guid", "target"],
            },
            self.books.download_media,
        )
        self.tools.add(
            "download_queue",
            "Estado de las descargas de medios (nombre, categoría, progreso, estado, tamaño).",
            {"type": "object", "properties": {}},
            self.books.queue,
        )
        self.tools.add(
            "organize_downloads",
            "Mueve los ebooks terminados de una descarga a la biblioteca de Komga.",
            {
                "type": "object",
                "properties": {
                    "completed_name": {"type": "string", "description": "Nombre exacto del torrent/carpeta"},
                    "language": _LANGUAGE_SCHEMA,
                },
                "required": ["completed_name"],
            },
            self.books.organize,
        )
        register_shared(self.tools, gemini=self._gemini())
        register_shell(self.tools)
        register_openhands(self.tools)
        register_browser(self.tools, role="secretary")
        self.tools.add(
            "install_python_package",
            "Instala una librería Python para tu propio uso (pip install --user). "
            "Se ejecuta directamente sin pedir aprobación y queda auditada; persiste "
            "entre reinicios del contenedor.",
            {
                "type": "object",
                "properties": {"package": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["package"],
            },
            self._install_python_package,
        )
        self.tools.add(
            "set_preference",
            "Fija una preferencia de comportamiento persistente para este chat (ej. "
            "'contéstame siempre con audio' -> set_preference('voice_default', true)). "
            "Se aplica a partir de ahora sin que el usuario tenga que repetirlo.",
            {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "enum": list(preferences.KNOWN_KEYS)},
                    "value": {"type": "boolean"},
                },
                "required": ["key", "value"],
            },
            self._set_preference,
        )
        self.tools.add(
            "ask_peer",
            "Pregunta a otro agente del equipo cuando el tema es suyo. Devuelve su respuesta.",
            {
                "type": "object",
                "properties": {
                    "peer": {"type": "string", "enum": ["secretary", "finance", "sysadmin"]},
                    "message": {"type": "string"},
                },
                "required": ["peer", "message"],
            },
            lambda peer, message: peers.ask(peer, message),
        )
        self.init_ops()

    def _containers(self) -> list[dict]:
        import httpx, os
        api = os.environ.get("DOCKER_API", "http://docker-socket-proxy:2375")
        response = httpx.get(f"{api}/containers/json?all=1", timeout=15)
        response.raise_for_status()
        containers = [
            {
                "name": c["Names"][0].lstrip("/"),
                "state": c.get("State"),
                "status": c.get("Status"),
            }
            for c in response.json()
        ]
        running = sum(1 for c in containers if c["state"] == "running")
        return {
            "running": running,
            "total": len(containers),
            "containers": containers,
        }

    def _host_usage(self) -> dict:
        import shutil
        usage = shutil.disk_usage("/")
        return {
            "disk_used_pct": round(usage.used / usage.total * 100, 1),
            "disk_free_gb": round(usage.free / 1e9, 1),
        }

    def _current_time(self) -> str:
        return datetime.now(ZoneInfo(self.settings.tz)).isoformat(timespec="minutes")

    def _install_python_package(self, package: str, reason: str = "") -> dict:
        result = skills.install_python_package(self.settings.data_dir, package)
        note = f"{reason.strip()} " if reason.strip() else ""
        status = "ok" if result.get("executed") else result.get("error") or f"fallo exit={result.get('exit')}"
        self._log_audit(f"pip install {package} ({status}) {note}".strip())
        return result

    def _set_preference(self, key: str, value: bool) -> dict:
        result = preferences.set_preference(self.settings.data_dir, "secretary", key, value)
        self._log_audit(f"preferencia {key}={value}")
        return result

    def _gemini(self):
        """Lazy BrowserSession; connecting is deferred until it is actually used."""
        if not hasattr(self, "_gemini_session"):
            from agentcore.browser import BrowserSession

            self._gemini_session = BrowserSession()
        return self._gemini_session

    def reset(self, user_id: int) -> None:
        self.history.pop(user_id, None)
        memory.reset("secretary", user_id, self.settings.data_dir + "/memory")

    def _request(self, messages: list[dict], *, deep: bool):
        model = self.settings.model_deep if deep else self.settings.model_main
        return self.client.complete(
            messages,
            tools=self.tools.specs(),
            model=model,
            thinking=deep,
            effort="high",
        )

    def chat(self, user_id: int, text: str, *, deep: bool = False) -> str:
        history = memory.load("secretary", user_id, self.settings.data_dir + "/memory")
        messages = [
            {"role": "system", "content": system_prompt()},
            *history,
            {"role": "user", "content": text},
        ]

        turn = self._request(messages, deep=deep)
        rounds = 0
        while turn.tool_calls and rounds < MAX_TOOL_ROUNDS:
            messages.append(assistant_message(turn, with_tools=True))
            for call in turn.tool_calls:
                output = self.tools.call(call.name, call.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": output})
            turn = self._request(messages, deep=deep)
            rounds += 1

        answer = turn.content.strip() or "(sin respuesta)"
        memory.save_exchange(
            "secretary",
            user_id,
            text,
            answer,
            reasoning=turn.reasoning if deep else None,
            root=self.settings.data_dir + "/memory",
        )
        return answer
