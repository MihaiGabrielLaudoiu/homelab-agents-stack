"""Delegate heavy, autonomous work to OpenHands.

OpenHands only *runs* a conversation while a socket.io client is attached to it
(the web UI provides one). This bridge supplies that client, so the bots can
drive OpenHands headlessly from Telegram while the Canvas still works in parallel.
"""

from __future__ import annotations

import os
import threading
import time

import httpx

BASE = os.environ.get("OPENHANDS_URL", "http://agents-openhands:3000")
POLL_SECONDS = 3


def start(task: str, workspace: str = "default", timeout: float = 30.0) -> dict:
    """Create a conversation with the task as its first user message."""
    payload = {
        "initial_user_msg": task[:6000],
        "conversation_instructions": (
            f"Trabaja dentro de /workspace/{workspace}. Responde en español y, al terminar, "
            "da un resumen de una o dos frases con los ficheros creados o modificados."
        ),
    }
    try:
        created = httpx.post(f"{BASE}/api/conversations", json=payload, timeout=timeout)
    except httpx.HTTPError as exc:
        return {"error": f"OpenHands no responde: {type(exc).__name__}"}
    if created.status_code >= 400:
        return {"error": f"HTTP {created.status_code}", "body": created.text[:300]}
    try:
        data = created.json()
    except ValueError:
        return {"error": "respuesta no JSON", "body": created.text[:200]}
    conversation_id = data.get("conversation_id") or data.get("id")
    if not conversation_id:
        return {"error": "sin id", "body": str(data)[:200]}
    return {"ok": True, "id": conversation_id, "workspace": workspace}


def _drive(conversation_id: str, payload: dict, timeout: int) -> dict:
    """Attach a socket.io client, send the message and wait for the agent to finish."""
    try:
        import socketio
    except ImportError:
        return {"error": "python-socketio no está instalado en la imagen"}

    finished = threading.Event()
    answer: list[str] = []
    state: list[str] = []

    client = socketio.Client(reconnection=False, logger=False, engineio_logger=False)

    terminal = {"finished", "stopped", "error", "awaiting_user_input", "rejected"}

    @client.on("oh_event")
    def _on_event(data):  # noqa: ANN001 - payload shape comes from OpenHands
        if not isinstance(data, dict):
            return
        # Real OpenHands schema: the event kind lives in `observation`/`action`
        # (e.g. "agent_state_changed", "message"); older builds used "kind".
        kind = str(data.get("observation") or data.get("action") or data.get("kind") or "")

        if kind == "message" and data.get("source") != "user":
            # The agent's own reply; the echo of our prompt carries source="user".
            content = data.get("content") or data.get("message")
            if not content and isinstance(data.get("args"), dict):
                content = data["args"].get("content")
            if content:
                answer.append(str(content))

        if kind in {"agent_state_changed", "AgentStateChangedObservation", "AgentStateChangedAction"}:
            extras = data.get("extras") if isinstance(data.get("extras"), dict) else {}
            new_state = str(extras.get("agent_state") or data.get("agent_state") or data.get("state") or "").lower()
            if new_state:
                state.append(new_state)
            if new_state in terminal:
                finished.set()

    query = {"conversation_id": conversation_id}
    deadline = time.monotonic() + timeout
    try:
        client.connect(
            f"{BASE}/?conversation_id={conversation_id}",
            socketio_path="/socket.io",
            headers={"Authorization": "Bearer " + os.environ.get("OPENHANDS_TOKEN", "")},
            transports=["websocket"],
            wait_timeout=20,
        )
    except Exception as exc:  # socketio raises various transport errors
        return {"error": f"no conecta por websocket: {type(exc).__name__}: {exc}"[:220]}

    try:
        client.emit("oh_user_action", payload)
        while not finished.is_set() and time.monotonic() < deadline:
            finished.wait(POLL_SECONDS)
    finally:
        try:
            client.disconnect()
        except Exception:
            pass

    final_state = state[-1] if state else ""
    if not final_state:
        # Socket missed the terminal event; ask the REST API for the status.
        try:
            rest = httpx.get(f"{BASE}/api/conversations/{conversation_id}", timeout=15)
            if rest.status_code < 400:
                final_state = str(rest.json().get("status") or "").lower()
        except (httpx.HTTPError, ValueError):
            pass
    return {
        "id": conversation_id,
        "ok": final_state in {"finished", "awaiting_user_input"},
        "state": final_state or "desconocido",
        "answer": (answer[-1] if answer else "")[:2500],
    }


def delegate(task: str, workspace: str = "default", timeout: int = 420) -> dict:
    started = start(task, workspace)
    if not started.get("ok"):
        return started
    payload = {
        "action": "message",
        "args": {"content": task[:6000], "image_urls": [], "file_urls": []},
    }
    return _drive(started["id"], payload, timeout=timeout)


def status(conversation_id: str) -> dict:
    try:
        response = httpx.get(f"{BASE}/api/conversations/{conversation_id}", timeout=15)
        if response.status_code >= 400:
            return {"error": f"HTTP {response.status_code}"}
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return {"error": type(exc).__name__}
    return {
        "id": conversation_id,
        "status": str(data.get("status") or "").lower(),
        "title": data.get("title"),
        "canvas": os.environ.get("OPENHANDS_PUBLIC_URL", "http://localhost:3002"),
    }


def register_openhands(tools) -> None:
    tools.add(
        "delegate_to_openhands",
        "Delega una tarea larga de código o análisis a OpenHands, que trabaja en su propio sandbox. "
        "Úsalo para scripts, refactorizar, auditar ficheros grandes o tareas de varios pasos.",
        {
            "type": "object",
            "properties": {
                "task": {"type": "string"},
                "workspace": {"type": "string"},
                "timeout_seconds": {"type": "integer"},
            },
            "required": ["task"],
        },
        lambda task, workspace="default", timeout_seconds=420: delegate(task, workspace, timeout_seconds),
    )
    tools.add(
        "openhands_status",
        "Consulta qué está haciendo OpenHands en una conversación.",
        {"type": "object", "properties": {"conversation_id": {"type": "string"}}, "required": ["conversation_id"]},
        lambda conversation_id: status(conversation_id),
    )
