"""Unstop registration adapter."""

from __future__ import annotations

import logging
import re
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from playwright.async_api import Locator, Page

from src.registrar.base import (
    RegistrationResult,
    click_first_visible,
    fill_common_profile_fields,
    page_has_manual_gate,
)

logger = logging.getLogger(__name__)

ELEMENT_TIMEOUT_MS = 15000
LOGIN_URL_TIMEOUT_MS = 20000

LOGIN_FAILURE_TEXT = {
    "login_page_failed": "the login page did not load",
    "email_field_missing": "email field not found",
    "email_fill_failed": "could not enter the email",
    "password_option_missing": "'Login with Password' button not found",
    "password_field_missing": "password field not found",
    "password_fill_failed": "could not enter the password",
    "submit_missing": "login submit button not found",
    "still_on_login_page": (
        "still on the login page after submit (wrong password, a bot check, or a Google/OTP-only account)"
    ),
}


LAST_LOGIN_MESSAGE: dict[str, str] = {}


async def _visible_messages(page: Page) -> str:
    """Visible error/toast text on the page (never includes typed values)."""
    found: list[str] = []
    for selector in ("mat-error", "[role='alert']", "[class*='toast']", "[class*='snack']", "[class*='error-msg']", "[class*='err-msg']"):
        try:
            elements = await page.query_selector_all(selector)
        except Exception:
            continue
        for element in elements[:3]:
            try:
                if await element.is_visible():
                    text = re.sub(r"\s+", " ", (await element.inner_text()).strip())
                    if text and text not in found:
                        found.append(text[:120])
            except Exception:
                continue
    return " / ".join(found[:2])


def _path(page: Page) -> str:
    return urlparse(page.url).path or "/"


async def _failure_screenshot(page: Page, reason: str) -> None:
    """Save a debug screenshot to the OS temp dir. Never inside the repo, never committed."""
    try:
        target = Path(tempfile.gettempdir()) / f"unstop_login_{reason}_{int(time.time())}.png"
        await page.screenshot(path=str(target), full_page=True)
        logger.warning("Unstop login screenshot saved to %s (temp, not committed)", target)
    except Exception as exc:
        logger.warning("Unstop login screenshot failed: %s", type(exc).__name__)


async def _fail(page: Page, reason: str, selector: str = "") -> str:
    logger.warning(
        "Unstop login failed step=%s selector=%s path=%s",
        reason,
        selector or "-",
        _path(page),
    )
    await _failure_screenshot(page, reason)
    return reason


async def _visible(page: Page, selector: str) -> Locator | None:
    """Wait for a visible element instead of sleeping. Returns None on timeout."""
    loc = page.locator(selector).first
    try:
        await loc.wait_for(state="visible", timeout=ELEMENT_TIMEOUT_MS)
        return loc
    except Exception:
        return None


async def _login(page: Page, url: str, creds: dict[str, str]) -> str | None:
    """Unstop login: email -> 'Login with Password' -> password -> submit.

    Returns None on success, otherwise a short failure reason key (see LOGIN_FAILURE_TEXT).
    Credential values are never logged. Playwright exception text is not logged because
    fill errors can echo the typed value; only the exception type is logged.
    """
    LAST_LOGIN_MESSAGE.clear()
    path = urlparse(url).path or "/"
    try:
        await page.goto(
            f"https://unstop.com/auth/login?returnUrl={quote(path, safe='')}",
            wait_until="domcontentloaded",
            timeout=45000,
        )
    except Exception as exc:
        logger.warning("Unstop login goto failed path=%s err=%s", _path(page), type(exc).__name__)
        return await _fail(page, "login_page_failed")

    # Optional cookie banner: wait briefly, ignore if absent.
    try:
        await page.locator("button:has-text('Ok, Continue')").first.click(timeout=3000)
    except Exception:
        pass

    email_loc = await _visible(page, "input[type='email']")
    if email_loc is None:
        return await _fail(page, "email_field_missing", "input[type='email']")
    try:
        await email_loc.fill(creds["email"])
    except Exception as exc:
        logger.warning("Unstop login fill failed selector=input[type='email'] err=%s", type(exc).__name__)
        return await _fail(page, "email_fill_failed", "input[type='email']")

    pw_option_sel = "button:has-text('Login with Password')"
    pw_option = await _visible(page, pw_option_sel)
    if pw_option is None:
        return await _fail(page, "password_option_missing", pw_option_sel)
    try:
        await pw_option.click()
    except Exception as exc:
        logger.warning("Unstop login click failed selector=%s err=%s", pw_option_sel, type(exc).__name__)
        return await _fail(page, "password_option_missing", pw_option_sel)

    pw_sel = "input[type='password']"
    pw_loc = await _visible(page, pw_sel)
    if pw_loc is None:
        return await _fail(page, "password_field_missing", pw_sel)
    try:
        await pw_loc.fill(creds["password"])
    except Exception as exc:
        logger.warning("Unstop login fill failed selector=%s err=%s", pw_sel, type(exc).__name__)
        return await _fail(page, "password_fill_failed", pw_sel)

    # Scope submit to the form that holds the password field, not any submit button on the page.
    submit_sel = "form:has(input[type='password']) button[type='submit']"
    submit = await _visible(page, submit_sel)
    if submit is None:
        return await _fail(page, "submit_missing", submit_sel)
    try:
        await submit.click()
    except Exception as exc:
        logger.warning("Unstop login click failed selector=%s err=%s", submit_sel, type(exc).__name__)
        return await _fail(page, "submit_missing", submit_sel)

    try:
        await page.wait_for_url(lambda u: "/auth/login" not in u, timeout=LOGIN_URL_TIMEOUT_MS)
    except Exception:
        LAST_LOGIN_MESSAGE["text"] = await _visible_messages(page)
        return await _fail(page, "still_on_login_page")
    return None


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
        reason = await _login(page, url, creds)
        if reason is not None:
            detail = LOGIN_FAILURE_TEXT.get(reason, reason)
            if reason == "still_on_login_page" and LAST_LOGIN_MESSAGE.get("text"):
                detail += f" - Unstop said: {LAST_LOGIN_MESSAGE['text']}"
            return RegistrationResult("needs_manual", f"Unstop login did not complete: {detail}. Open: {url}")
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

