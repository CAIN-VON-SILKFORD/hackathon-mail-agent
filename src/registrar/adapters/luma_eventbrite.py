"""Luma and Eventbrite registration adapter."""

from __future__ import annotations

from typing import Any

from playwright.async_api import Page

from src.registrar.base import (
    RegistrationResult,
    click_first_visible,
    fill_common_profile_fields,
    page_has_manual_gate,
)


async def register_luma_or_eventbrite(
    page: Page,
    url: str,
    profile: dict[str, Any],
    creds: dict[str, str],
) -> RegistrationResult:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {url}")

    clicked = await click_first_visible(
        page,
        [
            "button:has-text('One-Click Register')",
            "button:has-text('Register')",
            "a:has-text('Register')",
            "button:has-text('Get tickets')",
        ],
    )
    if not clicked:
        return RegistrationResult("needs_manual", f"Could not find Register button. Open: {url}")

    await page.wait_for_timeout(1500)
    await fill_common_profile_fields(page, profile)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    if await click_first_visible(page, ["button:has-text('Register')", "button:has-text('Complete registration')", "button[type='submit']"]):
        await page.wait_for_timeout(2000)
        body = (await page.inner_text("body")).lower()
        if "you're in" in body or "going" in body or "registered" in body or "order confirmed" in body:
            return RegistrationResult("applied", "Registered on event page.", confirmation_ref=page.url)

    return RegistrationResult("needs_manual", f"Event page requires extra confirmation or ticket step. Open: {page.url}")
