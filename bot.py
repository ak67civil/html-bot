"""Telegram bot that converts offline mock-test HTML files into branded PDFs."""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from pyrogram import Client, filters, idle
from pyrogram.enums import ParseMode
from pyrogram.errors import MessageNotModified
from pyrogram.types import BotCommand, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import ConfigError, load_settings
from pdfstamp import PdfStampError, stamp_pdf
from service import MODE_ALL, MODE_SEPARATE, convert_test
from store import AdminStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("pyrogram").setLevel(logging.WARNING)
log = logging.getLogger("bot")

try:
    settings = load_settings()
except ConfigError as exc:
    raise SystemExit(f"Configuration error: {exc}")

store = AdminStore(settings.owner_id, settings.mongo_uri, settings.db_name)
app = Client(
    "test-pdf-bot",
    api_id=settings.api_id,
    api_hash=settings.api_hash,
    bot_token=settings.bot_token,
    in_memory=True,
    parse_mode=ParseMode.HTML,
    sleep_threshold=15,
)
job_slots = asyncio.Semaphore(settings.concurrent_jobs)

MODE_NAMES = {MODE_ALL: "Complete PDF  (/all)", MODE_SEPARATE: "Separate PDFs  (/separate)"}
MODE_HELP = {
    MODE_ALL: "one PDF per test containing questions, options, the correct answer and the full solution",
    MODE_SEPARATE: "two PDFs per test: the <b>Question Paper</b> and the <b>Answer Key &amp; Solutions</b>",
}

WELCOME = (
    "👋 <b>Welcome to the Test Series PDF Converter</b>\n\n"
    "Send me your mock-test <b>.html</b> files and I will return clean, print-ready PDFs.\n\n"
    "<b>Choose the output</b>\n"
    "/all — one PDF with questions, answers and solutions\n"
    "/separate — a Question Paper PDF and an Answer Key &amp; Solutions PDF\n\n"
    "<b>How to use</b>\n"
    "1. Pick /all or /separate.\n"
    "2. Send one or many HTML files together.\n"
    "3. Receive the PDFs here, one test after another.\n\n"
    "/mode — show the current output  ·  /cancel — stop the queue\n\n"
    "<b>Brand a PDF</b>\n"
    "/pdf — or just send me any <b>.pdf</b> file, and I will add your brand to every page and send it back."
)
OWNER_HELP = (
    "\n\n<b>Owner</b>\n"
    "/add &lt;user_id&gt; — give a user access\n"
    "/remove &lt;user_id&gt; — remove access\n"
    "/admins — list users with access"
)


@dataclass
class Session:
    mode: Optional[str] = None
    queue: List[Message] = field(default_factory=list)
    timer: Optional[asyncio.Task] = None
    running: bool = False
    cancel: bool = False
    prompted: bool = False
    status: Optional[Message] = None
    limit_warned: bool = False


sessions: Dict[int, Session] = {}


def session_for(user_id: int) -> Session:
    return sessions.setdefault(user_id, Session())


def esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def allowed_check(_, __, update) -> bool:
    user = getattr(update, "from_user", None)
    return bool(user and store.is_allowed(user.id))


async def owner_check(_, __, update) -> bool:
    user = getattr(update, "from_user", None)
    return bool(user and store.is_owner(user.id))


allowed = filters.create(allowed_check, "allowed")
owner_only = filters.create(owner_check, "owner")


# ------------------------------------------------------------------ commands
@app.on_message(filters.private & filters.command(["start", "help"]) & allowed)
async def start_command(_, message: Message):
    extra = OWNER_HELP if store.is_owner(message.from_user.id) else ""
    await message.reply_text(WELCOME + extra, disable_web_page_preview=True)


async def set_mode(client: Client, message: Message, mode: str) -> None:
    session = session_for(message.from_user.id)
    session.mode = mode
    await message.reply_text(
        f"✅ <b>{MODE_NAMES[mode]}</b> selected.\n"
        f"You will receive {MODE_HELP[mode]}.\n\n"
        "Now send your <b>.html</b> test files — you can send many at once."
    )
    if session.queue:
        schedule(client, message.from_user.id, delay=1)


@app.on_message(filters.private & filters.command("all") & allowed)
async def all_command(client: Client, message: Message):
    await set_mode(client, message, MODE_ALL)


@app.on_message(filters.private & filters.command("separate") & allowed)
async def separate_command(client: Client, message: Message):
    await set_mode(client, message, MODE_SEPARATE)


@app.on_message(filters.private & filters.command("mode") & allowed)
async def mode_command(_, message: Message):
    session = session_for(message.from_user.id)
    if session.mode:
        await message.reply_text(f"Current output: <b>{MODE_NAMES[session.mode]}</b>\nSwitch with /all or /separate.")
    else:
        await message.reply_text("No output selected yet. Choose /all or /separate.")


@app.on_message(filters.private & filters.command("cancel") & allowed)
async def cancel_command(_, message: Message):
    session = session_for(message.from_user.id)
    pending = len(session.queue)
    session.queue.clear()
    session.cancel = True
    if session.timer:
        session.timer.cancel()
    await message.reply_text(
        f"🛑 Cancelled. {pending} waiting file(s) removed."
        + (" The file being converted will finish first." if session.running else "")
    )


@app.on_message(filters.private & filters.command("admins") & allowed)
async def admins_command(_, message: Message):
    lines = [f"👑 Owner: <code>{settings.owner_id}</code>"] + [f"• <code>{uid}</code>" for uid in store.admins()]
    if not store.persistent:
        lines.append("\n⚠️ MONGO_URI is not set: admins are forgotten when the bot restarts.")
    await message.reply_text("\n".join(lines))


async def _parse_user_id(message: Message) -> Optional[int]:
    if len(message.command) < 2 or not message.command[1].lstrip("-").isdigit():
        await message.reply_text("Usage: <code>/add 123456789</code> (a numeric Telegram user ID).")
        return None
    return int(message.command[1])


@app.on_message(filters.private & filters.command("add") & owner_only)
async def add_command(_, message: Message):
    user_id = await _parse_user_id(message)
    if user_id is None:
        return
    done = await store.add(user_id)
    await message.reply_text(f"✅ <code>{user_id}</code> can now use the bot." if done else "That user already has access.")


@app.on_message(filters.private & filters.command("remove") & owner_only)
async def remove_command(_, message: Message):
    user_id = await _parse_user_id(message)
    if user_id is None:
        return
    done = await store.remove(user_id)
    await message.reply_text(f"🗑 <code>{user_id}</code> was removed." if done else "That user is not in the list.")


# ------------------------------------------------------------------- uploads
def is_html_document(message: Message) -> bool:
    document = message.document
    if not document:
        return False
    name = (document.file_name or "").lower()
    return name.endswith((".html", ".htm")) or (document.mime_type or "") == "text/html"


def is_pdf_document(message: Message) -> bool:
    document = message.document
    if not document:
        return False
    name = (document.file_name or "").lower()
    return name.endswith(".pdf") or (document.mime_type or "") == "application/pdf"


@app.on_message(filters.private & filters.command("pdf") & allowed)
async def pdf_command(_, message: Message):
    await message.reply_text(
        f"📄 Send me any <b>.pdf</b> file and I will stamp <b>{esc(settings.brand)}</b> on every page, "
        "then send it straight back. No need to pick /all or /separate for this."
    )


async def handle_pdf_stamp(client: Client, message: Message) -> None:
    document = message.document
    name = document.file_name or "document.pdf"
    if document.file_size and document.file_size > settings.max_file_mb * 1024 * 1024:
        await message.reply_text(f"⚠️ <code>{esc(name)}</code> is larger than {settings.max_file_mb} MB.")
        return
    status = await message.reply_text(f"⏳ Branding <code>{esc(name)}</code>…")
    try:
        async with job_slots:
            with tempfile.TemporaryDirectory() as workdir:
                in_path = os.path.join(workdir, "input.pdf")
                await client.download_media(message, file_name=in_path)
                out_path = os.path.join(workdir, "output.pdf")
                pages = await asyncio.to_thread(stamp_pdf, in_path, out_path, settings.brand)
                await client.send_document(
                    message.chat.id, out_path, file_name=f"{os.path.splitext(name)[0]} - {settings.brand}.pdf".replace("♥", "").strip(),
                    caption=f"✅ {pages} page(s) branded with <b>{esc(settings.brand)}</b>",
                )
        await status.delete()
    except PdfStampError as exc:
        await status.edit_text(f"⚠️ {esc(str(exc))}")
    except Exception as exc:
        log.exception("PDF branding failed for %s", name)
        await status.edit_text(f"❌ Could not brand that PDF — {esc((str(exc).strip() or exc.__class__.__name__)[:160])}")


@app.on_message(filters.private & filters.document & allowed)
async def document_handler(client: Client, message: Message):
    if is_pdf_document(message):
        await handle_pdf_stamp(client, message)
        return
    session = session_for(message.from_user.id)
    document = message.document
    if not is_html_document(message):
        await message.reply_text("⚠️ Please send the test as an <b>.html</b> file.")
        return
    if document.file_size and document.file_size > settings.max_file_mb * 1024 * 1024:
        await message.reply_text(f"⚠️ <code>{esc(document.file_name or 'file')}</code> is larger than {settings.max_file_mb} MB.")
        return
    if len(session.queue) >= settings.max_files_per_batch:
        if not session.limit_warned:
            session.limit_warned = True
            await message.reply_text(f"⚠️ A batch can hold {settings.max_files_per_batch} files. Extra files are ignored; send them in the next batch.")
        return
    session.cancel = False
    session.queue.append(message)
    if session.mode is None:
        if not session.prompted:
            session.prompted = True
            await message.reply_text(
                "Which output would you like for these files?",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📘 Complete PDF (/all)", callback_data="mode:all")],
                    [InlineKeyboardButton("📑 Separate PDFs (/separate)", callback_data="mode:separate")],
                ]),
            )
        return
    schedule(client, message.from_user.id)


@app.on_callback_query(filters.regex(r"^mode:(all|separate)$"))
async def mode_callback(client: Client, query: CallbackQuery):
    if not store.is_allowed(query.from_user.id):
        await query.answer("Access restricted.", show_alert=True)
        return
    session = session_for(query.from_user.id)
    session.mode = query.matches[0].group(1)
    session.prompted = False
    await query.answer("Selected")
    await query.message.edit_text(f"✅ <b>{MODE_NAMES[session.mode]}</b> selected. Converting your files…")
    if session.queue:
        schedule(client, query.from_user.id, delay=1)


# ------------------------------------------------------------------ batching
def schedule(client: Client, user_id: int, delay: Optional[float] = None) -> None:
    """Wait for a short quiet period so that a whole album of files is collected, then convert."""
    session = session_for(user_id)
    if session.timer and not session.timer.done():
        session.timer.cancel()

    async def waiter():
        try:
            await asyncio.sleep(settings.batch_wait_seconds if delay is None else delay)
        except asyncio.CancelledError:
            return
        if not session.running:
            await run_queue(client, user_id)

    session.timer = asyncio.create_task(waiter())


async def update_status(session: Session, text: str, last: List[float]) -> None:
    if not session.status or time.monotonic() - last[0] < 2.0:
        return
    last[0] = time.monotonic()
    try:
        await session.status.edit_text(text)
    except MessageNotModified:
        pass
    except Exception:
        log.debug("Status update skipped", exc_info=True)


async def run_queue(client: Client, user_id: int) -> None:
    session = session_for(user_id)
    session.running = True
    try:
        while session.queue and session.mode and not session.cancel:
            batch, session.queue = session.queue[:], []
            session.limit_warned = False
            await convert_batch(client, user_id, session, batch)
    finally:
        session.running = False
        session.status = None
        if session.queue and session.mode:
            schedule(client, user_id, delay=1)


async def convert_batch(client: Client, user_id: int, session: Session, batch: List[Message]) -> None:
    mode = session.mode or MODE_ALL
    total = len(batch)
    session.status = await client.send_message(user_id, f"⏳ <b>{total}</b> file(s) queued — starting conversion…")
    last = [0.0]
    done, failures, warnings = 0, [], []

    for index, message in enumerate(batch, start=1):
        if session.cancel:
            break
        name = message.document.file_name or "test.html"
        await update_status(session, f"⏳ Converting <b>{index}/{total}</b>\n<code>{esc(name)}</code>", last)
        try:
            async with job_slots:
                downloaded = await client.download_media(message, in_memory=True)
                data = bytes(downloaded.getbuffer())
                with tempfile.TemporaryDirectory() as workdir:
                    result = await asyncio.to_thread(
                        convert_test, data, name, mode, settings.brand, workdir, settings.image_workers
                    )
                    for output in result.files:
                        await client.send_document(
                            user_id, output.path, file_name=output.file_name, caption=output.caption,
                            parse_mode=ParseMode.HTML,
                        )
            done += 1
            if result.missing_images:
                warnings.append(f"• <code>{esc(name)}</code>: {result.missing_images} image(s) could not be downloaded and were left out.")
        except Exception as exc:
            log.exception("Conversion failed for %s", name)
            reason = str(exc).strip() or exc.__class__.__name__
            failures.append(f"• <code>{esc(name)}</code> — {esc(reason[:160])}")

    lines = [f"✅ <b>Finished</b> — {done} of {total} file(s) converted."]
    if failures:
        lines.append("\n❌ <b>Could not convert</b>\n" + "\n".join(failures))
    if warnings:
        lines.append("\n⚠️ <b>Notes</b>\n" + "\n".join(warnings))
    try:
        await session.status.edit_text("\n".join(lines))
    except Exception:
        await client.send_message(user_id, "\n".join(lines))


# ------------------------------------------------------- unauthorised users
@app.on_message(filters.private & ~allowed, group=5)
async def restricted(_, message: Message):
    await message.reply_text(
        "⛔ <b>Access restricted.</b>\nThis bot is private. Contact the owner to be added.\n"
        f"Your user ID: <code>{message.from_user.id}</code>"
    )


async def main() -> None:
    await store.load()
    await app.start()
    me = await app.get_me()
    try:
        await app.set_bot_commands([
            BotCommand("start", "Show help"),
            BotCommand("all", "One PDF: questions, answers, solutions"),
            BotCommand("separate", "Question paper + answer key PDFs"),
            BotCommand("mode", "Show the current output"),
            BotCommand("cancel", "Stop the waiting queue"),
            BotCommand("pdf", "Add your brand to a PDF"),
        ])
    except Exception:
        log.warning("Could not set the command menu", exc_info=True)
    log.info("Started as @%s (owner %s, %s admin(s), brand %r)", me.username, settings.owner_id, len(store.admins()), settings.brand)
    await idle()
    await app.stop()


if __name__ == "__main__":
    app.run(main())
