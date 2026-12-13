"""Cross-revision ingestion for disposable-database tests.

Ingests a genuine MIME message with the code of an earlier git revision
(a detached worktree, run in a subprocess) into the same disposable
database the current code then reads and mutates. This produces exactly
the records earlier revisions persisted - including their provenance
markers - rather than hand-written approximations. Synthetic data only.

The worktree is created once per revision and test session. When the
revision is not available (e.g. a shallow clone) the caller is skipped.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.integration.operations_inbox.mime_ingest import build_mime

REPO = Path(__file__).resolve().parents[3]

# Earlier PR #29 heads whose persisted customer provenance the current code
# must not trust blindly.
ROUND_1_HEAD = "5e1c68387d3bc0ce1057c2b9ee3e6d7c378c68fd"  # raw marker lost U+200B
ROUND_2_HEAD = "c6f8cb0d9316c098c79a4314169bfd845b239a6c"  # trailing U+200B line broke raw alignment

_WORKTREES: dict[str, Path] = {}

# Runs inside the earlier revision's worktree. Mirrors mime_ingest.ingest_mime
# with that revision's own email_client and sync engine.
_DRIVER = r"""
import base64, json, sys
from unittest import mock
sys.path.insert(0, ".")
url, raw = sys.argv[1], base64.b64decode(sys.argv[2])
import db_client
original = db_client.get_secret
db_client.get_secret = lambda name, default=None: url if name == "DATABASE_URL" else original(name, default)

class FakeIMAP:
    def __init__(self, *a, **k): pass
    def login(self, user, password): return "OK", [b"ok"]
    def select(self, mailbox): return "OK", [b"1"]
    def search(self, charset, query): return "OK", [b"1"]
    def fetch(self, email_id, spec): return "OK", [(b"1 (RFC822 {%d}" % len(raw), raw), b")"]
    def logout(self): return "BYE", [b""]

from services import email_client, operations_inbox_service
with mock.patch.object(email_client.imaplib, "IMAP4_SSL", FakeIMAP):
    messages = email_client._fetch_recent_emails(
        limit=1, email_address="dispatch@calitranscorp.com", email_password="synthetic", include_attachments=True)
assert len(messages) == 1, messages
with mock.patch.object(email_client, "fetch_operations_email_sync",
                       lambda limit=12, time_budget_seconds=None: messages):
    operations_inbox_service.sync_operations_email_engine(limit=5, time_budget_seconds=30)
print(json.dumps({"ok": True}))
"""


def worktree(revision: str) -> Path:
    if revision in _WORKTREES:
        return _WORKTREES[revision]
    if subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", f"{revision}^{{commit}}"],
                      capture_output=True).returncode != 0:
        pytest.skip(f"revision {revision[:7]} is not available in this clone")
    path = Path(tempfile.mkdtemp(prefix=f"legacy-{revision[:7]}-")) / "tree"
    subprocess.run(["git", "-C", str(REPO), "worktree", "add", "--detach", str(path), revision],
                   check=True, capture_output=True)
    _WORKTREES[revision] = path
    return path


def remove_worktrees() -> None:
    for path in _WORKTREES.values():
        subprocess.run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(path)], capture_output=True)
    _WORKTREES.clear()


def ingest_mime_at(revision: str, engine, url: str, body: str, *, subject: str | None = None,
                   attachments=()) -> int:
    """Ingest one genuine MIME message with ``revision``'s code; return its
    order_intake id."""
    tree = worktree(revision)
    subject, raw = build_mime(body, subject=subject, attachments=attachments)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
    env["PYTHONPATH"] = str(tree)
    result = subprocess.run(
        [sys.executable, "-c", _DRIVER, url, base64.b64encode(raw).decode()],
        cwd=tree, env=env, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0 and json.loads(result.stdout.strip().splitlines()[-1])["ok"], result.stderr[-3000:]
    with engine.connect() as conn:
        return conn.execute(text("select id from order_intake where source_subject = :s"),
                            {"s": subject}).scalar_one()
