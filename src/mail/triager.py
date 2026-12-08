"""Pre-filtering and mail handling rules before calling OpenRouter."""

from __future__ import annotations

from typing import Any

from src.mail.client import EmailItem


def matches_keywords(text: str, keywords: list[str]) -> bool:
    lowered = text.lower()
    return any(kw.lower() in lowered for kw in keywords)


def classify_mail_locally(item: EmailItem, rules: dict[str, Any]) -> str:
    """Cheap keyword pre-filter: returns 'hackathon_candidate', 'newsletter', or 'other'."""
    mail_rules = rules.get("mail_handling", {})
    hack_keywords = mail_rules.get("hackathon_keywords", [])
    news_keywords = mail_rules.get("newsletter_keywords", [])

    haystack = f"{item.subject}\n{item.sender}\n{item.body_text[:2000]}\n" + " ".join(item.links[:10])
    if matches_keywords(haystack, hack_keywords):
        return "hackathon_candidate"
    if matches_keywords(haystack, news_keywords):
        return "newsletter"
    return "other"
