"""Fetch release announcements from official RSS/Atom feeds and GitHub releases."""
from __future__ import annotations

import html
import logging
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

logger = logging.getLogger(__name__)
FEEDS = {
    # Verified: each returns valid, parseable feed content when this list was written.
    "OpenAI": "https://openai.com/news/rss.xml",
    # Anthropic has no official news RSS; use this maintained newsroom mirror.
    "Anthropic": "https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_news.xml",
    "Google AI": "https://blog.google/technology/ai/rss/",
    "Google Gemini": "https://blog.google/products/gemini/rss/",
    "Google Developers": "https://developers.googleblog.com/feeds/posts/default",
    "Hugging Face": "https://huggingface.co/blog/feed.xml",
    "Google DeepMind": "https://deepmind.google/blog/rss.xml",
    "Mistral": "https://mistral.ai/news/rss",
    "Qwen": "https://qwenlm.github.io/blog/index.xml",
    "ElevenLabs": "https://elevenlabs.io/blog/rss.xml",
    "Microsoft AI": "https://www.microsoft.com/en-us/ai/blog/feed/",
    "Replicate": "https://replicate.com/blog/rss",
    "Cursor": "https://www.cursor.com/changelog/rss.xml",
    "Vercel": "https://vercel.com/atom",
    "GitHub Changelog": "https://github.blog/changelog/feed/",
    # AI-category filtered feed of new products (AI apps and tools).
    "Product Hunt (AI)": "https://www.producthunt.com/feed?category=artificial-intelligence",
}
GITHUB_RELEASES = [
    "ollama/ollama", "vllm-project/vllm", "huggingface/transformers",
    "modelcontextprotocol/servers", "langchain-ai/langchain", "run-llama/llama_index",
    "unslothai/unsloth", "ggml-org/llama.cpp",
    "meta-llama/llama-models", "mistralai/mistral-inference", "huggingface/diffusers",
    "Comfy-Org/ComfyUI", "Lightricks/LTX-Video",
]

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


def clean_text(value: str) -> str:
    """Strip HTML tags, decode entities, and collapse whitespace."""
    without_tags = _TAG_RE.sub(" ", value or "")
    return _SPACE_RE.sub(" ", html.unescape(without_tags)).strip()


def _text(node, *names):
    for name in names:
        found = node.find(name)
        if found is not None and found.text:
            return found.text.strip()
    return ""


def _date(value):
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "AI-Release-Intelligence/1.0", "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml"})
    with urllib.request.urlopen(request, timeout=18) as response:
        return response.read(2_000_000)


def _parse_feed(xml_bytes, publisher):
    root = ET.fromstring(xml_bytes)
    entries = root.findall(".//item") or root.findall(".//{*}entry")
    output = []
    for item in entries[:12]:
        title = clean_text(_text(item, "title", "{*}title"))
        link = _text(item, "link", "{*}link")
        if not link:
            link_node = item.find("{*}link")
            if link_node is not None:
                link = link_node.attrib.get("href", "")
        summary = clean_text(_text(item, "description", "summary", "{*}summary", "{*}content"))[:500]
        date = _text(item, "pubDate", "published", "updated", "{*}published", "{*}updated")
        if title and link.startswith("http"):
            output.append({"title": title, "url": link, "publisher": publisher, "date": _date(date), "summary": summary})
    return output


def fetch_latest():
    """Fetch release feeds; individual source failures never stop other sources."""
    results = []
    for publisher, url in FEEDS.items():
        try:
            results.extend(_parse_feed(_fetch(url), publisher))
        except Exception as exc:
            logger.warning("AI news feed failed (%s): %s", publisher, exc)
    for repo in GITHUB_RELEASES:
        try:
            results.extend(_parse_feed(_fetch(f"https://github.com/{repo}/releases.atom"), f"GitHub: {repo}"))
        except Exception as exc:
            logger.warning("GitHub release feed failed (%s): %s", repo, exc)
    return results

