"""Main 24/7 service entrypoint combining APScheduler and the Telegram approval bot."""

from __future__ import annotations

import asyncio
import logging
import os
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.ai.extractor import extract_hackathon_details
from src.ai.openrouter_client import OpenRouterClient, OpenRouterConfigError
from src.ai.summarizer import build_weekly_summary
from src.ai_news.monitor import AIReleaseMonitor
from src.approval.telegram_bot import ApprovalBot
from src.config import Settings
from src.mail.client import GmailImapClient
from src.mail.composio_client import ComposioGmailClient
from src.mail.triager import classify_mail_locally
from src.registrar.runner import run_registration
from src.registrar.search import search_hackathons_by_name
from src.storage.db import Database

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)  # keep bot token out of logs
logger = logging.getLogger("hackathon-agent")


class HackathonAgentService:
    """Orchestrates email monitoring, approvals, auto-registration, and weekly digests."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # One headless Chromium at a time: concurrent browsers risk OOM on a small instance.
        self._registration_lock = asyncio.Lock()
        self.db = Database(database_url=settings.database_url, sqlite_path=settings.sqlite_path)
        if settings.composio_api_key:
            self.mail: ComposioGmailClient | GmailImapClient = ComposioGmailClient(
                api_key=settings.composio_api_key,
                connected_account_id=settings.composio_gmail_account_id,
                target_email=settings.gmail_address,
                user_id=settings.composio_user_id,
            )
            logger.info("Using Composio OAuth Gmail client.")
        else:
            self.mail = GmailImapClient(
                address=settings.gmail_address,
                app_password=settings.gmail_app_password,
                imap_host=settings.imap_host,
            )
        self.mail2: ComposioGmailClient | None = None
        second_account = os.getenv("COMPOSIO_GMAIL_ACCOUNT_ID_2", "").strip()
        if settings.composio_api_key and second_account:
            self.mail2 = ComposioGmailClient(
                api_key=settings.composio_api_key,
                connected_account_id=second_account,
                target_email="",
                user_id=settings.composio_user_id,
            )
            logger.info("Second Gmail inbox enabled.")
        self.llm: OpenRouterClient | None = None
        if settings.openrouter_api_key:
            self.llm = OpenRouterClient(
                api_key=settings.openrouter_api_key,
                model=settings.openrouter_model,
                site_url=settings.openrouter_site_url,
                app_name=settings.openrouter_app_name,
            )
        else:
            logger.warning(
                "OPENROUTER_API_KEY is not set (create one at https://openrouter.ai/keys). "
                "Running with keyword/heuristic fallback until configured."
            )

        self.bot = ApprovalBot(
            token=settings.telegram_bot_token,
            default_chat_id=settings.telegram_chat_id,
            db=self.db,
            on_approve=self.handle_approval,
            on_scan_now=self.poll_inbox,
            on_summary_now=self.send_weekly_summary,
            on_find_hackathon=self.search_and_prompt,
            on_scan_ai_releases=self.poll_ai_releases,
        )
        self.ai_news = AIReleaseMonitor(self.db, self.bot.send_text)

    async def poll_ai_releases(self) -> str:
        try:
            result = await self.ai_news.poll()
            logger.info(result)
            return result
        except Exception as exc:
            logger.exception("AI release intelligence poll failed")
            return f"AI release scan failed: {str(exc)[:300]}"

    async def poll_inbox(self) -> str:
        """Fetch recent emails, apply mail rules, detect hackathons, and send approval prompts."""
        if not self.mail.is_configured():
            return "Email not configured (set COMPOSIO_API_KEY, or GMAIL_ADDRESS + GMAIL_APP_PASSWORD)."

        polling_cfg = self.settings.rules.get("polling", {})
        mail_cfg = self.settings.rules.get("mail_handling", {})
        labels = mail_cfg.get("labels", {})
        auto_label = bool(mail_cfg.get("auto_label", True))
        auto_archive_news = bool(mail_cfg.get("auto_archive_newsletters", False))

        emails = []
        scan_errors: list[str] = []
        for mail_client in [self.mail] + ([self.mail2] if self.mail2 else []):
            try:
                fetched = await asyncio.to_thread(
                    mail_client.fetch_recent_emails,
                    int(polling_cfg.get("lookback_days", 3)),
                    int(polling_cfg.get("max_emails_per_run", 40)),
                )
            except Exception as exc:
                logger.exception("Mail fetch failed for one inbox")
                scan_errors.append(str(exc)[:150])
                continue
            emails.extend((mail_client, mail_item) for mail_item in fetched)
        if not emails and scan_errors:
            return f"Scan failed: {scan_errors[0]}"

        new_count = 0
        hackathon_count = 0

        for mail_client, item in emails:
            if self.db.is_email_processed(item.message_id):
                continue
            new_count += 1

            local_cat = classify_mail_locally(item, self.settings.rules)
            if local_cat == "newsletter":
                action = "labeled_newsletter" if auto_label else "logged"
                if auto_label:
                    await asyncio.to_thread(
                        mail_client.apply_label,
                        item.uid,
                        labels.get("newsletter", "AI/Newsletters"),
                        auto_archive_news,
                    )
                self.db.mark_email_processed(item.message_id, item.sender, item.subject, "newsletter", action)
                continue

            if local_cat != "hackathon_candidate":
                self.db.mark_email_processed(item.message_id, item.sender, item.subject, "other", "ignored")
                continue

            try:
                extracted = await asyncio.to_thread(
                    extract_hackathon_details,
                    item.subject,
                    item.sender,
                    item.body_text,
                    item.links,
                    self.llm,
                )
            except OpenRouterConfigError as exc:
                logger.error("%s", exc)
                return str(exc)

            if not extracted.is_hackathon:
                self.db.mark_email_processed(item.message_id, item.sender, item.subject, "non_hackathon", "ignored")
                continue

            hackathon_count += 1
            if auto_label:
                await asyncio.to_thread(
                    mail_client.apply_label,
                    item.uid,
                    labels.get("hackathon", "AI/Hackathons"),
                    False,
                )

            hid = self.db.create_hackathon(
                message_id=item.message_id,
                title=extracted.title,
                platform=extracted.platform,
                registration_url=extracted.registration_url,
                deadline=extracted.deadline,
                mode=extracted.mode,
                team_rule=extracted.team_rule,
                summary=extracted.summary,
                status="pending_approval",
            )
            self.db.mark_email_processed(item.message_id, item.sender, item.subject, "hackathon", "sent_for_approval")
            hackathon_row = self.db.get_hackathon(hid)
            if hackathon_row:
                await self.bot.send_approval_request(hackathon_row)

        summary = f"Scan complete: {new_count} new email(s) checked, {hackathon_count} hackathon(s) sent for approval."
        if scan_errors:
            summary += f" Warning: one inbox failed ({scan_errors[0]})."
        logger.info(summary)
        return summary

    async def handle_approval(self, hackathon_id: int) -> str:
        """Run Playwright registration once the user taps Approve."""
        async with self._registration_lock:
            hackathon = self.db.get_hackathon(hackathon_id)
            if not hackathon:
                return "Hackathon not found."

            storage_state_json = (
                self.db.get_kv("unstop_storage_state") if hackathon["platform"] == "unstop" else None
            )
            result = await run_registration(
                platform=hackathon["platform"],
                url=hackathon["registration_url"],
                profile=self.settings.profile,
                all_creds=self.settings.platform_credentials,
                storage_state_json=storage_state_json,
            )
            self.db.update_hackathon_status(hackathon_id, result.status, result.message)
            self.db.record_application(
                hackathon_id=hackathon_id,
                platform=hackathon["platform"],
                status=result.status,
                confirmation_ref=result.confirmation_ref,
                error_message="" if result.status == "applied" else result.message,
            )
            return f"[{result.status.upper()}] {hackathon['title']}\n{result.message}"

    async def search_and_prompt(self, query: str, on_progress=None) -> str:
        """Search Devpost/Unstop/Devfolio/Luma by hackathon name and send approval cards."""
        matches = await search_hackathons_by_name(query, on_progress=on_progress)
        if not matches:
            return f"No hackathons found for '{query}' across Devpost, Unstop, Devfolio, or Luma."

        sent = 0
        for item in matches[:3]:
            synthetic_id = f"search:{item.platform}:{item.url}"
            hid = self.db.create_hackathon(
                message_id=synthetic_id,
                title=item.title,
                platform=item.platform,
                registration_url=item.url,
                deadline="Check link",
                mode="unknown",
                team_rule="Check details",
                summary=f"Found via search for '{query}' on {item.platform}.",
                status="pending_approval",
            )
            row = self.db.get_hackathon(hid)
            if row:
                await self.bot.send_approval_request(row)
                sent += 1

        return f"Found {sent} match(es) for '{query}'. Tap 'Approve & Register' above on the one you want!"

    async def send_weekly_summary(self) -> str:
        """Compile and send the weekly summary report."""
        report_data = self.db.get_weekly_report_data(days=7)
        report = await asyncio.to_thread(build_weekly_summary, report_data, self.llm)
        await self.bot.send_text(report)
        return report

    async def send_daily_digest(self) -> None:
        """Morning digest of hackathons waiting for approval (skipped when nothing is waiting)."""
        try:
            await self.bot.send_digest()
        except Exception:
            logger.exception("Daily digest failed")

    def run(self) -> None:
        if not self.settings.telegram_bot_token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is required to run the service.")

        tz = ZoneInfo(self.settings.timezone)
        scheduler = AsyncIOScheduler(timezone=tz)

        async def on_startup(app) -> None:
            scheduler.add_job(
                self.poll_inbox,
                "interval",
                minutes=self.settings.poll_interval_minutes,
                id="poll_inbox",
                replace_existing=True,
            )
            if self.settings.ai_news_enabled:
                scheduler.add_job(
                    self.poll_ai_releases,
                    "interval",
                    minutes=self.settings.ai_news_poll_interval_minutes,
                    id="ai_release_intelligence",
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
                logger.info("AI release intelligence enabled; polling every %s minutes.", self.settings.ai_news_poll_interval_minutes)
            else:
                logger.info("AI release intelligence is disabled (AI_NEWS_ENABLED=false).")
            scheduler.add_job(
                self.send_weekly_summary,
                "cron",
                day_of_week=self.settings.weekly_summary_day,
                hour=self.settings.weekly_summary_hour,
                minute=self.settings.weekly_summary_minute,
                id="weekly_summary",
                replace_existing=True,
            )
            scheduler.add_job(
                self.send_daily_digest,
                "cron",
                hour=int(os.getenv("DAILY_DIGEST_HOUR", "8")),
                minute=0,
                id="daily_digest",
                replace_existing=True,
            )
            scheduler.start()
            logger.info(
                "Scheduler started: polling every %s min; weekly summary %s %02d:%02d (%s).",
                self.settings.poll_interval_minutes,
                self.settings.weekly_summary_day,
                self.settings.weekly_summary_hour,
                self.settings.weekly_summary_minute,
                self.settings.timezone,
            )

        app = self.bot.build(post_init=on_startup)
        logger.info("Starting Telegram bot & background worker...")
        app.run_polling(drop_pending_updates=False)


def main() -> None:
    settings = Settings()
    service = HackathonAgentService(settings)
    service.run()


if __name__ == "__main__":
    main()
