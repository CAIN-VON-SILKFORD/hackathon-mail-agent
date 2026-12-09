"""Search hackathon platforms (Devpost, Unstop, Devfolio, Luma) by name."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import quote_plus

from playwright.async_api import async_playwright

logger = logging.getLogger(__name__)


@dataclass
class SearchCandidate:
    title: str
    platform: str
    url: str


async def search_hackathons_by_name(query: str) -> list[SearchCandidate]:
    """Search Devpost, Unstop, Devfolio, and Luma for a hackathon name using Playwright."""
    q = query.strip()
    if not q:
        return []

    encoded = quote_plus(q)
    targets: list[tuple[str, str, list[str]]] = [
        (
            "devpost",
            f"https://devpost.com/hackathons?search={encoded}",
            ["a.link-to-hackathon", "a[href*='.devpost.com']"],
        ),
        (
            "unstop",
            f"https://unstop.com/hackathons?searchTerm={encoded}",
            ["a[href*='/hackathons/']", "a.single_profile"],
        ),
        (
            "devfolio",
            f"https://devfolio.co/hackathons?search={encoded}",
            ["a[href*='.devfolio.co']"],
        ),
        (
            "luma",
            f"https://lu.ma/discover?q={encoded}",
            ["a[href^='https://lu.ma/']", "a[href^='/']"],
        ),
    ]

    results: list[SearchCandidate] = []
    seen_urls: set[str] = set()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1280, "height": 800})
        page = await context.new_page()
        try:
            for platform, search_url, selectors in targets:
                try:
                    await page.goto(search_url, wait_until="domcontentloaded", timeout=20000)
                    await page.wait_for_timeout(1500)
                    for sel in selectors:
                        locs = page.locator(sel)
                        count = min(await locs.count(), 5)
                        for idx in range(count):
                            el = locs.nth(idx)
                            href = await el.get_attribute("href")
                            if not href:
                                continue
                            if href.startswith("/"):
                                base = "https://lu.ma" if platform == "luma" else f"https://{platform}.com"
                                href = base + href
                            if not href.startswith("http") or href in seen_urls:
                                continue
                            if platform == "luma" and any(x in href for x in ("/discover", "/pricing", "/signin")):
                                continue
                            text = (await el.inner_text()).strip().splitlines()[0] if (await el.inner_text()).strip() else q
                            seen_urls.add(href)
                            results.append(SearchCandidate(title=text[:120], platform=platform, url=href))
                            break
                        if any(r.platform == platform for r in results):
                            break
                except Exception as exc:
                    logger.warning("Search failed on %s for '%s': %s", platform, q, exc)
        finally:
            await browser.close()

    return results
