"""Shared base classes and helpers for Playwright registration adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from playwright.async_api import Page

ANTI_BOT_MARKERS = (
    "captcha",
    "recaptcha",
    "hcaptcha",
    "turnstile",
    "verify you are human",
    "enter otp",
    "verification code",
    "two-factor",
)


@dataclass
class RegistrationResult:
    status: str  # "applied" | "needs_manual" | "failed"
    message: str
    confirmation_ref: str = ""


async def page_has_manual_gate(page: Page) -> str | None:
    """Detect CAPTCHA, anti-bot gates, or OTP prompts so we pause and ask the user."""
    try:
        body_text = (await page.inner_text("body")).lower()
    except Exception:
        body_text = ""

    for marker in ANTI_BOT_MARKERS:
        if marker in body_text:
            return f"Detected '{marker}' on page — pausing for manual completion."

    captcha_frame = page.locator("iframe[src*='recaptcha'], iframe[src*='hcaptcha'], iframe[src*='turnstile']")
    if await captcha_frame.count() > 0:
        return "Detected CAPTCHA widget — pausing for manual completion."
    return None


async def fill_first_visible(page: Page, selectors: list[str], value: str) -> bool:
    if not value:
        return False
    for selector in selectors:
        loc = page.locator(selector).first
        try:
            if await loc.count() > 0 and await loc.is_visible():
                await loc.fill(value)
                return True
        except Exception:
            continue
    return False


async def click_first_visible(page: Page, selectors: list[str]) -> bool:
    for selector in selectors:
        loc = page.locator(selector).first
        try:
            if await loc.count() > 0 and await loc.is_visible():
                await loc.click()
                return True
        except Exception:
            continue
    return False


async def fill_common_profile_fields(page: Page, profile: dict[str, Any]) -> int:
    """Fill common name/email/phone/org/social inputs when present on a registration form."""
    mappings: list[tuple[list[str], str]] = [
        (["input[type='email']", "input[name*='email' i]", "input[placeholder*='email' i]"], str(profile.get("email", ""))),
        (["input[name*='name' i]", "input[placeholder*='full name' i]", "input[placeholder*='your name' i]"], str(profile.get("full_name", ""))),
        (["input[type='tel']", "input[name*='phone' i]", "input[placeholder*='phone' i]"], str(profile.get("phone", ""))),
        (["input[name*='college' i]", "input[name*='school' i]", "input[name*='organization' i]", "input[name*='company' i]"], str(profile.get("organization", ""))),
        (["input[name*='github' i]", "input[placeholder*='github' i]"], str(profile.get("github_url", ""))),
        (["input[name*='linkedin' i]", "input[placeholder*='linkedin' i]"], str(profile.get("linkedin_url", ""))),
    ]
    filled = 0
    for selectors, value in mappings:
        if await fill_first_visible(page, selectors, value):
            filled += 1
    return filled
