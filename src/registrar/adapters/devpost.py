"""Devpost registration adapter."""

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


async def register_devpost(
    page: Page,
    url: str,
    profile: dict[str, Any],
    creds: dict[str, str],
) -> RegistrationResult:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {url}")

    # Sign in if prompted and credentials are saved
    if creds.get("email") and creds.get("password"):
        await click_first_visible(page, ["a:has-text('Log in')", "a:has-text('Sign in')"])
        await page.wait_for_timeout(1200)
        if gate := await page_has_manual_gate(page):
            return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

        if await fill_first_visible(page, ["input#user_email", "input[type='email']"], creds["email"]):
            await fill_first_visible(page, ["input#user_password", "input[type='password']"], creds["password"])
            await click_first_visible(page, ["button[type='submit']", "input[type='submit']"])
            await page.wait_for_timeout(2000)
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    joined = await click_first_visible(
        page,
        [
            "a:has-text('Join hackathon')",
            "button:has-text('Join hackathon')",
            "a:has-text('Register')",
            "button:has-text('Register')",
        ],
    )
    if not joined:
        return RegistrationResult("needs_manual", f"Could not locate Devpost join button automatically. Please finish at: {url}")

    await page.wait_for_timeout(1800)
    await fill_common_profile_fields(page, profile)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    submitted = await click_first_visible(
        page,
        [
            "button:has-text('Register')",
            "input[type='submit'][value*='Register' i]",
            "button[type='submit']",
        ],
    )
    if submitted:
        await page.wait_for_timeout(2000)
        body = (await page.inner_text("body")).lower()
        if "registered" in body or "my project" in body or "submit project" in body:
            return RegistrationResult("applied", "Registered on Devpost.", confirmation_ref=page.url)

    return RegistrationResult("needs_manual", f"Devpost requires final confirmation or custom fields. Open: {page.url}")
