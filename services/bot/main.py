from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
import uuid
from datetime import time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.constants import ChatType
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from agentcore.agents.finance import FinanceAgent
from agentcore.agents.secretary import Secretary
from agentcore.agents.sysadmin import SysAdminAgent
from agentcore import preferences
from agentcore import skills
from agentcore.config import Settings
from agentcore.llm.groq import GroqSpeech
from agentcore.ocr import ocr_image, read_document

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
for noisy in ("httpx", "httpcore"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("agents.bot")

ROLE = os.environ.get("AGENT_ROLE", "secretary").strip().lower()
settings = Settings.from_env()

# Marcus's install_python_package persists here; a rebuilt image starts from
# scratch, so reinstall whatever was pip-installed before this restart.
_extra_reqs = skills.install_extra_requirements(settings.data_dir)
if _extra_reqs is not None:
    log.info("extra-requirements.txt: exit=%s", _extra_reqs["exit"])

speech = GroqSpeech(settings)
STARTED_AT = time.monotonic()

if ROLE == "finance":
    agent = FinanceAgent(settings)
elif ROLE == "sysadmin":
    agent = SysAdminAgent(settings)
else:
    agent = Secretary(settings)

INTRO = {
    "secretary": "Secretario listo. Escríbeme o mándame una nota de voz.",
    "finance": "Finanzas listo. Dime un gasto o pídeme un resumen.",
    "sysadmin": "SysAdmin listo. Pregúntame por el estado del servidor.",
}


def authorized(update: Update) -> bool:
    user = update.effective_user
    chat = update.effective_chat
    ok = (
        user is not None
        and chat is not None
        and user.id in settings.allowed_user_ids
        and chat.type == ChatType.PRIVATE
    )
    if not ok:
        log.warning(
            "acceso denegado role=%s user=%s chat=%s tipo=%s",
            ROLE,
            getattr(user, "id", None),
            getattr(chat, "id", None),
            getattr(chat, "type", None),
        )
    return ok


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        return
    await update.message.reply_text(
        f"{INTRO.get(ROLE, INTRO['secretary'])}\n"
        "/deep <texto> — razonamiento profundo\n"
        "/status — estado y gasto del día\n"
        "/reset — borrar el contexto"
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        return
    spent = agent.client.ledger.spent_today()
    uptime = int(time.monotonic() - STARTED_AT)
    await update.message.reply_text(
        f"Rol {ROLE}. Uptime {uptime // 3600}h {(uptime % 3600) // 60}m.\n"
        f"Gasto hoy: ${spent:.4f} de ${settings.daily_budget_usd:.2f}."
    )


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        return
    agent.reset(update.effective_user.id)
    await update.message.reply_text("Contexto borrado.")


def _chart_file(answer: str) -> str | None:
    import re

    match = re.search(r"(/data/charts/[\w.-]+\.png)", answer)
    return match.group(1) if match else None


async def _answer(update: Update, text: str, *, deep: bool = False) -> None:
    try:
        answer = await asyncio.to_thread(agent.chat, update.effective_user.id, text, deep=deep)
    except Exception as exc:
        log.exception("fallo en chat")
        answer = f"Error: {type(exc).__name__}: {exc}"
    chart = _chart_file(answer)
    if chart:
        try:
            with open(chart, "rb") as handle:
                await update.message.reply_photo(handle)
            await update.message.reply_text("Gráfico enviado.")
            return
        except Exception:
            log.exception("no se pudo enviar el gráfico")
    if preferences.get(settings.data_dir, ROLE).get("voice_default"):
        try:
            audio = await asyncio.to_thread(speech.synthesize, answer)
            await update.message.reply_voice(audio)
            return
        except Exception:
            log.exception("fallo en TTS, respondo en texto")
    await update.message.reply_text(answer)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        return
    text = (update.message.text or "").strip()
    if not text:
        return
    await context.bot.send_chat_action(update.effective_chat.id, "typing")
    await _answer(update, text)


async def handle_deep(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        return
    text = " ".join(context.args).strip() if context.args else ""
    if not text:
        await update.message.reply_text("Uso: /deep <texto>")
        return
    await context.bot.send_chat_action(update.effective_chat.id, "typing")
    await _answer(update, text, deep=True)


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        return
    await context.bot.send_chat_action(update.effective_chat.id, "typing")
    try:
        tg_file = await update.message.voice.get_file()
        audio = bytes(await tg_file.download_as_bytearray())
        text = await asyncio.to_thread(speech.transcribe, audio, "voice.ogg")
    except Exception as exc:
        log.exception("fallo en STT")
        await update.message.reply_text(f"No pude transcribir: {type(exc).__name__}")
        return
    if not text:
        await update.message.reply_text("No entendí el audio.")
        return
    await update.message.reply_text(f"Transcripción: {text}")
    await _answer(update, text)


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """PDFs, statements and text files: extract text and hand it to the agent."""
    if not authorized(update):
        return
    document = update.message.document
    if document is None:
        return
    name = document.file_name or "documento"
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    await context.bot.send_chat_action(update.effective_chat.id, "typing")
    try:
        tg_file = await document.get_file()
        data = bytes(await tg_file.download_as_bytearray())
        if len(data) > 20 * 1024 * 1024:
            await update.message.reply_text("El archivo supera los 20 MB.")
            return
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/recibido.{suffix or 'bin'}"
            with open(path, "wb") as handle:
                handle.write(data)
            text = await asyncio.to_thread(read_document, path, suffix)
            # Keep every upload (PDF included) so the agent can re-read it later.
            import shutil as _shutil

            safe_name = "".join(ch for ch in (document.file_name or suffix) if ch.isalnum() or ch in "._-")[:60]
            stored = f"/data/uploads/{int(time.time())}-{safe_name or 'archivo.' + suffix}"
            _shutil.copy(path, stored)
    except Exception as exc:
        log.exception("fallo leyendo documento")
        await update.message.reply_text(f"No pude leer el archivo: {type(exc).__name__}")
        return
    if not text:
        await update.message.reply_text(
            f"He recibido {name}, pero no encontré texto legible. "
            "Si es un PDF escaneado, prueba a mandar cada página como foto."
        )
        return
    indexed = {}
    try:
        from agentcore import docstore

        indexed = await asyncio.to_thread(docstore.ingest, stored)
    except Exception:
        log.exception("fallo indexando documento")

    is_statement = suffix in {"csv", "xlsx", "xlsm"} and any(
        token in text[:2000].lower() for token in ("importe", "concepto", "fecha", "saldo", "tipo,producto")
    )
    if is_statement:
        intro = (
            f"[ARCHIVO RECIBIDO Y GUARDADO] {stored}. Es un extracto bancario. "
            "Llama a import_statement con esa ruta, resume los movimientos y registra lo que proceda. "
            "No le pidas que lo reenvíe.\n\nPrimeras líneas:\n"
        )
        await _answer(update, intro + text[:1500])
        return

    summary = (
        f"[ARCHIVO INGERIDO EN EL ARCHIVO DE CONOCIMIENTO] Archivo: {name} | Ruta: {stored} | "
        f"Páginas/bloques: {indexed.get('pages', '?')} | Tipo: {indexed.get('kind', '?')}. "
        "Ya está indexado y disponible con list_knowledge_docs, search_knowledge y "
        "read_document_pages. No vuelvas a pedirle el archivo ni respondas solo con lo que has "
        "leído en este turno: busca en el índice lo que haga falta.\n\nVista previa:\n"
    )
    await _answer(update, summary + text[:1200])


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        return
    await context.bot.send_chat_action(update.effective_chat.id, "typing")
    try:
        tg_file = await update.message.photo[-1].get_file()
        image = bytes(await tg_file.download_as_bytearray())
        with tempfile.NamedTemporaryFile(suffix=".jpg") as handle:
            handle.write(image)
            handle.flush()
            text = await asyncio.to_thread(ocr_image, handle.name, "spa")
    except Exception as exc:
        log.exception("fallo en OCR")
        await update.message.reply_text(f"No pude leer la imagen: {type(exc).__name__}")
        return
    if not text:
        await update.message.reply_text("No encontré texto en la imagen.")
        return
    if isinstance(agent, FinanceAgent):
        prompt = (
            "Texto OCR de una captura. Si contiene movimientos bancarios, extrae cada uno "
            "e intenta registrarlo con log_expense. Pregunta solo si algo esencial no está claro.\n\n"
            + text
        )
    else:
        prompt = (
            "Texto OCR de una captura que me ha mandado el propietario. Interprétalo con tus "
            "herramientas normales (no es necesariamente de finanzas) y responde a lo que "
            "pide o lo que parezca relevante.\n\n" + text
        )
    await _answer(update, prompt)


async def web_open(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update) or not isinstance(agent, SysAdminAgent):
        return
    url = context.args[0] if context.args else ""
    if not url.startswith(("http://", "https://")):
        await update.message.reply_text("Uso: /web https://ejemplo.com")
        return
    await context.bot.send_chat_action(update.effective_chat.id, "typing")
    try:
        snapshot = await asyncio.to_thread(agent.browser.open, url)
    except Exception as exc:
        log.exception("fallo abriendo navegador")
        await update.message.reply_text(f"No pude abrir la página: {type(exc).__name__}")
        return
    await update.message.reply_text(snapshot[:3500] or "(árbol de accesibilidad vacío)")


async def web_shot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update) or not isinstance(agent, SysAdminAgent):
        return
    try:
        path = await asyncio.to_thread(agent.browser.screenshot, f"shot-{int(time.time())}.png")
        with open(path, "rb") as handle:
            await update.message.reply_photo(handle)
    except Exception as exc:
        log.exception("fallo capturando pantalla")
        await update.message.reply_text(f"No pude capturar: {type(exc).__name__}")


async def approve_host(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update) or not hasattr(agent, "approve"):
        return
    pending_id = context.args[0] if context.args else ""
    if not pending_id:
        await update.message.reply_text("Uso: /aprobar <id>")
        return
    await context.bot.send_chat_action(update.effective_chat.id, "typing")
    result = await asyncio.to_thread(agent.approve, pending_id)
    await update.message.reply_text(result[:4000])


async def deny_host(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update) or not hasattr(agent, "deny"):
        return
    pending_id = context.args[0] if context.args else ""
    if not pending_id:
        await update.message.reply_text("Uso: /denegar <id>")
        return
    await update.message.reply_text(agent.deny(pending_id))


async def desktop_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update):
        return
    if not hasattr(agent, "omarchy"):
        await update.message.reply_text("Este bot no controla el escritorio; pídeselo a Marcus.")
        return
    await context.bot.send_chat_action(update.effective_chat.id, "upload_photo")
    path = await asyncio.to_thread(agent.omarchy.screenshot)
    if not path:
        await update.message.reply_text("El escritorio no respondió a tiempo.")
        return
    with open(path, "rb") as handle:
        await update.message.reply_photo(handle)


async def cyber_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not authorized(update) or ROLE != "sysadmin":
        return
    task = " ".join(context.args).strip() if context.args else ""
    if not task:
        await update.message.reply_text("Uso: /cyber <comando o tarea>")
        return
    jobs = Path("/data/cyber/jobs")
    results = Path("/data/cyber/results")
    if not jobs.is_dir():
        await update.message.reply_text("El worker de ciberseguridad no está activo.")
        return
    await context.bot.send_chat_action(update.effective_chat.id, "typing")
    job_id = uuid.uuid4().hex[:12]
    (jobs / f"{job_id}.json").write_text(
        json.dumps({"mode": "shell", "task": task}, ensure_ascii=False)
    )
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        result_path = results / f"{job_id}.json"
        if result_path.exists():
            data = json.loads(result_path.read_text())
            result_path.unlink(missing_ok=True)
            text = (
                f"exit={data.get('exit')}\n"
                f"STDOUT:\n{data.get('stdout', '')}\n"
                f"STDERR:\n{data.get('stderr', '')}"
                if "error" not in data
                else f"Error: {data['error']}"
            )
            await update.message.reply_text(text[:4000])
            return
        await asyncio.sleep(2)
    await update.message.reply_text("El worker no terminó a tiempo.")


async def weekly_report_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    if not isinstance(agent, FinanceAgent):
        return
    try:
        report = await asyncio.to_thread(agent.weekly_report)
    except Exception as exc:
        log.exception("fallo en informe semanal")
        report = f"No pude generar el informe semanal: {type(exc).__name__}"
    await context.bot.send_message(sorted(settings.allowed_user_ids)[0], report)


async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Catches any /comando not registered for this role (e.g. /web on Finance).

    Registered last in group 0: PTB dispatches the first matching handler per
    group, so a real command's own CommandHandler, added earlier, wins first.
    """
    if not authorized(update):
        return
    await update.message.reply_text("Ese comando no existe en este bot.")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("error no controlado", exc_info=context.error)


def main() -> None:
    token = settings.token_for(ROLE)
    if not token:
        raise SystemExit(f"falta el token de Telegram para el rol {ROLE}")
    if not settings.allowed_user_ids:
        raise SystemExit("TELEGRAM_ALLOWED_USER_IDS vacío")

    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("deep", handle_deep))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(CommandHandler("aprobar", approve_host))
    app.add_handler(CommandHandler("denegar", deny_host))
    app.add_handler(CommandHandler("desktop", desktop_screenshot))
    if ROLE == "sysadmin":
        app.add_handler(CommandHandler("web", web_open))
        app.add_handler(CommandHandler("shot", web_shot))
        app.add_handler(CommandHandler("cyber", cyber_run))
    app.add_handler(MessageHandler(filters.COMMAND, unknown_command))
    app.add_error_handler(on_error)

    if ROLE == "finance" and app.job_queue is not None:
        app.job_queue.run_daily(
            weekly_report_job,
            time=dt_time(13, 0, tzinfo=ZoneInfo(settings.tz)),
            days=(6,),
            name="weekly-finance-report",
        )

    import os as _os

    _os.environ.setdefault("PEER_ROLE", ROLE)
    from services.control_api import peer_app

    peer_app.serve(agent)
    log.info("servidor de pares escuchando role=%s", ROLE)

    log.info("bot arrancando; role=%s allowlist=%s", ROLE, sorted(settings.allowed_user_ids))
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
