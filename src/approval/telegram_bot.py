"""Telegram bot for hackathon approvals, manual triggers, and weekly summaries."""

from __future__ import annotations

import logging
from typing import Awaitable, Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from src.storage.db import Database

logger = logging.getLogger(__name__)


class ApprovalBot:
    """Manages Telegram approval cards and user commands."""

    def __init__(
        self,
        token: str,
        default_chat_id: str,
        db: Database,
        on_approve: Callable[[int], Awaitable[str]],
        on_scan_now: Callable[[], Awaitable[str]],
        on_summary_now: Callable[[], Awaitable[str]],
        on_find_hackathon: Callable[[str, Callable[[str], Awaitable[None]] | None], Awaitable[str]] | None = None,
    ) -> None:
        self.token = token
        self.default_chat_id = default_chat_id.strip()
        self.db = db
        self.on_approve = on_approve
        self.on_scan_now = on_scan_now
        self.on_summary_now = on_summary_now
        self.on_find_hackathon = on_find_hackathon
        self.app: Application | None = None

    def get_chat_id(self) -> str | None:
        if self.default_chat_id:
            return self.default_chat_id
        return self.db.get_kv("telegram_chat_id")

    async def send_text(self, text: str) -> None:
        if not self.app:
            return
        chat_id = self.get_chat_id()
        if not chat_id:
            logger.warning("No TELEGRAM_CHAT_ID yet. Open your bot on Telegram and send /start.")
            return
        await self.app.bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown")

    async def send_approval_request(self, hackathon: dict) -> None:
        if not self.app:
            return
        chat_id = self.get_chat_id()
        if not chat_id:
            logger.warning("Skipping Telegram alert for '%s' until /start is sent.", hackathon["title"])
            return

        hid = hackathon["id"]
        text = (
            f"*New Hackathon Detected*\n\n"
            f"*Title:* {hackathon['title']}\n"
            f"*Platform:* {hackathon['platform']}\n"
            f"*Deadline:* {hackathon.get('deadline') or 'Check link'}\n"
            f"*Mode:* {hackathon.get('mode') or 'unknown'} | *Team:* {hackathon.get('team_rule') or 'unknown'}\n"
            f"*Summary:* {hackathon.get('summary') or ''}\n\n"
            f"Link: {hackathon['registration_url']}\n\n"
            f"Can I register you for this hackathon with your saved credentials?"
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Approve & Register", callback_data=f"approve:{hid}"),
                    InlineKeyboardButton("Skip", callback_data=f"skip:{hid}"),
                ]
            ]
        )
        try:
            await self.app.bot.send_message(chat_id=chat_id, text=text, reply_markup=keyboard, parse_mode="Markdown")
        except Exception:
            # Email text can contain characters that break Telegram Markdown; resend as plain text.
            logger.warning("Markdown send failed for '%s'; resending as plain text.", hackathon["title"])
            await self.app.bot.send_message(chat_id=chat_id, text=text.replace("*", ""), reply_markup=keyboard)

    async def _cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat:
            chat_id = str(update.effective_chat.id)
            self.db.set_kv("telegram_chat_id", chat_id)
            await update.message.reply_text(
                f"Connected! Your Chat ID (`{chat_id}`) is saved.\n\n"
                "Commands:\n"
                "/scan - Check inbox right now\n"
                "/find <name> - Search Devpost/Unstop/Devfolio/Luma & apply\n"
                "/summary - Get weekly summary now\n"
                "/status - View applied & pending count\n\n"
                "You can also just type any hackathon name directly!",
                parse_mode="Markdown",
            )

    async def _cmd_scan(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("Scanning inbox for hackathon emails...")
        try:
            result = await self.on_scan_now()
        except Exception as exc:
            logger.exception("Manual /scan failed")
            result = f"Scan failed: {exc}"
        await update.message.reply_text(result)

    async def _cmd_find(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = " ".join(context.args).strip() if context.args else ""
        if not query:
            await update.message.reply_text("Usage: `/find <hackathon name>` (or just type the hackathon name).", parse_mode="Markdown")
            return
        await self._handle_find_query(update, query)

    async def _on_text_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.text:
            return
        query = update.message.text.strip()
        if query and not query.startswith("/"):
            await self._handle_find_query(update, query)

    async def _handle_find_query(self, update: Update, query: str) -> None:
        if not self.on_find_hackathon:
            await update.message.reply_text("Search handler is not configured.")
            return
        status_msg = await update.message.reply_text(
            f"Searching Devpost, Unstop, Devfolio & Luma for *{query}*...\nEstimated time: ~20s",
            parse_mode="Markdown",
        )

        async def update_progress(msg: str) -> None:
            await status_msg.edit_text(msg, parse_mode="Markdown")

        try:
            result = await self.on_find_hackathon(query, update_progress)
        except Exception as exc:
            logger.exception("Hackathon search failed")
            result = f"Search failed: {exc}"
        await status_msg.edit_text(result)

    async def _cmd_summary(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        report = await self.on_summary_now()
        await update.message.reply_text(report, parse_mode="Markdown")

    async def _cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        data = self.db.get_weekly_report_data(days=7)
        await update.message.reply_text(
            f"Applied total: {len(data['all_applied'])}\n"
            f"Pending approval / manual: {len(data['pending'])}\n"
            f"Emails handled (7d): {sum(int(r['cnt']) for r in data['email_stats'])}"
        )

    async def _on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query or not query.data:
            return
        await query.answer()

        action, raw_id = query.data.split(":", 1)
        hackathon_id = int(raw_id)
        hackathon = self.db.get_hackathon(hackathon_id)
        if not hackathon:
            await query.edit_message_text("Hackathon record not found.")
            return

        if action == "skip":
            self.db.update_hackathon_status(hackathon_id, "skipped", "Skipped by user")
            await query.edit_message_text(f"Skipped: {hackathon['title']}")
            return

        if action == "approve":
            self.db.update_hackathon_status(hackathon_id, "approved", "Approved by user")
            await query.edit_message_text(f"Approved! Registering for {hackathon['title']}...")
            outcome = await self.on_approve(hackathon_id)
            await query.message.reply_text(outcome)

    def build(self, post_init=None) -> Application:
        builder = Application.builder().token(self.token)
        if post_init is not None:
            builder = builder.post_init(post_init)
        app = builder.build()
        app.add_handler(CommandHandler("start", self._cmd_start))
        app.add_handler(CommandHandler("scan", self._cmd_scan))
        app.add_handler(CommandHandler("find", self._cmd_find))
        app.add_handler(CommandHandler("summary", self._cmd_summary))
        app.add_handler(CommandHandler("status", self._cmd_status))
        app.add_handler(CallbackQueryHandler(self._on_button))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_text_message))
        self.app = app
        return app
