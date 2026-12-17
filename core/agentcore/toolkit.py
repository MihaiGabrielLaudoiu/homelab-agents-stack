from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path
from urllib.parse import quote_plus

import httpx

from agentcore import docstore, facts, memory
from agentcore.tools import Registry

READ_ROOTS = [Path(p) for p in os.environ.get("READ_ROOTS", "/host/opt/docker:/host/etc:/data").split(":") if p]
MAX_BYTES = 50_000
BLOCKED_PARTS = ("/.ssh/", "/docker/.env", "/agents/.env", "id_ed25519", "id_rsa", ".pgpass", "credentials")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"


def _resolve(path: str) -> Path:
    candidate = Path(path).resolve()
    for root in READ_ROOTS:
        resolved_root = root.resolve()
        if candidate == resolved_root or resolved_root in candidate.parents:
            text = str(candidate)
            if any(blocked in text for blocked in BLOCKED_PARTS):
                raise PermissionError("ruta protegida: contiene credenciales")
            return candidate
    raise PermissionError(f"fuera de las rutas permitidas: {', '.join(str(r) for r in READ_ROOTS)}")


def read_file(path: str, max_lines: int = 400) -> dict:
    target = _resolve(path)
    if not target.is_file():
        return {"error": "no es un fichero"}
    data = target.read_bytes()[:MAX_BYTES]
    try:
        text = data.decode("utf-8", "replace")
    except Exception:
        return {"error": "fichero binario"}
    lines = text.splitlines()
    return {
        "path": str(target),
        "lines": len(lines),
        "truncated": len(lines) > max_lines,
        "content": "\n".join(lines[-max_lines:]),
    }


def list_dir(path: str) -> dict:
    target = _resolve(path)
    if not target.is_dir():
        return {"error": "no es un directorio"}
    entries = []
    for entry in sorted(target.iterdir())[:200]:
        try:
            size = entry.stat().st_size
        except OSError:
            size = 0
        entries.append({"name": entry.name, "dir": entry.is_dir(), "size": size})
    return {"path": str(target), "entries": entries}


def grep_files(path: str, pattern: str, max_hits: int = 40) -> dict:
    target = _resolve(path)
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return {"error": f"regex inválida: {exc}"}
    hits = []
    files = [target] if target.is_file() else [p for p in target.rglob("*") if p.is_file()][:400]
    for file in files:
        try:
            if file.stat().st_size > 2_000_000:
                continue
            for number, line in enumerate(file.read_text("utf-8", "replace").splitlines(), 1):
                if regex.search(line):
                    hits.append({"file": str(file), "line": number, "text": line[:240]})
                    if len(hits) >= max_hits:
                        return {"hits": hits, "truncated": True}
        except OSError:
            continue
    return {"hits": hits, "truncated": False}


def _strip_tags(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", "", fragment)
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def web_search(query: str, max_results: int = 5) -> dict:
    try:
        response = httpx.get(
            f"https://html.duckduckgo.com/html/?q={quote_plus(query)}",
            headers={"User-Agent": UA},
            timeout=20,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        return {"error": f"búsqueda no disponible: {type(exc).__name__}"}
    results = []
    for block in re.findall(r'<a rel="nofollow" class="result__a" href="([^"]+)"[^>]*>(.*?)</a>', response.text, re.S):
        url, title = block
        clean = html.unescape(url)
        match = re.search(r"[?&]uddg=([^&]+)", clean)
        if match:
            from urllib.parse import unquote

            clean = unquote(match.group(1))
        results.append({"title": _strip_tags(title)[:160], "url": clean})
        if len(results) >= max_results:
            break
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', response.text, re.S)
    for index, snippet in enumerate(snippets[: len(results)]):
        results[index]["snippet"] = _strip_tags(snippet)[:300]
    return {"query": query, "results": results or [{"error": "sin resultados (posible bloqueo)"}]}


def web_fetch(url: str, max_chars: int = 6000) -> dict:
    if not url.startswith(("http://", "https://")):
        return {"error": "solo http(s)"}
    try:
        response = httpx.get(url, headers={"User-Agent": UA}, timeout=25, follow_redirects=True)
    except httpx.HTTPError as exc:
        return {"error": f"{type(exc).__name__}"}
    body = response.text
    body = re.sub(r"(?is)<(script|style|nav|footer)[^>]*>.*?</\1>", " ", body)
    text = _strip_tags(body)
    return {"url": str(response.url), "status": response.status_code, "text": text[:max_chars]}


def github_search(query: str, kind: str = "repositories", max_results: int = 5) -> dict:
    endpoint = "repositories" if kind != "issues" else "issues"
    params = {"q": query, "per_page": max_results}
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = httpx.get(f"https://api.github.com/search/{endpoint}", params=params, headers=headers, timeout=25)
    except httpx.HTTPError as exc:
        return {"error": type(exc).__name__}
    if response.status_code != 200:
        return {"error": f"GitHub HTTP {response.status_code}"}
    items = response.json().get("items", [])
    if endpoint == "repositories":
        return {
            "results": [
                {
                    "name": item["full_name"],
                    "stars": item["stargazers_count"],
                    "description": (item.get("description") or "")[:160],
                    "url": item["html_url"],
                }
                for item in items
            ]
        }
    return {
        "results": [
            {
                "title": item["title"][:150],
                "state": item["state"],
                "url": item["html_url"],
                "repo": item["repository_url"].split("/repos/")[-1],
            }
            for item in items
        ]
    }


def _n8n(slug: str, payload: dict, timeout: float = 45.0) -> dict:
    base = os.environ.get("N8N_URL", "http://agents-n8n:5678")
    slug = str(slug).strip().lstrip("/")
    if not slug:
        return {"error": "slug vacío"}
    try:
        response = httpx.post(f"{base}/webhook/{slug}", json=payload, timeout=timeout)
    except httpx.HTTPError as exc:
        return {"error": f"n8n no responde: {type(exc).__name__}"}
    if response.status_code >= 400:
        return {"error": f"HTTP {response.status_code}", "body": response.text[:300]}
    try:
        return {"ok": True, "result": response.json()}
    except ValueError:
        return {"ok": True, "result": response.text[:500]}


def register_shared(tools: Registry, *, ask_peer=None, gemini=None) -> None:
    tools.add(
        "read_file",
        "Lee un archivo del servidor (configs, logs, código). Rutas permitidas: /host/opt/docker, /host/etc, /data.",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "max_lines": {"type": "integer"}},
            "required": ["path"],
        },
        read_file,
    )
    tools.add(
        "list_dir",
        "Lista un directorio permitido del servidor.",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        list_dir,
    )
    tools.add(
        "grep_files",
        "Busca un patrón regex en archivos o directorios.",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "pattern": {"type": "string"}},
            "required": ["path", "pattern"],
        },
        grep_files,
    )
    tools.add(
        "web_search",
        "Busca en internet (DuckDuckGo) y devuelve títulos, URLs y extractos.",
        {
            "type": "object",
            "properties": {"query": {"type": "string"}, "max_results": {"type": "integer"}},
            "required": ["query"],
        },
        web_search,
    )
    tools.add(
        "web_fetch",
        "Descarga una página web y devuelve su texto plano.",
        {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        web_fetch,
    )
    tools.add(
        "github_search",
        "Busca repositorios o issues en GitHub para encontrar soluciones.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "kind": {"type": "string", "enum": ["repositories", "issues"]},
            },
            "required": ["query"],
        },
        github_search,
    )
    tools.add(
        "remember_fact",
        "Guarda un hecho permanente sobre el propietario (preferencia, proyecto, regla, cuenta). Úsalo cuando aprendas algo que valga para siempre.",
        {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "enum": ["Usuario y preferencias", "Infraestructura", "Finanzas", "Proyectos", "Estudio"],
                },
                "fact": {"type": "string"},
            },
            "required": ["fact"],
        },
        lambda fact, section="Usuario y preferencias": facts.remember(section, fact),
    )
    tools.add(
        "forget_fact",
        "Elimina un hecho permanente que ya no sea cierto.",
        {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        facts.forget,
    )
    tools.add(
        "recall_memory",
        "Busca en tu historial de conversaciones ANTIGUAS (más allá de los últimos turnos) algo que el propietario dijo o acordasteis hace tiempo. Úsalo cuando te pregunte por algo pasado que no ves en el contexto reciente.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Palabras clave de lo que buscas recordar"},
                "limit": {"type": "integer", "description": "Máximo de recuerdos (1-10)"},
            },
            "required": ["query"],
        },
        lambda query, limit=5: memory.search(os.environ.get("AGENT_ROLE", "secretary"), query, max(1, min(10, int(limit)))),
    )
    tools.add(
        "list_knowledge_docs",
        "Lista los documentos que el propietario ha enviado y están indexados (nombre, tipo, páginas, fecha).",
        {"type": "object", "properties": {}},
        lambda: docstore.list_documents(),
    )
    tools.add(
        "search_knowledge",
        "Busca dentro de los documentos enviados y devuelve fragmentos con su número de página.",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "filename": {"type": "string"},
                "limit": {"type": "integer"},
            },
            "required": ["query"],
        },
        lambda query, filename=None, limit=5: docstore.search(query, filename, limit),
    )
    tools.add(
        "read_document_pages",
        "Lee páginas concretas de un documento indexado (máximo 5 por llamada).",
        {
            "type": "object",
            "properties": {
                "filename": {"type": "string"},
                "start_page": {"type": "integer"},
                "end_page": {"type": "integer"},
            },
            "required": ["filename"],
        },
        lambda filename, start_page=1, end_page=None: docstore.read_pages(filename, start_page, end_page),
    )
    if gemini is not None:
        def _delegate(question: str, filename: str = None, start_page: int = 1, end_page: int = 5) -> dict:
            context = ""
            if filename:
                pages = docstore.read_pages(filename, start_page, end_page)
                context = pages.get("text", "")
            result = gemini.ask_gemini(question, context)
            if result.get("ok"):
                result["pages_sent"] = bool(context)
            return result

        tools.add(
            "delegate_to_gemini_web",
            "Delega una tarea larga a Gemini Web (usa tu sesión del navegador, sin coste de API). "
            "Ideal para resumir documentos grandes; puede enviarle páginas de un documento indexado.",
            {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "filename": {"type": "string"},
                    "start_page": {"type": "integer"},
                    "end_page": {"type": "integer"},
                },
                "required": ["question"],
            },
            _delegate,
        )
    tools.add(
        "trigger_n8n_workflow",
        "Lanza un workflow de n8n por su webhook. Devuelve lo que responda el workflow.",
        {
            "type": "object",
            "properties": {
                "webhook_slug": {"type": "string"},
                "payload": {"type": "object"},
            },
            "required": ["webhook_slug"],
        },
        lambda webhook_slug, payload=None: _n8n(webhook_slug, payload or {}),
    )
    if ask_peer is not None:
        tools.add(
            "ask_marcus",
            "Pregunta a Marcus, el secretario central, cuando necesites contexto que no tienes.",
            {
                "type": "object",
                "properties": {"question": {"type": "string"}},
                "required": ["question"],
            },
            ask_peer,
        )
