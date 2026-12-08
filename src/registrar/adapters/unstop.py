"""Unstop registration adapter."""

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


async def register_unstop(
    page: Page,
    url: str,
    profile: dict[str, Any],
    creds: dict[str, str],
) -> RegistrationResult:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {url}")

    if creds.get("email") and creds.get("password"):
        if await click_first_visible(page, ["button:has-text('Login')", "a:has-text('Login')"]):
            await page.wait_for_timeout(1200)
            await fill_first_visible(page, ["input[type='email']", "input[name*='email' i]"], creds["email"])
            await fill_first_visible(page, ["input[type='password']"], creds["password"])
            await click_first_visible(page, ["button[type='submit']", "button:has-text('Login')"])
            await page.wait_for_timeout(2000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    clicked = await click_first_visible(
        page,
        ["button:has-text('Register')", "a:has-text('Register')"],
    )
    if not clicked:
        return RegistrationResult("needs_manual", f"Unstop Register button not found or login required. Open: {url}")

    await page.wait_for_timeout(2000)
    await fill_common_profile_fields(page, profile)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    if await click_first_visible(page, ["button:has-text('Submit')", "button:has-text('Complete Registration')"]):
        await page.wait_for_timeout(2000)
        body = (await page.inner_text("body")).lower()
        if "registered" in body or "successfully" in body:
            return RegistrationResult("applied", "Registered on Unstop.", confirmation_ref=page.url)

    return RegistrationResult("needs_manual", f"Unstop form needs OTP or extra fields. Open: {page.url}")
