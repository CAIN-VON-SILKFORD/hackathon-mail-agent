"""Dispatcher running Playwright registration adapters in a headless browser."""

from __future__ import annotations

import logging
from typing import Any

from playwright.async_api import async_playwright

from src.registrar.adapters.devfolio import register_devfolio
from src.registrar.adapters.devpost import register_devpost
from src.registrar.adapters.generic_form import register_generic_form
from src.registrar.adapters.luma_eventbrite import register_luma_or_eventbrite
from src.registrar.adapters.unstop import register_unstop
from src.registrar.base import RegistrationResult

logger = logging.getLogger(__name__)


async def run_registration(
    platform: str,
    url: str,
    profile: dict[str, Any],
    all_creds: dict[str, dict[str, str]],
) -> RegistrationResult:
    if not url:
        return RegistrationResult("failed", "Missing registration URL.")

    creds = all_creds.get(platform, {})
    if platform in ("devpost", "unstop", "devfolio") and not (creds.get("email") and creds.get("password")):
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
            context = await browser.new_context(viewport={"width": 1280, "height": 800})
            page = await context.new_page()
            try:
                return await adapter(page, url, profile, creds)
            finally:
                await browser.close()
    except Exception as exc:
        logger.exception("Registration failed for %s (%s)", platform, url)
        return RegistrationResult("needs_manual", f"Automation error: {exc}. Please finish at: {url}")
