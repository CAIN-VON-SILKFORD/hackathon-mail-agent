"""Generic & Google Forms registration adapter."""

from __future__ import annotations

from typing import Any

from playwright.async_api import Page

from src.registrar.base import (
    RegistrationResult,
    click_first_visible,
    fill_common_profile_fields,
    page_has_manual_gate,
)


async def _fill_google_form_fields(page: Page, profile: dict[str, Any]) -> int:
    """Best-effort fill for Google Forms text inputs keyed by nearby question label."""
    label_map = {
        "email": str(profile.get("email", "")),
        "name": str(profile.get("full_name", "")),
        "phone": str(profile.get("phone", "")),
        "mobile": str(profile.get("phone", "")),
        "college": str(profile.get("organization", "")),
        "university": str(profile.get("organization", "")),
        "organization": str(profile.get("organization", "")),
        "github": str(profile.get("github_url", "")),
        "linkedin": str(profile.get("linkedin_url", "")),
        "portfolio": str(profile.get("portfolio_url", "")),
    }
    filled = 0
    blocks = page.locator("div[role='listitem']")
    count = await blocks.count()
    for i in range(count):
        block = blocks.nth(i)
        text = (await block.inner_text()).lower()
        input_loc = block.locator("input[type='text'], input[type='email'], textarea").first
        if await input_loc.count() == 0:
            continue
        for key, value in label_map.items():
            if value and key in text:
                await input_loc.fill(value)
                filled += 1
                break
    return filled


async def register_generic_form(
    page: Page,
    url: str,
    profile: dict[str, Any],
    creds: dict[str, str],
) -> RegistrationResult:
    await page.goto(url, wait_until="domcontentloaded", timeout=45000)

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {url}")

    is_google_form = "docs.google.com/forms" in page.url or "forms.gle" in url
    filled = (
        await _fill_google_form_fields(page, profile)
        if is_google_form
        else await fill_common_profile_fields(page, profile)
    )

    if filled == 0:
        return RegistrationResult("needs_manual", f"No matching fields found automatically. Open: {page.url}")

    if gate := await page_has_manual_gate(page):
        return RegistrationResult("needs_manual", f"{gate} Open: {page.url}")

    submitted = await click_first_visible(
        page,
        [
            "div[role='button']:has-text('Submit')",
            "button:has-text('Submit')",
            "button:has-text('Register')",
            "button[type='submit']",
        ],
    )
    if submitted:
        await page.wait_for_timeout(2000)
        body = (await page.inner_text("body")).lower()
        if "your response has been recorded" in body or "thank you" in body or "registered" in body:
            return RegistrationResult("applied", f"Submitted form ({filled} fields filled).", confirmation_ref=page.url)

    return RegistrationResult(
        "needs_manual",
        f"Filled {filled} profile fields, but remaining required fields need review. Open: {page.url}",
    )
