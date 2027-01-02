"""Telegram bot for hackathon approvals, manual triggers, and weekly summaries."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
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
        on_scan_ai_releases: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        self.token = token
        self.default_chat_id = default_chat_id.strip()
        self.db = db
        self.on_approve = on_approve
        self.on_scan_now = on_scan_now
        self.on_summary_now = on_summary_now
        self.on_find_hackathon = on_find_hackathon
        self.on_scan_ai_releases = on_scan_ai_releases
        self.app: Application | None = None

    def get_chat_id(self) -> str | None:
        if self.default_chat_id:
            return self.default_chat_id
        return self.db.get_kv("telegram_chat_id")

    async def send_text(self, text: str, plain: bool = False) -> None:
        """Send a message. Raises on failure so callers do not mark undelivered items as seen.

        plain=True sends without Markdown parsing (use for untrusted text such as feed titles).
        """
        if not self.app:
            raise RuntimeError("Telegram app not ready")
        chat_id = self.get_chat_id()
        if not chat_id:
            raise RuntimeError("No Telegram chat id; open the bot and send /start")
        if plain:
            await self.app.bot.send_message(chat_id=chat_id, text=text)
            return
        try:
            await self.app.bot.send_message(chat_id=chat_id, text=text, parse_mode="Markdown")
        except Exception:
            logger.warning("Markdown send failed; resending as plain text.")
            await self.app.bot.send_message(chat_id=chat_id, text=text)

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

    # ------------------------------------------------------------------ weekly list / digest
    @staticmethod
    def _short(text: object, limit: int = 90) -> str:
        cleaned = re.sub(r"\s+", " ", str(text or "Untitled")).strip()
        parts = [p.strip() for p in cleaned.split(" | ")]
        if len(parts) > 1 and re.search(r"opportunity|invitation|registrations? open", parts[0], re.I):
            cleaned = " | ".join(parts[1:])
        return cleaned if len(cleaned) <= limit else cleaned[: limit - 3] + "..."

    def _build_week_pages(self, days: int = 7, heading: str | None = None, waiting_only: bool = False):
        """Return (pages, waiting_count). Each page is (text, keyboard) and holds up to 4 hackathons."""
        data = self.db.get_weekly_report_data(days=days)
        rows: list[dict] = []
        seen: set = set()
        for h in list(data.get("recent_hackathons") or []) + list(data.get("pending") or []):
            if h.get("id") in seen:
                continue
            seen.add(h.get("id"))
            rows.append(h)
        waiting_all = [h for h in rows if h.get("status") in ("pending_approval", "needs_manual")]
        working = [h for h in rows if h.get("status") == "approved"]
        applied = [h for h in rows if h.get("status") == "applied"]
        skipped = [h for h in rows if h.get("status") == "skipped"]
        other = [h for h in rows if h not in waiting_all + working + applied + skipped]
        waiting = waiting_all[:40]

        title = heading or f"HACKATHONS - LAST {days} DAYS"
        bar = "\u2501" * 18
        header = [f"\U0001F4C5 {title}", bar]
        if not rows:
            return [("\n".join(header + [f"No hackathon emails found in the last {days} days.", "Send /scan to check your inbox right now."]), None)], 0

        summary = (
            f"Found {len(rows)}  |  \u23F3 {len(waiting_all)} waiting  |  \u2705 {len(applied)} applied  |  \u23ED {len(skipped)} skipped"
        )
        pages: list[tuple[str, InlineKeyboardMarkup | None]] = []
        chunks = [waiting[i : i + 4] for i in range(0, len(waiting), 4)]
        n = 0
        for ci, chunk in enumerate(chunks):
            if ci == 0:
                lines = header + [summary, "", f"\u23F3 WAITING FOR YOUR APPROVAL ({len(waiting_all)})", bar]
            else:
                lines = [f"\u23F3 WAITING - part {ci + 1} of {len(chunks)}", bar]
            keyboard_rows = []
            for h in chunk:
                n += 1
                lines += [
                    f"\U0001F539 {n}. {self._short(h.get('title'))}",
                    f"   \U0001F310 {h.get('platform') or 'n/a'}  |  \U0001F3AE {h.get('mode') or 'n/a'}  |  \U0001F465 {h.get('team_rule') or 'n/a'}",
                    f"   \u23F0 Deadline: {h.get('deadline') or 'check the email'}",
                    f"   \U0001F517 {h.get('registration_url') or 'no link'}",
                    "",
                ]
                keyboard_rows.append(
                    [
                        InlineKeyboardButton(f"\u2705 Approve {n}", callback_data=f"lapprove:{h['id']}"),
                        InlineKeyboardButton(f"\u23ED Skip {n}", callback_data=f"lskip:{h['id']}"),
                    ]
                )
            if ci == len(chunks) - 1 and len(waiting_all) > len(waiting):
                lines.append(f"...and {len(waiting_all) - len(waiting)} older ones not shown.")
            pages.append(("\n".join(lines).rstrip(), InlineKeyboardMarkup(keyboard_rows)))

        if not waiting_only:
            tail: list[str] = []
            if not waiting:
                tail += header + [summary]
            if working:
                tail += ["", f"\U0001F6E0 IN PROGRESS ({len(working)})", bar]
                tail += [f"\u2022 {self._short(h.get('title'), 70)}" for h in working[:8]]
            if applied:
                tail += ["", f"\u2705 APPLIED ({len(applied)})", bar]
                tail += [f"\u2022 {self._short(h.get('title'), 70)} ({h.get('platform') or 'n/a'})" for h in applied[:10]]
            if other:
                tail += ["", f"\u26A0\uFE0F NEEDS ATTENTION ({len(other)})", bar]
                tail += [f"\u2022 {self._short(h.get('title'), 70)} - {h.get('status')}" for h in other[:8]]
            if skipped:
                tail += ["", f"\u23ED Skipped: {len(skipped)}"]
            if tail:
                pages.append(("\n".join(tail).strip(), None))
        return pages, len(waiting_all)

    async def _send_week_list(self, update: Update, days: int = 7) -> None:
        pages, _ = self._build_week_pages(days=days)
        for text, keyboard in pages:
            await update.message.reply_text(text[:4000], reply_markup=keyboard, disable_web_page_preview=True)

    async def _cmd_week(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        days = 7
        if context.args and context.args[0].isdigit():
            days = max(1, min(60, int(context.args[0])))
        await self._send_week_list(update, days)

    async def _cmd_pending(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        pages, _ = self._build_week_pages(days=60, heading="WAITING FOR YOUR APPROVAL", waiting_only=True)
        for text, keyboard in pages:
            await update.message.reply_text(text[:4000], reply_markup=keyboard, disable_web_page_preview=True)

    async def send_digest(self) -> bool:
        """Morning digest: only sent when something is waiting for approval."""
        if not self.app:
            return False
        chat_id = self.get_chat_id()
        if not chat_id:
            return False
        pages, waiting = self._build_week_pages(days=14, heading="GOOD MORNING - HACKATHON DIGEST", waiting_only=True)
        if not waiting:
            return False
        for text, keyboard in pages:
            await self.app.bot.send_message(chat_id=chat_id, text=text[:4000], reply_markup=keyboard, disable_web_page_preview=True)
        return True

    def _waiting_rows(self) -> list[dict]:
        """Hackathons waiting for approval, in the same order as the /pending list."""
        data = self.db.get_weekly_report_data(days=60)
        rows: list[dict] = []
        seen: set = set()
        for h in list(data.get("recent_hackathons") or []) + list(data.get("pending") or []):
            if h.get("id") in seen:
                continue
            seen.add(h.get("id"))
            if h.get("status") in ("pending_approval", "needs_manual"):
                rows.append(h)
        return rows[:40]

    @staticmethod
    def _manual_followup(outcome: str, hackathon_id: int) -> tuple[str, InlineKeyboardMarkup | None]:
        """Add next steps and Done/Skip buttons to NEEDS_MANUAL results."""
        if not outcome.startswith("[NEEDS_MANUAL]"):
            return outcome, None
        hints = {
            "(session_expired)": "Your saved Unstop session cookie expired. Re-run scripts/save_unstop_session.py "
            "and update UNSTOP_STORAGE_STATE_JSON.",
            "(bot_check)": "A CAPTCHA / bot check paused the flow. The robot does not solve these.",
            "(otp_required)": "An OTP prompt paused the flow. Only you can enter it.",
            "(invalid_credentials)": "Unstop rejected the saved login. Check PLATFORM_CREDENTIALS_JSON.",
        }
        for marker, hint in hints.items():
            if marker in outcome:
                outcome += f"\n\n\u26A0\uFE0F {hint}"
                break
        outcome += (
            "\n\nWhat to do:\n"
            "1) Open the link above and register yourself.\n"
            "2) Come back and tap Done so it moves to your applied list."
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("\u2705 Done - I registered", callback_data=f"done:{hackathon_id}"),
                    InlineKeyboardButton("\u23ED Skip", callback_data=f"skip:{hackathon_id}"),
                ]
            ]
        )
        return outcome, keyboard

    async def _approve_by_number(self, update: Update, number: int) -> None:
        owner = self.get_chat_id()
        if not update.effective_chat or (owner and str(update.effective_chat.id) != str(owner)):
            return
        rows = self._waiting_rows()
        if not 1 <= number <= len(rows):
            await update.message.reply_text(
                f"I only see {len(rows)} hackathon(s) waiting. Send /pending to see the numbered list first."
            )
            return
        hackathon = rows[number - 1]
        hackathon_id = hackathon["id"]
        title = self._short(hackathon.get("title"), 70)
        self.db.update_hackathon_status(hackathon_id, "approved", "Approved by user (typed)")
        await update.message.reply_text(f"Approved #{number}: {title}\nRegistering now...")
        outcome = await self.on_approve(hackathon_id)
        outcome, keyboard = self._manual_followup(outcome, hackathon_id)
        await update.message.reply_text(outcome, reply_markup=keyboard)

    async def _cmd_checkcreds(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Show which platform logins are saved, without revealing passwords."""
        owner = self.get_chat_id()
        if not update.effective_chat or (owner and str(update.effective_chat.id) != str(owner)):
            return
        from src.config import load_platform_credentials

        try:
            creds = load_platform_credentials()
        except Exception as exc:
            await update.message.reply_text(f"Could not read PLATFORM_CREDENTIALS_JSON: {str(exc)[:200]}")
            return

        def mask(email: str) -> str:
            name, _, domain = email.partition("@")
            return f"{name[:2]}***@{domain}" if domain else f"{email[:2]}***"

        lines = ["\U0001F510 Saved platform logins (passwords hidden)", "\u2501" * 18]
        for platform in ("devpost", "unstop", "devfolio", "luma"):
            c = creds.get(platform) or {}
            if c.get("email") and c.get("password"):
                lines.append(f"\u2705 {platform}: {mask(c['email'])} + password saved")
            elif c:
                lines.append(f"\u26A0\uFE0F {platform}: found {sorted(c.keys())} but need both email and password")
            else:
                lines.append(f"\u274C {platform}: nothing saved")
        extra = [k for k in creds if k not in ("devpost", "unstop", "devfolio", "luma")]
        if extra:
            lines.append(f"Other names found: {extra}")
        await update.message.reply_text("\n".join(lines))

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
                "/week - Hackathons from the last 7 days (also: /week 14)\n"
                "/pending - Hackathons waiting for your approval\n"
                "/status - View applied & pending count\n"
                "/releases - Manually check AI releases now\n"
                "/scanreleases - Alias for /releases\n"
                "/releasestatus - AI monitor status\n"
                "/sources - Show monitored AI release sources\n\n"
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
        text = update.message.text.strip()
        if not text or text.startswith("/"):
            return
        lowered = text.lower()
        if lowered in ("list", "week", "my list", "weekly list", "week list", "this week", "last week"):
            await self._send_week_list(update, 7)
            return
        if lowered in ("pending", "waiting"):
            await self._cmd_pending(update, context)
            return
        if re.search(r"\b(week|weekly|7 days|seven days|month)\b", lowered) and re.search(
            r"\b(list|hackathons?|scan|emails?|mails?|show|give)\b", lowered
        ):
            await self._send_week_list(update, 30 if "month" in lowered else 7)
            return
        by_number = re.fullmatch(
            r"(?:please\s+)?(?:now\s+)?(?:register|apply|approve)(?:\s+(?:for|to|me|that|the|this|number|no\.?|hackathon|event|one|#))*\s*"
            r"(?:(\d{1,2})(?:st|nd|rd|th)?|(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth))"
            r"(?:\s+(?:hackathon|event|one))?[.!]?",
            lowered,
        )
        if by_number:
            words = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth"]
            number = int(by_number.group(1)) if by_number.group(1) else words.index(by_number.group(2)) + 1
            await self._approve_by_number(update, number)
            return
        for prefix in ("find ", "search ", "register ", "apply "):
            if lowered.startswith(prefix):
                query = text[len(prefix):].strip()
                if query:
                    await self._handle_find_query(update, query)
                    return
        await self._handle_chat(update, context, text)

    async def _handle_chat(self, update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
        """Free-form AI chat with memory (last turns are stored in the database)."""
        owner = self.get_chat_id()
        if not update.effective_chat or (owner and str(update.effective_chat.id) != str(owner)):
            return  # only answer the owner of this bot
        try:
            await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
        except Exception:
            pass
        try:
            reply = await asyncio.to_thread(self._chat_reply, text)
        except Exception as exc:
            logger.exception("AI chat failed")
            reply = f"Sorry, my AI brain hit an error. Try again in a minute.\n({str(exc)[:200]})"
        await update.message.reply_text(reply[:4000])

    def _chat_reply(self, text: str) -> str:
        from src.ai.openrouter_client import OpenRouterClient

        try:
            history = json.loads(self.db.get_kv("chat_history") or "[]")
        except Exception:
            history = []
        known = ""
        try:
            data = self.db.get_weekly_report_data(days=21)

            def row(h: dict) -> str:
                return (
                    f"- {h.get('title')} | {h.get('platform')} | deadline: {h.get('deadline') or 'unknown'}"
                    f" | status: {h.get('status') or 'pending'} | {h.get('registration_url') or ''}"
                )

            pending = [row(h) for h in (data.get("pending") or [])[:10]]
            applied = [row(h) for h in (data.get("all_applied") or [])[:10]]
            known = (
                "Hackathons found in his inbox, waiting for his approval:\n" + ("\n".join(pending) or "none")
                + "\n\nHackathons already applied to:\n" + ("\n".join(applied) or "none")
            )
        except Exception:
            logger.exception("Could not load hackathon context for chat")
        system = (
            "You are Hackathon Hunter, a sharp, friendly personal AI assistant for Cain, a first-year AI & ML "
            "student at CIT Chennai, India. You help him pick, plan and finish hackathons (he prefers free, online, "
            "beginner-friendly AI/ML and software events) and answer any other question he asks. Use the "
            "conversation so far to understand follow-ups like 'that first one'. Use the hackathon list below "
            "when relevant. You cannot browse the internet yourself: for a live search tell him to type "
            "'find <hackathon name>', and to check his inbox he can send /scan. Never invent deadlines, prizes or "
            "links; say when you are unsure. Reply in plain text only (no markdown symbols), under 180 words, "
            "with a few emojis.\n\n" + known
        )
        transcript = "\n".join(f"{m['role'].capitalize()}: {m['content']}" for m in history[-10:])
        prompt = (transcript + "\n" if transcript else "") + f"User: {text}\nAssistant:"
        reply = OpenRouterClient().chat(system, prompt, temperature=0.4).strip()
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": reply})
        self.db.set_kv("chat_history", json.dumps(history[-12:]))
        return reply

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

    async def _cmd_releases(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.message.reply_text("Checking AI release sources now...")
        if not self.on_scan_ai_releases:
            await update.message.reply_text("AI release scan handler is not configured.")
            return
        try:
            result = await self.on_scan_ai_releases()
        except Exception as exc:
            logger.exception("Manual AI release scan failed")
            result = f"AI release scan failed: {str(exc)[:300]}"
        await update.message.reply_text(result or "AI release scan finished.")

    async def _cmd_release_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        raw = self.db.get_kv("ai_news_seen_urls_v1")
        try:
            tracked = len(json.loads(raw)) if raw else 0
        except (TypeError, ValueError):
            tracked = 0
        enabled = os.getenv("AI_NEWS_ENABLED", "false").lower() in ("1", "true", "yes", "on")
        interval = os.getenv("AI_NEWS_POLL_INTERVAL_MINUTES", "30")
        await update.message.reply_text(
            f"AI Release Intelligence: {'ENABLED' if enabled else 'DISABLED'}\n"
            f"Automatic interval: every {interval} minutes\n"
            f"Previously tracked release links: {tracked}\n"
            "Use /releases to run a manual check now."
        )

    async def _cmd_release_sources(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        from src.ai_news.sources import FEEDS, GITHUB_RELEASES
        lines = ["AI release sources:"]
        lines.extend(f"• {name} (RSS/Atom)" for name in FEEDS)
        lines.append(f"• GitHub releases ({len(GITHUB_RELEASES)} projects)")
        await update.message.reply_text("\n".join(lines))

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
        from_list = action.startswith("l")
        if from_list:
            action = action[1:]
        hackathon_id = int(raw_id)
        hackathon = self.db.get_hackathon(hackathon_id)
        if not hackathon:
            await query.message.reply_text("Hackathon record not found.")
            return
        title = self._short(hackathon.get("title"), 70)

        if action == "skip":
            self.db.update_hackathon_status(hackathon_id, "skipped", "Skipped by user")
            if from_list:
                await self._drop_row(query, hackathon_id)
                await query.message.reply_text(f"\u23ED Skipped: {title}")
            else:
                await query.edit_message_text(f"Skipped: {hackathon['title']}")
            return

        if action == "done":
            self.db.update_hackathon_status(hackathon_id, "applied", "Registered manually by user")
            await query.edit_message_text(f"\u2705 Marked as applied: {title}\nGood luck!")
            return

        if action == "approve":
            self.db.update_hackathon_status(hackathon_id, "approved", "Approved by user")
            if from_list:
                await self._drop_row(query, hackathon_id)
                await query.message.reply_text(f"Approved! Registering for {title}...")
            else:
                await query.edit_message_text(f"Approved! Registering for {hackathon['title']}...")
            outcome = await self.on_approve(hackathon_id)
            outcome, keyboard = self._manual_followup(outcome, hackathon_id)
            await query.message.reply_text(outcome, reply_markup=keyboard)

    async def _drop_row(self, query, hackathon_id: int) -> None:
        """Remove the tapped hackathon's buttons from a list page, keeping the others."""
        try:
            rows = [
                list(row)
                for row in query.message.reply_markup.inline_keyboard
                if not any((b.callback_data or "").endswith(f":{hackathon_id}") for b in row)
            ]
            await query.edit_message_reply_markup(InlineKeyboardMarkup(rows) if rows else None)
        except Exception:
            logger.exception("Could not update list buttons")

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
        app.add_handler(CommandHandler("week", self._cmd_week))
        app.add_handler(CommandHandler("list", self._cmd_week))
        app.add_handler(CommandHandler("pending", self._cmd_pending))
        app.add_handler(CommandHandler("checkcreds", self._cmd_checkcreds))
        app.add_handler(CommandHandler("releases", self._cmd_releases))
        app.add_handler(CommandHandler("scanreleases", self._cmd_releases))
        app.add_handler(CommandHandler("releasestatus", self._cmd_release_status))
        app.add_handler(CommandHandler("sources", self._cmd_release_sources))
        app.add_handler(CallbackQueryHandler(self._on_button))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_text_message))
        self.app = app
        return app
