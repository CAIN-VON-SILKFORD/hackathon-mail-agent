"""Unstop registration adapter."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urlparse

from playwright.async_api import Page

from src.registrar.base import (
    RegistrationResult,
    click_first_visible,
    fill_common_profile_fields,
    fill_first_visible,
    page_has_manual_gate,
)


async def _login(page: Page, url: str, creds: dict[str, str]) -> bool:
    """Unstop login: email -> 'Login with Password' -> password -> Continue."""
    path = urlparse(url).path or "/"
    await page.goto(
        f"https://unstop.com/auth/login?returnUrl={quote(path, safe='')}",
        wait_until="domcontentloaded",
        timeout=45000,
    )
    await page.wait_for_timeout(4000)
    await click_first_visible(page, ["button:has-text('Ok, Continue')"])  # cookie banner
    if not await fill_first_visible(page, ["input[type='email']"], creds["email"]):
        return False
    if not await click_first_visible(page, ["button:has-text('Login with Password')"]):
        return False
    await page.wait_for_timeout(1500)
    if not await fill_first_visible(page, ["input[type='password']"], creds["password"]):
        return False
    await click_first_visible(page, ["button[type='submit']"])
    await page.wait_for_timeout(6000)
    return "/auth/login" not in page.url


async def _click_register(page: Page) -> bool:
    """Click the page's own 'Register' control (exact text, so banner ads like 'Register Now!' are ignored)."""
    candidates = page.get_by_text(re.compile(r"^\s*Register\s*$"))
    for i in range(await candidates.count()):
        element = candidates.nth(i)
        try:
            if await element.is_visible():
                await element.click()
                return True
        except Exception:
            continue
    return False


async def register_unstop(
    page: Page,
    url: str,
    profile: dict[str, Any],
    creds: dict[str, str],
) -> RegistrationResult:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(3000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {url}")

    if creds.get("email") and creds.get("password"):
        if not await _login(page, url, creds):
            return RegistrationResult(
                "needs_manual",
                "Unstop login did not complete (wrong password, a bot check, or this account only uses Google/OTP "
                f"sign-in). Open: {url}",
            )
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await page.wait_for_timeout(4000)

    for pattern in (r"^\s*Already Registered\s*$", r"successfully registered"):
        if await page.get_by_text(re.compile(pattern, re.I)).count() > 0:
            return RegistrationResult("applied", "Already registered on Unstop.", confirmation_ref=page.url)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    if not await _click_register(page):
        return RegistrationResult("needs_manual", f"Unstop Register button not found. Open: {url}")

    await page.wait_for_timeout(3000)
    await fill_common_profile_fields(page, profile)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    if await click_first_visible(page, ["button:has-text('Submit')", "button:has-text('Complete Registration')"]):
        await page.wait_for_timeout(2500)
        body = (await page.inner_text("body")).lower()
        if "registered" in body or "successfully" in body:
            return RegistrationResult("applied", "Registered on Unstop.", confirmation_ref=page.url)

    return RegistrationResult("needs_manual", f"Unstop form needs OTP or extra fields. Open: {page.url}")
