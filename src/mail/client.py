"""Gmail IMAP/SMTP client using App Password."""

from __future__ import annotations

import email
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.message import Message
from typing import Iterable

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)
URL_REGEX = re.compile(r"https?://[^\s<>\"'()]+")


@dataclass
class EmailItem:
    uid: str
    message_id: str
    sender: str
    subject: str
    body_text: str
    links: list[str]
    date_raw: str


def _decode_header_value(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _extract_body_and_links(msg: Message) -> tuple[str, list[str]]:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = str(part.get("Content-Disposition") or "")
            if "attachment" in disposition.lower():
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if content_type == "text/plain":
                plain_parts.append(decoded)
            elif content_type == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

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


class GmailImapClient:
    """Reads, labels, and organizes Gmail messages via IMAP + App Password."""

    def __init__(self, address: str, app_password: str, imap_host: str = "imap.gmail.com") -> None:
        self.address = address
        self.app_password = app_password
        self.imap_host = imap_host

    def is_configured(self) -> bool:
        return bool(self.address and self.app_password)

    def fetch_recent_emails(self, lookback_days: int = 3, limit: int = 40) -> list[EmailItem]:
        if not self.is_configured():
            logger.warning("Gmail IMAP credentials not set; skipping fetch.")
            return []

        since_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%d-%b-%Y")
        items: list[EmailItem] = []

        with imaplib.IMAP4_SSL(self.imap_host) as imap:
            imap.login(self.address, self.app_password)
            imap.select("INBOX")
            status, data = imap.uid("search", None, f'(SINCE "{since_date}")')
            if status != "OK" or not data or not data[0]:
                return []

            uids = data[0].split()[-limit:]
            for uid_bytes in reversed(uids):
                uid = uid_bytes.decode("utf-8")
                res, msg_data = imap.uid("fetch", uid_bytes, "(BODY.PEEK[])")
                if res != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                raw_bytes = msg_data[0][1]
                msg = email.message_from_bytes(raw_bytes)
                msg_id = (msg.get("Message-ID") or f"uid-{uid}").strip()
                subject = _decode_header_value(msg.get("Subject"))
                sender = _decode_header_value(msg.get("From"))
                date_raw = _decode_header_value(msg.get("Date"))
                body_text, links = _extract_body_and_links(msg)
                items.append(
                    EmailItem(
                        uid=uid,
                        message_id=msg_id,
                        sender=sender,
                        subject=subject,
                        body_text=body_text,
                        links=links,
                        date_raw=date_raw,
                    )
                )

        return items

    def apply_label(self, uid: str, label: str, archive: bool = False) -> None:
        """Apply a Gmail label via X-GM-LABELS (or copy to folder fallback) and optionally archive."""
        if not self.is_configured() or not label:
            return
        try:
            with imaplib.IMAP4_SSL(self.imap_host) as imap:
                imap.login(self.address, self.app_password)
                imap.select("INBOX")
                quoted = f'"{label}"'
                typ, _ = imap.uid("store", uid, "+X-GM-LABELS", f"({quoted})")
                if typ != "OK":
                    imap.create(quoted)
                    imap.uid("copy", uid, quoted)
                if archive:
                    imap.uid("store", uid, "+FLAGS", "(\\Deleted)")
                    imap.expunge()
        except Exception as exc:
            logger.warning("Could not apply label '%s' to UID %s: %s", label, uid, exc)
