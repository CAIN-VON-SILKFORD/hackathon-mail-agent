"""Devfolio registration adapter."""

from __future__ import annotations

from typing import Any

from playwright.async_api import Page

from src.registrar.base import (
    RegistrationResult,
    click_first_visible,
    fill_common_profile_fields,
    fill_first_visible,
    page_has_manual_gate,
)


async def register_devfolio(
    page: Page,
    url: str,
    profile: dict[str, Any],
    creds: dict[str, str],
) -> RegistrationResult:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {url}")

    applied = await click_first_visible(
        page,
        ["button:has-text('Apply now')", "a:has-text('Apply now')", "button:has-text('Apply with Devfolio')"],
    )
    if not applied:
        return RegistrationResult("needs_manual", f"Could not find Devfolio Apply button. Open: {url}")

    await page.wait_for_timeout(2000)
    if creds.get("email") and creds.get("password"):
        await fill_first_visible(page, ["input[type='email']"], creds["email"])
        await fill_first_visible(page, ["input[type='password']"], creds["password"])
        await click_first_visible(page, ["button[type='submit']", "button:has-text('Sign in')"])
        await page.wait_for_timeout(2000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    await fill_common_profile_fields(page, profile)
    if await click_first_visible(page, ["button:has-text('Submit application')", "button:has-text('Submit')"]):
        await page.wait_for_timeout(2000)
        body = (await page.inner_text("body")).lower()
        if "submitted" in body or "in review" in body or "accepted" in body:
            return RegistrationResult("applied", "Application submitted on Devfolio.", confirmation_ref=page.url)

    return RegistrationResult("needs_manual", f"Devfolio requires OTP/OAuth or custom essay fields. Open: {page.url}")
