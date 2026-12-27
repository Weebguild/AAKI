"""Safe read + draft-only Gmail integration for AAKI using Python's built-in imaplib.

Requires GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env (use a Google App Password,
never your real account password). Never sends email automatically.
"""

from __future__ import annotations

import email
import imaplib
import os
import time
from email.header import decode_header
from email.message import EmailMessage
from typing import Any

from aaki.config import load_env

_IMAP_HOST = "imap.gmail.com"
_IMAP_PORT = 993


def _credentials() -> tuple[str, str]:
    load_env()
    addr = os.environ.get("GMAIL_ADDRESS", "").strip()
    pw = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    return addr, pw


def is_configured() -> bool:
    addr, pw = _credentials()
    return bool(addr and pw)


def _decode(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    out: list[str] = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(chunk)
    return "".join(out).strip()


def _snippet(msg: email.message.Message, max_chars: int = 240) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get("Content-Disposition"):
                payload = part.get_payload(decode=True)
                if payload:
                    text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                    return " ".join(text.split())[:max_chars]
        return ""
    payload = msg.get_payload(decode=True)
    if not payload:
        return ""
    text = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
    return " ".join(text.split())[:max_chars]


def _connect() -> imaplib.IMAP4_SSL:
    addr, pw = _credentials()
    if not addr or not pw:
        raise RuntimeError(
            "Gmail is not configured yet. Add GMAIL_ADDRESS and GMAIL_APP_PASSWORD "
            "(a Google App Password) to .env and restart AAKI."
        )
    if "@" not in addr:
        addr = addr + "@gmail.com"
    imap = imaplib.IMAP4_SSL(_IMAP_HOST, _IMAP_PORT)
    imap.login(addr, pw)
    return imap


def _fetch_messages(criteria: str, limit: int = 5) -> list[dict[str, Any]]:
    limit = max(1, min(15, int(limit)))
    imap = _connect()
    try:
        imap.select("INBOX", readonly=True)
        status, data = imap.search(None, criteria)
        if status != "OK" or not data or not data[0]:
            return []
        ids = data[0].split()[-limit:]
        ids.reverse()  # newest first
        results: list[dict[str, Any]] = []
        for msg_id in ids:
            st, msg_data = imap.fetch(msg_id, "(RFC822)")
            if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            results.append(
                {
                    "from": _decode(msg.get("From")),
                    "subject": _decode(msg.get("Subject")),
                    "date": _decode(msg.get("Date")),
                    "snippet": _snippet(msg),
                }
            )
        return results
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def check_inbox(limit: int = 5, unread_only: bool = True) -> dict[str, Any]:
    criteria = "UNSEEN" if unread_only else "ALL"
    emails = _fetch_messages(criteria, limit=limit)
    return {
        "ok": True,
        "unread_only": unread_only,
        "count": len(emails),
        "emails": emails,
    }


def search_emails(query: str, limit: int = 5) -> dict[str, Any]:
    q = query.strip().replace('"', "")
    if not q:
        return {"ok": False, "error": "Provide a search query."}
    criteria = f'(OR FROM "{q}" SUBJECT "{q}")'
    emails = _fetch_messages(criteria, limit=limit)
    return {
        "ok": True,
        "query": q,
        "count": len(emails),
        "emails": emails,
    }


def draft_email(to: str, subject: str, body: str) -> dict[str, Any]:
    addr, _ = _credentials()
    if "@" not in addr:
        addr = addr + "@gmail.com"
    msg = EmailMessage()
    msg["From"] = addr
    msg["To"] = to.strip()
    msg["Subject"] = subject.strip()
    msg.set_content(body.strip())

    imap = _connect()
    try:
        imap.append(
            '"[Gmail]/Drafts"',
            "\\Draft",
            imaplib.Time2Internaldate(time.time()),
            msg.as_bytes(),
        )
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return {"ok": True, "draft_saved": True, "to": to.strip(), "subject": subject.strip()}
