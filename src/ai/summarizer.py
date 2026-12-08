"""Weekly summary report builder using DB state and optional OpenRouter polish."""

from __future__ import annotations

import logging
from typing import Any

from src.ai.openrouter_client import OpenRouterClient

logger = logging.getLogger(__name__)


def build_weekly_summary(report_data: dict[str, Any], client: OpenRouterClient | None = None) -> str:
    """Generate a concise weekly Telegram/Markdown report of hackathons and mail handling."""
    applied = report_data.get("all_applied", [])
    recent = report_data.get("recent_hackathons", [])
    pending = report_data.get("pending", [])
    email_stats = report_data.get("email_stats", [])

    applied_this_week = [h for h in recent if h.get("status") == "applied"]
    skipped_this_week = [h for h in recent if h.get("status") == "skipped"]
    total_emails = sum(int(row.get("cnt", 0)) for row in email_stats)

    lines = [
        "*Weekly Hackathon & Mail Summary*",
        "",
        f"*Applied This Week ({len(applied_this_week)}):*",
    ]
    if applied_this_week:
        for h in applied_this_week:
            lines.append(f"- {h['title']} ({h['platform']}) | Deadline: {h.get('deadline') or 'N/A'}")
    else:
        lines.append("- None this week.")

    lines.extend(["", f"*Total Applied So Far ({len(applied)}):*"])
    for h in applied[:10]:
        lines.append(f"- {h['title']} ({h['platform']})")
    if not applied:
        lines.append("- No registrations recorded yet.")

    lines.extend(["", f"*Pending Approval / Manual Action ({len(pending)}):*"])
    if pending:
        for h in pending[:10]:
            lines.append(f"- #{h['id']} {h['title']} [{h['status']}] | Deadline: {h.get('deadline') or 'N/A'}")
    else:
        lines.append("- Nothing pending.")

    lines.extend([
        "",
        f"*Skipped This Week:* {len(skipped_this_week)}",
        f"*Emails Handled (Last 7 Days):* {total_emails}",
    ])
    for stat in email_stats:
        lines.append(f"  - {stat['category']} ({stat['action_taken']}): {stat['cnt']}")

    draft = "\n".join(lines)

    if client is not None and (applied_this_week or pending or total_emails > 0):
        try:
            ai_note = client.chat(
                system_prompt="Add a 2-sentence encouraging takeaway and next-action tip based on these weekly hackathon stats.",
                user_prompt=draft,
                temperature=0.4,
            )
            draft = f"{draft}\n\n*AI Note:* {ai_note}"
        except Exception as exc:
            logger.warning("Skipping AI note in weekly summary: %s", exc)

    return draft
