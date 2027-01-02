"""Fetch release announcements from official RSS/Atom feeds and GitHub releases."""
from __future__ import annotations

import html
import logging
import re
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

logger = logging.getLogger(__name__)
FEEDS = {
    "OpenAI": "https://openai.com/news/rss.xml",
    # Anthropic has no official news RSS; use this maintained newsroom mirror.
    "Anthropic": "https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_news.xml",
    "Google AI": "https://blog.google/technology/ai/rss/",
    "Hugging Face": "https://huggingface.co/blog/feed.xml",
    "Google DeepMind": "https://deepmind.google/blog/rss.xml",
}
GITHUB_RELEASES = [
    "ollama/ollama", "vllm-project/vllm", "huggingface/transformers",
    "modelcontextprotocol/servers", "langchain-ai/langchain", "run-llama/llama_index",
    "unslothai/unsloth", "ggml-org/llama.cpp",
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


def _decompress(body, encoding):
    """Undo gzip/deflate (urllib does not). Some CDNs compress even without a matching header."""
    if body[:2] == b"\x1f\x8b" or encoding in ("gzip", "x-gzip"):
        wbits = 31
    elif encoding == "deflate":
        wbits = 15 if body[:1] == b"\x78" else -15
    else:
        return body
    return zlib.decompressobj(wbits).decompress(body, 5_000_000)


def _fetch(url):
    """Return (body, HTTP status, Content-Type)."""
    request = urllib.request.Request(url, headers={
        "User-Agent": "AI-Release-Intelligence/1.0",
        "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    })
    with urllib.request.urlopen(request, timeout=18) as response:
        body = response.read(2_000_000)
        encoding = (response.headers.get("Content-Encoding") or "").strip().lower()
        return _decompress(body, encoding), response.status, response.headers.get("Content-Type", "")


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


def _fetch_feed(url, publisher):
    body, status, content_type = _fetch(url)
    head = body[:120].decode("utf-8", errors="replace")
    if "text/html" in content_type.lower() or head.lstrip().lower().startswith(("<!doctype html", "<html")):
        logger.warning("Skipping feed (%s): got HTML (HTTP %s, Content-Type %s)", publisher, status, content_type)
        return []
    try:
        return _parse_feed(body, publisher)
    except ET.ParseError:
        logger.warning("Bad feed XML (%s): HTTP %s, Content-Type %s, starts %r", publisher, status, content_type, head)
        raise


def fetch_latest():
    """Fetch release feeds; individual source failures never stop other sources."""
    results = []
    for publisher, url in FEEDS.items():
        try:
            results.extend(_fetch_feed(url, publisher))
        except Exception as exc:
            logger.warning("AI news feed failed (%s): %s", publisher, exc)
    for repo in GITHUB_RELEASES:
        try:
            results.extend(_fetch_feed(f"https://github.com/{repo}/releases.atom", f"GitHub: {repo}"))
        except Exception as exc:
            logger.warning("GitHub release feed failed (%s): %s", repo, exc)
    return results

