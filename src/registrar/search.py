"""Search hackathon platforms (Devpost, Unstop, Devfolio, Luma) by name."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Awaitable, Callable
from urllib.parse import quote_plus, urlparse

from playwright.async_api import async_playwright

logger = logging.getLogger(__name__)


@dataclass
class SearchCandidate:
    title: str
    platform: str
    url: str


def _is_valid_result_url(platform: str, href: str) -> bool:
    parsed = urlparse(href)
    path = parsed.path.strip("/")
    if not parsed.scheme.startswith("http") or not path:
        return False
    if platform == "luma":
        blocked = {"discover", "pricing", "signin", "signup", "create", "ios", "android", "about", "terms", "privacy"}
        return path.split("/")[0].lower() not in blocked and len(path) >= 3
    if platform == "devpost" and path in {"hackathons", "software", "users"}:
        return False
    if platform == "unstop" and path in {"hackathons", "competitions", "login"}:
        return False
    if platform == "devfolio" and path in {"hackathons", "discover", "signin"}:
        return False
    return True


async def search_hackathons_by_name(
    query: str,
    on_progress: Callable[[str], Awaitable[None]] | None = None,
) -> list[SearchCandidate]:
    """Search Devpost, Unstop, Devfolio, and Luma for a hackathon name using Playwright."""
    q = query.strip()
    if not q:
        return []

    encoded = quote_plus(q)
    targets: list[tuple[str, str, list[str], int]] = [
        ("devpost", f"https://devpost.com/hackathons?search={encoded}", ["a.link-to-hackathon", "a[href*='.devpost.com']"], 18),
        ("unstop", f"https://unstop.com/hackathons?searchTerm={encoded}", ["a[href*='/hackathons/']", "a.single_profile"], 12),
        ("devfolio", f"https://devfolio.co/hackathons?search={encoded}", ["a[href*='.devfolio.co']"], 7),
        ("luma", f"https://lu.ma/discover?q={encoded}", ["a[href^='https://lu.ma/']", "a[href^='/']"], 3),
    ]

    results: list[SearchCandidate] = []
    seen_urls: set[str] = set()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1280, "height": 800})
        page = await context.new_page()
        try:
            total = len(targets)
            for idx_p, (platform, search_url, selectors, eta_sec) in enumerate(targets, start=1):
                if on_progress:
                    try:
                        await on_progress(
                            f"Searching {platform.title()} ({idx_p}/{total}) for *{q}*...\nEstimated time remaining: ~{eta_sec}s"
                        )
                    except Exception:
                        pass
                try:
                    await page.goto(search_url, wait_until="domcontentloaded", timeout=20000)
                    await page.wait_for_timeout(1500)
                    for sel in selectors:
                        locs = page.locator(sel)
                        count = min(await locs.count(), 8)
                        for idx in range(count):
                            el = locs.nth(idx)
                            href = await el.get_attribute("href")
                            if not href:
                                continue
                            if href.startswith("/"):
                                base = "https://lu.ma" if platform == "luma" else f"https://{platform}.com"
                                href = base + href
                            if href in seen_urls or not _is_valid_result_url(platform, href):
                                continue
                            raw_text = (await el.inner_text()).strip()
                            title = raw_text.splitlines()[0].strip() if raw_text else q
                            if not title:
                                title = q
                            seen_urls.add(href)
                            results.append(SearchCandidate(title=title[:120], platform=platform, url=href))
                            break
                        if any(r.platform == platform for r in results):
                            break
                except Exception as exc:
                    logger.warning("Search failed on %s for '%s': %s", platform, q, exc)
        finally:
            await browser.close()

    return results
