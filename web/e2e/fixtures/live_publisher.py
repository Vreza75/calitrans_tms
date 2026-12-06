"""Run the real event publisher with disposable transactions and pinned TLS."""
import os
import re
import sys
from functools import partial
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

from db_client import verified_destructive_test_transaction
from realtime.publisher import SupabaseBroadcastPublisher
from scripts.process_realtime_events import main
from services import realtime_publisher


def run() -> int:
    if sys.argv[1:] not in (["process"], ["process", "--max-events", "1"]):
        raise ValueError("The disposable publisher only accepts process with the default bound or a one-event bound.")
    dsn = os.environ["CALITRANS_E2E_PYTHON_DSN"]
    origin = os.environ["CALITRANS_E2E_PUBLISH_ORIGIN"]
    fingerprint = os.environ["CALITRANS_E2E_PUBLISH_CERT"]
    if not re.fullmatch(r"[0-9A-Fa-f]{64}", fingerprint):
        raise ValueError("Publisher requires a project-specific TLS fingerprint.")
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or parsed.hostname not in {"127.0.0.1", "::1"} or (
        parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
    ):
        raise ValueError("Publisher requires an authorized loopback HTTPS origin.")

    class PinnedAdapter(HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            super().init_poolmanager(*args, assert_fingerprint=fingerprint, **kwargs)

    transaction = partial(verified_destructive_test_transaction, dsn)

    with requests.Session() as session:
        session.trust_env = False
        session.verify = os.environ.get("CALITRANS_E2E_PUBLISH_CA_FILE") or True
        session.mount("https://", PinnedAdapter())

        def post(url, **kwargs):
            if not url.startswith(origin + "/"):
                raise ValueError("Publisher request leaves the authorized origin.")
            return session.post(url, allow_redirects=False, **kwargs)

        publisher = SupabaseBroadcastPublisher(
            base_url=origin, service_role_key=os.environ["CALITRANS_E2E_PUBLISH_KEY"], post=post,
        )
        with patch.object(realtime_publisher, "transaction", transaction), patch.object(
            realtime_publisher, "get_publisher", return_value=publisher,
        ):
            return main()


if __name__ == "__main__":
    raise SystemExit(run())
