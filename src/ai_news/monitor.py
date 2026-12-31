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
KNOWN_SOURCES_KEY = "ai_news_known_sources_v1"
MAX_SEEN = 1500

# Publishers that existed before per-source tracking. Used only when KNOWN_SOURCES_KEY is absent,
# so that existing sources are not re-baselined and newly added sources are.
LEGACY_PUBLISHERS = frozenset(
    {"OpenAI", "Anthropic", "Google AI", "Hugging Face", "Google DeepMind"}
    | {f"GitHub: {repo}" for repo in (
        "ollama/ollama", "vllm-project/vllm", "huggingface/transformers",
        "modelcontextprotocol/servers", "langchain-ai/langchain", "run-llama/llama_index",
        "unslothai/unsloth", "ggml-org/llama.cpp",
    )}
)

TERMS = re.compile(r"\b(ai|artificial intelligence|llm|model|agent|mcp|inference|embedding|multimodal|reasoning|image generation|video generation|speech|voice|coding assistant|copilot|transformer|diffusion|gpu|vector database|open.?source)\b", re.I)

# Category groups in priority order: (label, words). Matched on whole words only.
CATEGORIES = [
    ("MCP / Integrations", ("mcp", "model context protocol")),
    ("AI Agents", ("agent", "agents", "agentic")),
    ("Generative Media", ("image", "video", "audio", "speech", "voice", "diffusion")),
    ("Developer Tools / Infrastructure", ("inference", "gpu", "vector", "embedding", "framework", "sdk", "api")),
    ("AI Models", ("model", "models", "llm", "reasoning", "multimodal")),
]

# Titles matching these are opinion, research, event, or educational posts, not launches.
NON_ANNOUNCEMENT = re.compile(
    r"\b(webinar|meetup|conference|summit|hackathon|livestream|event|podcast|interview|opinion|essay|"
    r"perspectives?|thoughts|lessons|case stud(?:y|ies)|customer stor(?:y|ies)|research|paper|study|survey|"
    r"policy|governance|safety|reflections?|how to|tutorial|guide|why)\b",
    re.I,
)
# Wording that signals a real release or launch.
LAUNCH = re.compile(
    r"\b(introduc\w*|launch\w*|releas\w*|announc\w*|now available|available now|open[- ]?source[sd]?|"
    r"rolls? out|new models?|new versions?|unveil\w*|preview|general availability|ships?|v?\d+(?:\.\d+)+)\b",
    re.I,
)


def _has_term(text: str, words: tuple[str, ...]) -> bool:
    pattern = r"\b(?:" + "|".join(re.escape(w) for w in words) + r")s?\b"
    return re.search(pattern, text) is not None


def classify(title: str, summary: str = "") -> str:
    text = f"{title} {summary}".lower()
    for label, words in CATEGORIES:
        if _has_term(text, words):
            return label
    return "AI Product / Update"


def is_relevant(item: dict) -> bool:
    title = str(item.get("title", ""))
    summary = str(item.get("summary", ""))
    return bool(title and item.get("url", "").startswith("http") and TERMS.search(title + " " + summary))


def is_announcement(item: dict) -> bool:
    """True for genuine release or launch posts; False for opinion, research, or event posts."""
    publisher = str(item.get("publisher", ""))
    if publisher.startswith("GitHub:"):
        return True  # a GitHub release is a release by definition
    title = str(item.get("title", ""))
    summary = str(item.get("summary", ""))
    if NON_ANNOUNCEMENT.search(title):
        return False
    if publisher.startswith("Product Hunt"):
        return True  # a Product Hunt post is a new product launch
    return LAUNCH.search(f"{title} {summary}") is not None


def load_list(raw: str | None) -> list[str]:
    """Load a stored JSON list, preserving order and dropping duplicates. Invalid input yields []."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return list(dict.fromkeys(str(x) for x in data))


def load_seen(raw: str | None) -> list[str]:
    return load_list(raw)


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
    def __init__(self, db, send_text: Callable[..., Awaitable[None]]):
        self.db = db
        self.send_text = send_text

    async def poll(self) -> str:
        items = await asyncio.to_thread(fetch_latest)
        candidates = [item for item in items if is_relevant(item) and is_announcement(item)]
        raw = self.db.get_kv(KEY)
        if not raw:
            # First run establishes a baseline; it does not flood Telegram with old posts.
            baseline = list(dict.fromkeys(str(item["url"]) for item in candidates))
            self.db.set_kv(KEY, json.dumps(baseline[-MAX_SEEN:]))
            self.db.set_kv(KNOWN_SOURCES_KEY, json.dumps(sorted({str(i["publisher"]) for i in items})))
            logger.info("AI release monitor baseline created with %d existing items.", len(baseline))
            return f"AI release baseline created ({len(baseline)} existing items); no old alerts sent."

        seen = load_seen(raw)
        seen_set = set(seen)

        # A source that returns entries for the first time (a newly added feed) is baselined silently:
        # its current items are recorded as seen and never alerted, so adding a source does not flood
        # the chat. Known sources are tracked from every returned item, not only announcements.
        known_raw = self.db.get_kv(KNOWN_SOURCES_KEY)
        known = set(load_list(known_raw)) if known_raw else set(LEGACY_PUBLISHERS)
        returned = {str(item["publisher"]) for item in items}
        newcomers = returned - known
        if newcomers:
            for item in candidates:
                url = str(item["url"])
                if str(item["publisher"]) in newcomers and url not in seen_set:
                    seen.append(url)
                    seen_set.add(url)
            logger.info("Baselined new AI release sources silently: %s", sorted(newcomers))
            self.db.set_kv(KEY, json.dumps(seen[-MAX_SEEN:]))
        known |= returned
        self.db.set_kv(KNOWN_SOURCES_KEY, json.dumps(sorted(known)))

        fresh = [
            item for item in candidates
            if str(item["publisher"]) not in newcomers and str(item["url"]) not in seen_set
        ]
        sent = 0
        for item in reversed(fresh):
            url = str(item["url"])
            try:
                # Raises if Telegram is not ready or no chat is known; the URL is then not marked seen.
                await self.send_text(format_alert(item), plain=True)
            except Exception:
                logger.exception("Could not send AI release alert: %s", url)
                continue
            sent += 1
            if url not in seen_set:
                seen.append(url)
                seen_set.add(url)
            # Persist after each success so a crash cannot re-send already-delivered alerts.
            self.db.set_kv(KEY, json.dumps(seen[-MAX_SEEN:]))
        self.db.set_kv(KEY, json.dumps(seen[-MAX_SEEN:]))
        return f"AI release check complete: {sent} new alert(s) sent; {len(candidates)} relevant announcement(s) scanned."

