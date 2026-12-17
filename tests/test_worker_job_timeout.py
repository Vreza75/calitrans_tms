"""TMS-WORKER-FIX-01: attempt limit, per-job time limit and queue progress.

Two groups:
  - process tests (no database): workers.processor._run_handler against
    real child processes - time limit, kill, no late side effects.
  - PostgreSQL tests, gated behind MIGRATION_TEST_DATABASE_URL (a
    disposable database, never the app's DATABASE_URL): the real
    processor and repository end to end.

Handlers are module-level functions so they also work where child
processes are spawned rather than forked.
"""
from __future__ import annotations

import multiprocessing
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import text

import db_client
from repositories import worker_job_repo
from workers import processor

MIGRATION_TEST_DATABASE_URL = os.environ.get("MIGRATION_TEST_DATABASE_URL")
REPO_ROOT = Path(__file__).resolve().parent.parent
POSIX_ONLY = pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups are POSIX-only")


# --- handlers -------------------------------------------------------------

def _ok(payload):
    return True, ""


def _hang(payload):
    time.sleep(3600)
    return True, ""


def _raise(payload):
    raise RuntimeError("connection to postgresql://user:hunter2@db.internal:5432/prod failed")


def _exit_abruptly(payload):
    os._exit(3)


def _write_marker_late(payload):
    time.sleep(payload["delay"])
    Path(payload["marker"]).write_text("late")
    return True, ""


def _start_grandchild_then_hang(payload):
    code = f"import time, pathlib; time.sleep({payload['delay']}); pathlib.Path({payload['marker']!r}).write_text('late')"
    subprocess.Popen([sys.executable, "-c", code])
    time.sleep(3600)
    return True, ""


def _report_pid_then_hang(payload):
    Path(payload["pid_file"]).write_text(str(os.getpid()))
    time.sleep(3600)
    return True, ""


def _record(payload):
    with db_client.transaction() as conn:
        conn.execute(text("insert into fix01_effects (label) values (:label)"), {"label": payload["label"]})
    return True, ""


def _record_then_hang_uncommitted(payload):
    with db_client.transaction() as conn:
        conn.execute(text("insert into fix01_effects (label) values (:label)"), {"label": payload["label"]})
        time.sleep(3600)
    return True, ""


def _record_after_delay(payload):
    time.sleep(payload["delay"])
    return _record(payload)


def _fail(payload):
    return False, "transient failure"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie still answers kill(0); treat it as gone.
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split()[2] != "Z"
    except OSError:
        return True


# --- process tests (no database) ----------------------------------------------

def test_handler_result_is_returned_from_the_child():
    assert processor._run_handler(_ok, {}, 10) == (True, "", False)


def test_handler_exception_is_reported_and_sanitized():
    success, error, timed_out = processor._run_handler(_raise, {}, 10)
    assert (success, timed_out) == (False, False)
    assert "hunter2" not in error


def test_child_that_exits_without_a_result_is_a_failure_not_a_hang():
    success, error, timed_out = processor._run_handler(_exit_abruptly, {}, 10)
    assert (success, timed_out) == (False, False)
    assert "without reporting a result" in error


def test_hanging_handler_is_stopped_at_its_time_limit():
    started = time.monotonic()
    success, error, timed_out = processor._run_handler(_hang, {}, 0.5)
    elapsed = time.monotonic() - started
    assert (success, timed_out) == (False, True)
    assert "time limit" in error
    assert elapsed < 5
    assert not [c for c in multiprocessing.active_children() if c.is_alive()]


def test_timed_out_handler_cannot_produce_a_late_side_effect(tmp_path):
    marker = tmp_path / "late.txt"
    _, _, timed_out = processor._run_handler(_write_marker_late, {"delay": 1.5, "marker": str(marker)}, 0.3)
    assert timed_out
    time.sleep(2.5)
    assert not marker.exists()


@POSIX_ONLY
def test_timeout_also_stops_processes_the_handler_started(tmp_path):
    marker = tmp_path / "grandchild.txt"
    _, _, timed_out = processor._run_handler(_start_grandchild_then_hang, {"delay": 1.5, "marker": str(marker)}, 0.5)
    assert timed_out
    time.sleep(2.5)
    assert not marker.exists()


def _worker_running_one_job(pid_file: str) -> None:
    processor._run_handler(_report_pid_then_hang, {"pid_file": pid_file}, 1)


@POSIX_ONLY
def test_job_process_stops_itself_when_its_worker_is_killed(tmp_path):
    """Interrupted worker: kill -9 the worker mid-job; the orphaned job
    process must not run on unbounded (its SIGALRM backstop ends it at
    limit + grace)."""
    pid_file = tmp_path / "job.pid"
    worker = multiprocessing.get_context("fork").Process(target=_worker_running_one_job, args=(str(pid_file),))
    worker.start()
    deadline = time.monotonic() + 10
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    job_pid = int(pid_file.read_text())
    os.kill(worker.pid, signal.SIGKILL)
    worker.join(5)
    assert _alive(job_pid)  # orphaned, still within its limit
    deadline = time.monotonic() + 1 + processor._KILL_GRACE_SECONDS + 5
    while _alive(job_pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(job_pid)


@pytest.mark.parametrize("value", ["0", "-1", "900", "abc"])
def test_invalid_job_timeout_is_rejected(monkeypatch, value):
    monkeypatch.setenv("WORKER_JOB_TIMEOUT_SECONDS", value)
    with pytest.raises(ValueError):
        processor.job_timeout_seconds()


def test_job_timeout_default_env_and_override(monkeypatch):
    monkeypatch.delenv("WORKER_JOB_TIMEOUT_SECONDS", raising=False)
    assert processor.job_timeout_seconds() == 120
    monkeypatch.setenv("WORKER_JOB_TIMEOUT_SECONDS", "45")
    assert processor.job_timeout_seconds() == 45
    assert processor.job_timeout_seconds(10) == 10


def test_job_timeout_stays_below_the_reclaim_threshold():
    """A job inside its limit must never be reclaimed under a live worker."""
    assert processor.DEFAULT_JOB_TIMEOUT_SECONDS < processor.RECLAIM_STALE_AFTER.total_seconds()


def test_first_retry_still_waits_30_seconds():
    assert processor._backoff_for(1 - 1).total_seconds() == 30


def test_cli_rejects_an_invalid_job_timeout(monkeypatch, capsys):
    import scripts.process_worker_jobs as cli

    monkeypatch.setattr(sys, "argv", ["process_worker_jobs.py", "process", "--job-timeout-seconds", "0"])
    assert cli.main() == 2


def test_workflow_cannot_let_the_worker_step_starve_outbox_and_realtime():
    """Outbox and realtime must stay reachable: the worker step is capped
    by its own step limit (a failed step, not a cancelled job), the CLI's
    run budget plus one job limit fits inside it, and the later steps keep
    running after a worker failure."""
    workflow = (REPO_ROOT / ".github" / "workflows" / "process-jobs.yml").read_text()
    job_limit = int(re.search(r"^    timeout-minutes: (\d+)$", workflow, re.M).group(1))
    worker_step = re.search(r"id: worker_jobs\n(.*?)\n      - name:", workflow, re.S).group(1)
    assert "continue-on-error: true" in worker_step
    step_limit = int(re.search(r"timeout-minutes: (\d+)", worker_step).group(1))
    assert step_limit < job_limit

    import scripts.process_worker_jobs as cli

    worst_case = (
        cli.DEFAULT_MAX_RUNTIME_SECONDS + processor.DEFAULT_JOB_TIMEOUT_SECONDS + processor._KILL_GRACE_SECONDS
    )
    assert worst_case < step_limit * 60 - 20  # margin for start-up and reclaim

    for step_id in ("outbox", "realtime_events"):
        block = re.search(rf"id: {step_id}\n(.*?)(?:\n      - name:|\Z)", workflow, re.S).group(1)
        assert "continue-on-error: true" in block
        assert "\n        if:" not in block


# --- PostgreSQL end-to-end ------------------------------------------------------

@pytest.mark.skipif(not MIGRATION_TEST_DATABASE_URL, reason="set MIGRATION_TEST_DATABASE_URL to a disposable PostgreSQL database")
class TestQueueProgressOnPostgres:
    @pytest.fixture(autouse=True)
    def _schema(self, monkeypatch):
        monkeypatch.setattr(
            db_client, "get_secret", lambda name, default=None: MIGRATION_TEST_DATABASE_URL if name == "DATABASE_URL" else default
        )
        db_client._ENGINE_CACHE.pop(MIGRATION_TEST_DATABASE_URL, None)
        sql = (REPO_ROOT / "database" / "worker_jobs_migration.sql").read_text()
        with db_client.get_engine(MIGRATION_TEST_DATABASE_URL).begin() as conn:
            conn.execute(text("drop table if exists worker_jobs"))
            conn.execute(text("drop table if exists fix01_effects"))
            conn.execute(text("create table fix01_effects (id bigserial primary key, label text not null)"))
        with db_client.get_engine(MIGRATION_TEST_DATABASE_URL).begin() as conn:
            conn.exec_driver_sql(sql)
        monkeypatch.delenv("WORKER_JOB_TIMEOUT_SECONDS", raising=False)
        yield
        db_client.dispose_engine_pools()
        db_client._ENGINE_CACHE.pop(MIGRATION_TEST_DATABASE_URL, None)

    @staticmethod
    def _enqueue(key: str, job_type: str, payload: dict | None = None) -> int:
        with db_client.transaction() as conn:
            return worker_job_repo.enqueue_job(
                conn=conn, job_type=job_type, aggregate_type="test", aggregate_id=key,
                payload=payload or {}, idempotency_key=key,
            )

    @staticmethod
    def _row(job_id: int) -> dict:
        return db_client.read_records(
            "select status, attempt_count, last_error, available_at > now() as deferred from worker_jobs where id = :id",
            {"id": job_id},
        )[0]

    @staticmethod
    def _make_due() -> None:
        db_client.execute("update worker_jobs set available_at = now() where status = 'pending'")

    @staticmethod
    def _effects() -> list[str]:
        return [r["label"] for r in db_client.read_records("select label from fix01_effects order by id")]

    def test_hanging_job_reaches_the_attempt_limit_and_is_kept_for_recovery(self, monkeypatch):
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.hang", _hang)
        job_id = self._enqueue("hang-1", "test.hang")

        outcomes = []
        for _ in range(processor.MAX_ATTEMPTS):
            result = processor.process_one(timeout_seconds=0.5)
            outcomes.append((result["outcome"], result["timed_out"]))
            self._make_due()

        assert outcomes == [("retrying", True)] * (processor.MAX_ATTEMPTS - 1) + [("failed", True)]
        row = self._row(job_id)
        assert (row["status"], row["attempt_count"]) == ("failed", processor.MAX_ATTEMPTS)
        assert "time limit" in row["last_error"]
        assert processor.process_one(timeout_seconds=0.5) is None  # no longer blocks the queue

        with db_client.transaction() as conn:  # controlled recovery still works
            assert worker_job_repo.retry_job(conn, job_id)
        assert self._row(job_id)["status"] == "pending"

    def test_interrupted_job_keeps_its_attempt_count_and_stops_at_the_limit(self):
        job_id = self._enqueue("interrupted-1", "test.any")
        for expected_attempt in range(1, processor.MAX_ATTEMPTS + 1):
            with db_client.transaction() as conn:
                claimed = worker_job_repo.claim_next_job(conn)
            assert (claimed["id"], claimed["attempt_count"]) == (job_id, expected_attempt)
            # The worker is killed here: no result is ever recorded.
            db_client.execute("update worker_jobs set claimed_at = now() - interval '1 hour' where id = :id", {"id": job_id})
            with db_client.transaction() as conn:
                assert worker_job_repo.reclaim_stuck_processing(
                    conn, older_than=processor.RECLAIM_STALE_AFTER, max_attempts=processor.MAX_ATTEMPTS
                ) == 1
            row = self._row(job_id)
            assert row["attempt_count"] == expected_attempt
            if expected_attempt < processor.MAX_ATTEMPTS:
                assert (row["status"], row["last_error"]) == ("pending", worker_job_repo.INTERRUPTED_ERROR)
        assert (row["status"], row["last_error"]) == ("failed", worker_job_repo.INTERRUPTED_AT_LIMIT_ERROR)

    def test_reclaim_leaves_a_job_inside_its_window_alone(self):
        job_id = self._enqueue("fresh-1", "test.any")
        with db_client.transaction() as conn:
            worker_job_repo.claim_next_job(conn)
        with db_client.transaction() as conn:
            assert worker_job_repo.reclaim_stuck_processing(
                conn, older_than=processor.RECLAIM_STALE_AFTER, max_attempts=processor.MAX_ATTEMPTS
            ) == 0
        assert self._row(job_id)["status"] == "processing"

    def test_timed_out_handler_cannot_commit_late_or_leave_uncommitted_changes(self, monkeypatch):
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.late", _record_after_delay)
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.open_tx", _record_then_hang_uncommitted)
        self._enqueue("late-1", "test.late", {"label": "late", "delay": 1.5})
        self._enqueue("open-tx-1", "test.open_tx", {"label": "uncommitted"})

        results = processor.process_pending(timeout_seconds=0.5)
        assert [r["timed_out"] for r in results] == [True, True]
        time.sleep(2.5)
        assert self._effects() == []
        # The killed transaction released its locks and connection.
        open_sessions = db_client.read_records(
            "select count(*) as n from pg_stat_activity where datname = current_database() and state like 'idle in transaction%'"
        )[0]["n"]
        assert open_sessions == 0

    def test_jobs_after_a_hanging_job_still_complete(self, monkeypatch):
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.hang", _hang)
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.record", _record)
        hang_id = self._enqueue("order-1-hang", "test.hang")
        ok_id = self._enqueue("order-2-ok", "test.record", {"label": "after-hang"})

        results = processor.process_pending(timeout_seconds=0.5)
        assert [(r["id"], r["outcome"]) for r in results] == [(hang_id, "retrying"), (ok_id, "completed")]
        assert self._effects() == ["after-hang"]

    def test_run_budget_stops_claiming_new_jobs(self, monkeypatch):
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.hang", _hang)
        for i in range(4):
            self._enqueue(f"budget-{i}", "test.hang")
        started = time.monotonic()
        results = processor.process_pending(timeout_seconds=0.5, max_runtime_seconds=0.7)
        assert 1 <= len(results) < 4
        assert time.monotonic() - started < 0.7 + 0.5 + processor._KILL_GRACE_SECONDS

    def test_concurrent_workers_run_each_job_exactly_once(self, monkeypatch):
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.record", _record)
        ids = [self._enqueue(f"concurrent-{i}", "test.record", {"label": f"job-{i}"}) for i in range(24)]
        db_client.dispose_engine_pools()

        ctx = multiprocessing.get_context("fork")
        workers = [ctx.Process(target=processor.process_pending, kwargs={"timeout_seconds": 30}) for _ in range(4)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(120)
            assert w.exitcode == 0

        assert sorted(self._effects()) == sorted(f"job-{i}" for i in range(24))
        rows = db_client.read_records(
            "select status, attempt_count from worker_jobs where id = any(:ids)", {"ids": ids}
        )
        assert {(r["status"], r["attempt_count"]) for r in rows} == {("completed", 1)}

    def test_retry_and_idempotency_behavior_is_unchanged(self, monkeypatch):
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.fail", _fail)
        job_id = self._enqueue("retry-1", "test.fail")

        result = processor.process_one(timeout_seconds=10)
        assert result["outcome"] == "retrying"
        row = self._row(job_id)
        assert (row["status"], row["attempt_count"], row["last_error"], row["deferred"]) == (
            "pending", 1, "transient failure", True,
        )
        assert processor.process_one(timeout_seconds=10) is None  # backoff respected

        assert self._enqueue("retry-1", "test.fail") == job_id  # same key -> same row
        row_after = self._row(job_id)
        assert (row_after["status"], row_after["attempt_count"]) == ("pending", 1)
