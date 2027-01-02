"""Dispatcher running Playwright registration adapters in a headless browser."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from playwright.async_api import async_playwright

from src.registrar.adapters.devfolio import register_devfolio
from src.registrar.adapters.devpost import register_devpost
from src.registrar.adapters.generic_form import register_generic_form
from src.registrar.adapters.luma_eventbrite import register_luma_or_eventbrite
from src.registrar.adapters.unstop import register_unstop
from src.registrar.base import RegistrationResult

logger = logging.getLogger(__name__)


def load_storage_state(db_value: str | None = None) -> dict[str, Any] | None:
    """Optional saved Unstop session (Playwright storageState). Contents are never logged.

    UNSTOP_STORAGE_STATE_JSON wins over the settings_kv value; malformed values are ignored.
    """
    sources = (
        ("UNSTOP_STORAGE_STATE_JSON", os.getenv("UNSTOP_STORAGE_STATE_JSON", "")),
        ("settings_kv unstop_storage_state", db_value or ""),
    )
    for name, raw in sources:
        if not raw.strip():
            continue
        try:
            state = json.loads(raw)
            cookies = state.get("cookies", [])
            origins = state.get("origins", [])
            valid = (
                isinstance(cookies, list)
                and isinstance(origins, list)
                and bool(cookies or origins)
                and all(isinstance(item, dict) for item in cookies + origins)
            )
        except (ValueError, AttributeError, TypeError, RecursionError):
            valid = False
        if valid:
            return {"cookies": cookies, "origins": origins}
        logger.warning("Ignoring malformed %s (not a Playwright storageState object).", name)
    return None


async def run_registration(
    platform: str,
    url: str,
    profile: dict[str, Any],
    all_creds: dict[str, dict[str, str]],
    storage_state_json: str | None = None,
) -> RegistrationResult:
    if not url:
        return RegistrationResult("failed", "Missing registration URL.")

    creds = all_creds.get(platform, {})
    storage_state = load_storage_state(storage_state_json) if platform == "unstop" else None
    has_login = bool(creds.get("email") and creds.get("password"))
    if platform in ("devpost", "unstop", "devfolio") and not (has_login or storage_state):
        return RegistrationResult(
            "needs_manual",
            f"No saved {platform} login found (send /checkcreds to see what is saved). Open: {url}",
        )
    adapter_map = {
        "devpost": register_devpost,
        "unstop": register_unstop,
        "devfolio": register_devfolio,
        "luma": register_luma_or_eventbrite,
        "eventbrite": register_luma_or_eventbrite,
        "google_form": register_generic_form,
        "other": register_generic_form,
    }
    adapter = adapter_map.get(platform, register_generic_form)

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                viewport = {"width": 1280, "height": 800}
                context = None
                if storage_state:
                    try:
                        context = await browser.new_context(viewport=viewport, storage_state=storage_state)
                    except Exception as exc:
                        # Type only: Playwright error text could echo cookie values.
                        logger.warning("Saved Unstop session rejected by the browser (%s).", type(exc).__name__)
                        storage_state = None
                if context is None:
                    if platform == "unstop" and not has_login:
                        return RegistrationResult(
                            "needs_manual", f"Saved Unstop session could not be loaded (session_expired). Open: {url}"
                        )
                    context = await browser.new_context(viewport=viewport)
                page = await context.new_page()
                if storage_state:
                    return await adapter(page, url, profile, creds, has_session=True)
                return await adapter(page, url, profile, creds)
            finally:
                await browser.close()
    except Exception as exc:
        logger.exception("Registration failed for %s (%s)", platform, url)
        return RegistrationResult("needs_manual", f"Automation error: {exc}. Please finish at: {url}")
