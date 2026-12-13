"""Composio REST API v3.1 Gmail client (works without IMAP App Passwords)."""

from __future__ import annotations

import os

import base64
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from src.mail.client import EmailItem

logger = logging.getLogger(__name__)
URL_REGEX = re.compile(r"https?://[^\s<>\"'()]+")
COMPOSIO_BASE = "https://backend.composio.dev/api"


def _decode_b64url(data: str) -> str:
    padded = data.replace("-", "+").replace("_", "/")
    padded += "=" * (-len(padded) % 4)
    return base64.b64decode(padded).decode("utf-8", errors="replace")


def _extract_from_payload(payload: dict[str, Any]) -> tuple[str, list[str]]:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def walk(node: dict[str, Any]) -> None:
        mime = str(node.get("mimeType") or "")
        body = (node.get("body") or {}).get("data")
        if body:
            decoded = _decode_b64url(body)
            if mime == "text/plain":
                plain_parts.append(decoded)
            elif mime == "text/html":
                html_parts.append(decoded)
        for part in node.get("parts") or []:
            walk(part)

    walk(payload)

    links: list[str] = []
    seen: set[str] = set()

    def add_link(url: str) -> None:
        clean = url.rstrip(".,;)")
        if clean not in seen:
            seen.add(clean)
            links.append(clean)

    for html in html_parts:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup.find_all("a", href=True):
            href = str(tag["href"]).strip()
            if href.startswith(("http://", "https://")):
                add_link(href)
        if not plain_parts:
            plain_parts.append(soup.get_text(" ", strip=True))

    text = "\n".join(plain_parts).strip()
    for match in URL_REGEX.findall(text):
        add_link(match)

    return text, links


class ComposioGmailClient:
    """Reads and labels Gmail via Composio REST API using OAuth connection."""

    def __init__(
        self,
        api_key: str,
        connected_account_id: str = "",
        target_email: str = "",
    ) -> None:
        self.api_key = api_key.strip()
        self.connected_account_id = connected_account_id.strip()
        self.target_email = target_email.strip().lower()
        self._label_cache: dict[str, str] = {}

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.api_key, "Content-Type": "application/json"}

    def _resolve_account_id(self, client: httpx.Client) -> str:
        if self.connected_account_id:
            return self.connected_account_id
        resp = client.get(
            f"{COMPOSIO_BASE}/v3/connected_accounts",
            params={"toolkit_slugs": "gmail", "statuses": "ACTIVE"},
            headers=self._headers(),
        )
        resp.raise_for_status()
        items = resp.json().get("items") or []
        if not items:
            raise RuntimeError("No ACTIVE Gmail account found in Composio.")
        if self.target_email:
            for item in items:
                blob = str(item).lower()
                if self.target_email in blob:
                    self.connected_account_id = str(item["id"])
                    return self.connected_account_id
        self.connected_account_id = str(items[0]["id"])
        return self.connected_account_id

    def _execute(self, client: httpx.Client, tool_slug: str, arguments: dict[str, Any]) -> dict[str, Any]:
        account_id = self._resolve_account_id(client)
        resp = client.post(
            f"{COMPOSIO_BASE}/v3.1/tools/execute/{tool_slug}",
            headers=self._headers(),
            json={
                "connected_account_id": account_id,
                "user_id": os.getenv("COMPOSIO_USER_ID", "cain-hackathon-agent"),
                "arguments": arguments,
                "version": "latest",
            },
        )
        resp.raise_for_status()
        body = resp.json()
        if body.get("error"):
            raise RuntimeError(f"Composio {tool_slug} error: {body['error']}")
        return body.get("data") or {}

    def fetch_recent_emails(self, lookback_days: int = 3, limit: int = 40) -> list[EmailItem]:
        if not self.is_configured():
            return []

        after_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y/%m/%d")
        items: list[EmailItem] = []

        with httpx.Client(timeout=30.0) as client:
            data = self._execute(
                client,
                "GMAIL_FETCH_EMAILS",
                {
                    "query": f"in:inbox after:{after_date}",
                    "max_results": min(limit, 50),
                    "include_payload": True,
                    "verbose": True,
                },
            )
            messages = data.get("messages") or []
            for msg in messages:
                msg_id = str(msg.get("messageId") or msg.get("id") or "")
                if not msg_id:
                    continue
                payload = msg.get("payload") or {}
                headers = {
                    str(h.get("name", "")).lower(): str(h.get("value", ""))
                    for h in (payload.get("headers") or [])
                }
                subject = str(msg.get("subject") or headers.get("subject") or "")
                sender = str(msg.get("sender") or headers.get("from") or "")
                date_raw = str(msg.get("messageTimestamp") or headers.get("date") or "")
                body_text, links = _extract_from_payload(payload)
                if not body_text:
                    body_text = str(msg.get("messageText") or msg.get("snippet") or "")
                    for match in URL_REGEX.findall(body_text):
                        if match not in links:
                            links.append(match)

                items.append(
                    EmailItem(
                        uid=msg_id,
                        message_id=headers.get("message-id") or msg_id,
                        sender=sender,
                        subject=subject,
                        body_text=body_text,
                        links=links,
                        date_raw=date_raw,
                    )
                )

        return items

    def apply_label(self, uid: str, label: str, archive: bool = False) -> None:
        if not self.is_configured() or not label or not uid:
            return
        try:
            with httpx.Client(timeout=20.0) as client:
                if label not in self._label_cache:
                    labels_data = self._execute(client, "GMAIL_LIST_LABELS", {})
                    for lbl in labels_data.get("labels") or []:
                        if lbl.get("name") == label:
                            self._label_cache[label] = str(lbl["id"])
                            break
                    if label not in self._label_cache:
                        created = self._execute(client, "GMAIL_CREATE_LABEL", {"name": label})
                        lbl_obj = created.get("label") or created
                        if lbl_obj.get("id"):
                            self._label_cache[label] = str(lbl_obj["id"])

                label_id = self._label_cache.get(label)
                if not label_id:
                    return
                args: dict[str, Any] = {"messageIds": [uid], "addLabelIds": [label_id]}
                if archive:
                    args["removeLabelIds"] = ["INBOX"]
                self._execute(client, "GMAIL_BATCH_MODIFY_MESSAGES", args)
        except Exception as exc:
            logger.warning("Could not apply Composio Gmail label '%s' to %s: %s", label, uid, exc)
