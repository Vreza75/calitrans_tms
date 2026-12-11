"""Genuine MIME ingestion for disposable-database tests.

A raw RFC 822 message is served by a fake IMAP connection to production
``email_client._fetch_recent_emails``, which fetches it and decodes it with
production ``get_email_body`` / ``get_email_attachments`` exactly as a real
sync does. The resulting message dicts are then ingested by the unchanged
``sync_operations_email_engine``. Only the network is replaced.
Synthetic data only.
"""
from __future__ import annotations

from email.message import EmailMessage
from unittest import mock
from uuid import uuid4

from sqlalchemy import text

SENDER = "dispatch@shipper.example"
MAILBOX = "dispatch@calitranscorp.com"
_LETTERS = str.maketrans("0123456789", "ghijklmnop")


class FakeIMAP:
    """The four IMAP calls _fetch_recent_emails makes, over raw messages."""

    def __init__(self, messages: list[bytes]):
        self._messages = messages

    def login(self, user, password):
        return "OK", [b"logged in"]

    def select(self, mailbox):
        return "OK", [str(len(self._messages)).encode()]

    def search(self, charset, query):
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self._messages)))]

    def fetch(self, email_id, spec):
        raw = self._messages[int(email_id) - 1]
        return "OK", [(b"1 (RFC822 {%d}" % len(raw), raw), b")"]

    def logout(self):
        return "BYE", [b""]


def build_mime(body: str, *, subject: str | None = None, attachments=(), html: str | None = None) -> tuple[str, bytes]:
    """(subject, raw bytes). attachments: (filename, bytes, mime type).
    A letters-only subject token avoids being read as a reference number."""
    subject = subject or f"Booking request {uuid4().hex[:8].translate(_LETTERS)}"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, SENDER, MAILBOX
    msg["Message-ID"] = f"<{uuid4().hex}@example.invalid>"
    msg["Date"] = "Fri, 11 Dec 2026 08:00:00 -0600"
    msg.set_content(body, charset="utf-8")
    if html is not None:
        msg.add_alternative(html, subtype="html", charset="utf-8")
    for filename, content, mime_type in attachments:
        maintype, subtype = mime_type.split("/", 1)
        msg.add_attachment(content, maintype=maintype, subtype=subtype, filename=filename)
    return subject, bytes(msg)


def fetch_production(raw: bytes) -> list[dict]:
    """Production fetch and MIME decoding of one raw message."""
    from services import email_client

    with mock.patch.object(email_client.imaplib, "IMAP4_SSL", lambda *a, **k: FakeIMAP([raw])):
        return email_client._fetch_recent_emails(
            limit=1, email_address=MAILBOX, email_password="synthetic", include_attachments=True,
        )


def ingest_mime(engine, body: str, *, subject: str | None = None, attachments=(), html: str | None = None) -> int:
    """Ingest one genuine MIME message; return its order_intake id."""
    from services import email_client, operations_inbox_service

    subject, raw = build_mime(body, subject=subject, attachments=attachments, html=html)
    messages = fetch_production(raw)
    assert len(messages) == 1, messages
    with mock.patch.object(email_client, "fetch_operations_email_sync",
                           lambda limit=12, time_budget_seconds=None: messages):
        operations_inbox_service.sync_operations_email_engine(limit=5, time_budget_seconds=30)
    with engine.connect() as conn:
        return conn.execute(text("select id from order_intake where source_subject = :s"),
                            {"s": subject}).scalar_one()
