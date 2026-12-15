"""Helpers for unit tests that run db_client against a private SQLite file.

QA mode (CALITRANS_ALLOW_QA_DATA, see db_client._enforce_qa_database_safety)
is a process-wide guard that the certification runners export so that every
db_client connection in the PostgreSQL certification suites must target the
one acknowledged disposable database. A unit test that points db_client at
its own temporary SQLite file is not that database, so the guard correctly
refuses it whenever the runner's QA mode leaks into the same pytest session.
Such tests leave QA mode for their own duration only; PostgreSQL-backed
tests keep it.
"""
QA_MODE_VARIABLES = ("CALITRANS_ALLOW_QA_DATA", "CALITRANS_QA_DATABASE_IDENTITY")


def leave_qa_mode(monkeypatch) -> None:
    """For a test whose db_client target is a private SQLite file."""
    for name in QA_MODE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
