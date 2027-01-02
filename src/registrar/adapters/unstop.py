"""Unstop registration adapter."""

from __future__ import annotations

import asyncio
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
)

logger = logging.getLogger(__name__)

ELEMENT_TIMEOUT_MS = 15000
LOGIN_URL_TIMEOUT_MS = 20000
LOGIN_POLL_SECONDS = 0.5
REGISTER_WAIT_SECONDS = 15
SESSION_CHECK_SECONDS = 8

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
    "bot_check": "a CAPTCHA / bot check paused the login",
    "invalid_credentials": "Unstop rejected the email or password",
    "otp_required": "Unstop asked for an OTP",
}

CAPTCHA_SELECTORS = (
    "iframe[src*='recaptcha'][src*='bframe']",
    # The invisible reCAPTCHA badge is not a challenge.
    "iframe[src*='recaptcha'][src*='anchor']:not([src*='size=invisible'])",
    "iframe[src*='hcaptcha']",
    "iframe[src*='challenges.cloudflare.com']",
)
OTP_SELECTOR = (
    "input[autocomplete='one-time-code'], input[name*='otp' i], "
    "input[formcontrolname*='otp' i], input[placeholder*='otp' i]"
)
AUTH_PATH_RE = re.compile(r"auth|login|oauth", re.I)
CAPTCHA_TEXT_RE = re.compile(r"captcha|not a robot|verify you are human", re.I)
OTP_TEXT_RE = re.compile(r"\botp\b|one.time.password|verification code", re.I)
BAD_LOGIN_RE = re.compile(
    r"(invalid|incorrect|wrong)\b.{0,40}(password|credential|email)|"
    r"(password|credential)s?\b.{0,40}(invalid|incorrect|wrong|do(es)? not match)",
    re.I,
)
REGISTER_RE = re.compile(r"^\s*Register(\s+Now)?\s*$", re.I)
REGISTERED_BUTTON_RE = re.compile(r"^\s*(Already\s+)?Registered\s*$", re.I)
REGISTERED_TEXT_RE = re.compile(
    r"^\s*Already Registered\s*!?\s*$|successfully registered|registration successful", re.I
)
# Ads and popups that carry their own "Register Now" buttons.
EXCLUDED_CONTAINERS = (
    ".trending, .trending_card, app-featured-opportunity, [class*='advert'], "
    "[role='dialog'], mat-dialog-container, .modal"
)


LAST_LOGIN_MESSAGE: dict[str, str] = {}


def _sanitize(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Short, single-line message with typed values, emails and token-like strings removed."""
    text = re.sub(r"\s+", " ", text).strip()
    for secret in secrets:
        if secret:
            text = re.sub(re.escape(secret), "[redacted]", text, flags=re.I)
    text = re.sub(r"[^\s@]+@[^\s@]+", "[email]", text)
    text = re.sub(r"[A-Za-z0-9_\-.=+/]{24,}|\d{4,}", "[redacted]", text)
    return text[:120]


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


async def _any_visible(page: Page, selector: str) -> bool:
    try:
        elements = await page.query_selector_all(selector)
    except Exception:
        return False
    for element in elements[:5]:
        try:
            if not await element.is_visible():
                continue
            box = await element.bounding_box()
            # reCAPTCHA parks its idle challenge frame far off-screen.
            if box is None or (box["y"] + box["height"] > 0 and box["x"] + box["width"] > 0):
                return True
        except Exception:
            continue
    return False


async def _challenge(page: Page) -> str | None:
    """'bot_check' / 'otp_required' when a challenge is actually visible. Never interacts with it."""
    for selector in CAPTCHA_SELECTORS:
        if await _any_visible(page, selector):
            return "bot_check"
    if await _any_visible(page, OTP_SELECTOR):
        return "otp_required"
    return None


def _classify(status: int, message: str) -> str | None:
    if CAPTCHA_TEXT_RE.search(message):
        return "bot_check"
    if OTP_TEXT_RE.search(message):
        return "otp_required"
    if status in (401, 422) or BAD_LOGIN_RE.search(message):
        return "invalid_credentials"
    if status == 403:
        return "bot_check"
    return None


async def _wait_for_login(page: Page, api: dict[str, Any], secrets: tuple[str, ...]) -> str | None:
    """Poll while leaving /auth/login so fading toasts and challenges are not missed."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LOGIN_URL_TIMEOUT_MS / 1000
    toast = ""
    while True:
        if "/auth/login" not in page.url:
            return None
        if seen := _sanitize(await _visible_messages(page), secrets):
            toast = seen
        reason = await _challenge(page)
        if reason is None:
            reason = _classify(api.get("status", 0), f"{api.get('message', '')} {toast}")
        if reason or loop.time() >= deadline:
            break
        await asyncio.sleep(LOGIN_POLL_SECONDS)

    details = [toast or api.get("message", "")]
    if api.get("status", 0) >= 400:
        details.append(f"HTTP {api['status']}")
    LAST_LOGIN_MESSAGE["text"] = ", ".join(d for d in details if d)
    return reason or "still_on_login_page"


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
    api: dict[str, Any] = {}
    secrets = (creds["email"], creds["password"])

    async def on_response(response: Any) -> None:
        # Only status and a sanitized message/error string; never request data or headers.
        try:
            parsed = urlparse(response.url)
            host = parsed.hostname or ""
            if not (host == "unstop.com" or host.endswith(".unstop.com")):
                return
            if response.request.method != "POST" or not AUTH_PATH_RE.search(parsed.path):
                return
            status = response.status
            if api.get("status", 0) >= 400 and status < 400:
                return
            api["status"] = status
            body = await response.json()
            message = body.get("message") or body.get("error")
            if isinstance(message, str):
                api["message"] = _sanitize(message, secrets)
        except Exception:
            return

    page.on("response", on_response)
    try:
        try:
            await submit.click()
        except Exception as exc:
            logger.warning("Unstop login click failed selector=%s err=%s", submit_sel, type(exc).__name__)
            return await _fail(page, "submit_missing", submit_sel)
        reason = await _wait_for_login(page, api, secrets)
    finally:
        page.remove_listener("response", on_response)

    if reason is not None:
        logger.warning(
            "Unstop login response status=%s message=%s",
            api.get("status", "-"),
            LAST_LOGIN_MESSAGE.get("text") or "-",
        )
        return await _fail(page, reason)
    return None


async def _in_excluded(element: Locator) -> bool:
    return bool(await element.evaluate("(el, sel) => !!el.closest(sel)", EXCLUDED_CONTAINERS))


async def _first_usable(candidates: Locator) -> Locator | None:
    """First visible match that is not inside an ad or popup."""
    try:
        for i in range(await candidates.count()):
            element = candidates.nth(i)
            if await element.is_visible() and not await _in_excluded(element):
                return element
    except Exception:
        return None
    return None


async def _register_button(page: Page) -> Locator | None:
    main = page.locator("#app-main-container, main").first
    for candidates in (
        # Unstop's own action button is a div, not a <button>.
        page.locator("#un-register-btn, .register_btn").filter(has_text=REGISTER_RE),
        main.get_by_role("button", name=REGISTER_RE),
        main.get_by_role("link", name=REGISTER_RE),
        main.get_by_text(REGISTER_RE),
    ):
        if element := await _first_usable(candidates):
            return element
    return None


async def _already_registered(page: Page) -> bool:
    # A bare "Registered" label is also the public sign-up counter, so it only counts on a button.
    for candidates in (
        page.get_by_text(REGISTERED_TEXT_RE),
        page.get_by_role("button", name=REGISTERED_BUTTON_RE),
        page.locator("#un-register-btn, .register_btn").filter(has_text=re.compile(r"\bregistered\b", re.I)),
    ):
        if await _first_usable(candidates):
            return True
    return False


async def _wait_for_action(page: Page) -> None:
    """Wait until the competition page shows Register or an already-registered state."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + REGISTER_WAIT_SECONDS
    while "/auth/login" not in page.url:
        if await _already_registered(page) or await _register_button(page):
            return
        if loop.time() >= deadline:
            return
        await asyncio.sleep(LOGIN_POLL_SECONDS)


async def _logged_out(page: Page) -> bool:
    """True if logged-out markers persist (the server-rendered page can show them briefly)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SESSION_CHECK_SECONDS
    while True:
        if "/auth/login" in page.url:
            return True
        if not await _any_visible(page, ".not_logedIn, app-comp-main-menubar .login_btn"):
            return False
        if loop.time() >= deadline:
            return True
        await asyncio.sleep(LOGIN_POLL_SECONDS)


async def _click_register(page: Page) -> bool:
    """Click the competition's own Register button, ignoring banner ads and modals."""
    element = await _register_button(page)
    if element is None:
        return False
    try:
        await element.scroll_into_view_if_needed()
        await element.click()
        return True
    except Exception as exc:
        logger.warning("Unstop Register click failed err=%s", type(exc).__name__)
        return False


def _session_expired(url: str) -> RegistrationResult:
    return RegistrationResult(
        "needs_manual",
        "Saved Unstop session is no longer signed in (session_expired). "
        f"Run scripts/save_unstop_session.py again and update UNSTOP_STORAGE_STATE_JSON. Open: {url}",
    )


def _paused(reason: str, url: str) -> RegistrationResult:
    return RegistrationResult(
        "needs_manual", f"Unstop registration paused ({reason}): {LOGIN_FAILURE_TEXT[reason]}. Open: {url}"
    )


async def register_unstop(
    page: Page,
    url: str,
    profile: dict[str, Any],
    creds: dict[str, str],
    has_session: bool = False,
) -> RegistrationResult:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)
    await page.wait_for_timeout(3000)
    await _wait_for_action(page)

    if has_session:
        # Signed in from saved storageState: never visit /auth/login.
        if await _logged_out(page):
            return _session_expired(url)
    else:
        if reason := await _challenge(page):
            return _paused(reason, url)
        if creds.get("email") and creds.get("password"):
            reason = await _login(page, url, creds)
            if reason is not None:
                detail = LOGIN_FAILURE_TEXT.get(reason, reason)
                if LAST_LOGIN_MESSAGE.get("text"):
                    detail += f" - Unstop said: {LAST_LOGIN_MESSAGE['text']}"
                return RegistrationResult(
                    "needs_manual", f"Unstop login did not complete ({reason}): {detail}. Open: {url}"
                )
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(4000)
            await _wait_for_action(page)

    if await _already_registered(page):
        return RegistrationResult("applied", "Already registered on Unstop.", confirmation_ref=page.url)

    if reason := await _challenge(page):
        return _paused(reason, page.url)

    if not await _click_register(page):
        return RegistrationResult("needs_manual", f"Unstop Register button not found. Open: {url}")

    await page.wait_for_timeout(3000)
    if "/auth/login" in page.url:
        if has_session:
            return _session_expired(url)
        return RegistrationResult("needs_manual", f"Unstop asked to log in again. Open: {url}")
    if await _already_registered(page):
        return RegistrationResult("applied", "Registered on Unstop.", confirmation_ref=page.url)

    await fill_common_profile_fields(page, profile)

    if reason := await _challenge(page):
        return _paused(reason, page.url)

    if await click_first_visible(page, ["button:has-text('Submit')", "button:has-text('Complete Registration')"]):
        await page.wait_for_timeout(2500)
        if await _already_registered(page):
            return RegistrationResult("applied", "Registered on Unstop.", confirmation_ref=page.url)
        if reason := await _challenge(page):
            return _paused(reason, page.url)

    return RegistrationResult("needs_manual", f"Unstop form needs OTP or extra fields. Open: {page.url}")
