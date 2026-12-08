"""AI-assisted extraction of hackathon details from emails."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from src.ai.openrouter_client import OpenRouterClient, OpenRouterConfigError

logger = logging.getLogger(__name__)

EXTRACTION_SYSTEM_PROMPT = """You extract hackathon / coding competition invitations from emails.
Return ONLY valid JSON with these exact keys:
{
  "is_hackathon": boolean,
  "title": string,
  "platform": "devpost" | "unstop" | "devfolio" | "luma" | "eventbrite" | "google_form" | "other",
  "registration_url": string,
  "deadline": string,
  "mode": "online" | "offline" | "hybrid" | "unknown",
  "team_rule": string,
  "summary": string
}
Rules:
- Set is_hackathon=false for generic newsletters, job alerts, receipts, or non-hackathon promos unless a clear competition registration link is present.
- Pick the single best direct registration URL from the email links.
- Keep summary under 220 characters.
"""

PLATFORM_PATTERNS: tuple[tuple[str, str], ...] = (
    ("devpost.com", "devpost"),
    ("unstop.com", "unstop"),
    ("devfolio.co", "devfolio"),
    ("lu.ma", "luma"),
    ("luma.com", "luma"),
    ("eventbrite.", "eventbrite"),
    ("docs.google.com/forms", "google_form"),
    ("forms.gle", "google_form"),
)


@dataclass
class ExtractedHackathon:
    is_hackathon: bool
    title: str
    platform: str
    registration_url: str
    deadline: str
    mode: str
    team_rule: str
    summary: str


def detect_platform(url: str) -> str:
    lowered = url.lower()
    for needle, platform in PLATFORM_PATTERNS:
        if needle in lowered:
            return platform
    return "other"


def _heuristic_fallback(subject: str, body: str, links: list[str]) -> ExtractedHackathon:
    """Fallback when OpenRouter is unavailable or rate-limited."""
    best_url = ""
    for link in links:
        if detect_platform(link) != "other":
            best_url = link
            break
    if not best_url and links:
        best_url = links[0]

    deadline_match = re.search(
        r"(?:deadline|last date|closes?|register by)[:\s-]+([A-Za-z0-9,\s/-]{4,30})",
        body,
        flags=re.IGNORECASE,
    )
    return ExtractedHackathon(
        is_hackathon=bool(best_url),
        title=subject.strip()[:120] or "Hackathon Opportunity",
        platform=detect_platform(best_url),
        registration_url=best_url,
        deadline=deadline_match.group(1).strip() if deadline_match else "Check email",
        mode="unknown",
        team_rule="Check details",
        summary=body[:180].replace("\n", " ").strip(),
    )


def extract_hackathon_details(
    subject: str,
    sender: str,
    body: str,
    links: list[str],
    client: OpenRouterClient | None,
) -> ExtractedHackathon:
    """Parse email content into structured hackathon metadata."""
    if client is None:
        return _heuristic_fallback(subject, body, links)

    user_prompt = (
        f"Sender: {sender}\n"
        f"Subject: {subject}\n"
        f"Links found:\n" + "\n".join(links[:15]) + "\n\n"
        f"Email body (truncated):\n{body[:3500]}"
    )
    try:
        data: dict[str, Any] = client.chat_json(EXTRACTION_SYSTEM_PROMPT, user_prompt)
        reg_url = str(data.get("registration_url") or "").strip()
        platform = str(data.get("platform") or "").strip().lower()
        if not platform or platform == "other":
            platform = detect_platform(reg_url)
        return ExtractedHackathon(
            is_hackathon=bool(data.get("is_hackathon", False)) and bool(reg_url),
            title=str(data.get("title") or subject)[:160],
            platform=platform,
            registration_url=reg_url,
            deadline=str(data.get("deadline") or "Unknown")[:80],
            mode=str(data.get("mode") or "unknown")[:30],
            team_rule=str(data.get("team_rule") or "Unknown")[:80],
            summary=str(data.get("summary") or "")[:240],
        )
    except OpenRouterConfigError:
        raise
    except Exception as exc:
        logger.warning("OpenRouter extraction failed (%s); using heuristic fallback.", exc)
        return _heuristic_fallback(subject, body, links)
