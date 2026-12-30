"""Deduplicated AI release discovery and Telegram notifications."""
from __future__ import annotations
import asyncio
import json
import logging
import re
from typing import Awaitable, Callable
from src.ai_news.sources import fetch_latest

logger = logging.getLogger(__name__)
KEY = "ai_news_seen_urls_v1"
TERMS = re.compile(r"\b(ai|artificial intelligence|llm|model|agent|mcp|inference|embedding|multimodal|reasoning|image generation|video generation|speech|voice|coding assistant|copilot|transformer|diffusion|gpu|vector database|open.?source)\b", re.I)

def classify(title: str, summary: str = "") -> str:
    text = f"{title} {summary}".lower()
    if any(x in text for x in ("mcp", "model context protocol")):
        return "MCP / Integrations"
    if any(x in text for x in ("agent", "agentic")):
        return "AI Agents"
    if any(x in text for x in ("image", "video", "audio", "speech", "voice", "diffusion")):
        return "Generative Media"
    if any(x in text for x in ("inference", "gpu", "vector", "embedding", "framework", "sdk", "api")):
        return "Developer Tools / Infrastructure"
    if any(x in text for x in ("model", "llm", "reasoning", "multimodal")):
        return "AI Models"
    return "AI Product / Update"

def is_relevant(item: dict) -> bool:
    title = str(item.get("title", ""))
    summary = str(item.get("summary", ""))
    return bool(title and item.get("url", "").startswith("http") and TERMS.search(title + " " + summary))

def format_alert(item: dict) -> str:
    title = str(item.get("title", "AI release"))[:180]
    summary = re.sub(r"\s+", " ", str(item.get("summary", ""))).strip()[:360]
    lines = ["🚀 AI RELEASE FOUND", "", title, f"Category: {classify(title, summary)}", f"Developer/source: {item.get('publisher', 'Unknown')}"]
    if item.get("date"):
        lines.append(f"Announcement date: {item['date']}")
    if summary:
        lines += ["", summary]
    lines += ["", str(item.get("url", ""))]
    return "\n".join(lines)[:3900]

class AIReleaseMonitor:
    def __init__(self, db, send_text: Callable[[str], Awaitable[None]]):
        self.db = db
        self.send_text = send_text

    async def poll(self) -> str:
        items = await asyncio.to_thread(fetch_latest)
        candidates = [item for item in items if is_relevant(item)]
        raw = self.db.get_kv(KEY)
        try:
            seen = set(json.loads(raw)) if raw else set()
        except (TypeError, ValueError):
            seen = set()
        if not raw:
            # First run establishes a baseline; it does not flood Telegram with old posts.
            baseline = [str(item["url"]) for item in candidates]
            self.db.set_kv(KEY, json.dumps(baseline[-1500:]))
            logger.info("AI release monitor baseline created with %d existing items.", len(baseline))
            return f"AI release baseline created ({len(baseline)} existing items); no old alerts sent."
        fresh = [item for item in candidates if str(item["url"]) not in seen]
        sent = 0
        for item in reversed(fresh):
            try:
                await self.send_text(format_alert(item))
                sent += 1
                seen.add(str(item["url"]))
            except Exception:
                logger.exception("Could not send AI release alert: %s", item.get("url"))
        # Persist successful sends only; keep bounded history.
        self.db.set_kv(KEY, json.dumps(list(seen)[-1500:]))
        return f"AI release check complete: {sent} new alert(s) sent; {len(candidates)} relevant item(s) scanned."
