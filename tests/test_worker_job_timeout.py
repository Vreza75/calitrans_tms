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
from datetime import datetime, timedelta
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


def _reclaimed_and_reclaimed_meanwhile(payload):
    """While this attempt runs, its claim is lost: an operator reclaims it
    (or, for "retry", fails and requeues it) and a newer worker claims the
    row. This attempt then reports success - which must not land."""
    with db_client.transaction() as conn:
        if payload["path"] == "reclaim":
            worker_job_repo.reclaim_stuck_processing(conn, older_than=timedelta(0), max_attempts=processor.MAX_ATTEMPTS)
        else:
            conn.execute(text("update worker_jobs set status = 'failed', claimed_at = null where status = 'processing'"))
            worker_job_repo.retry_job(conn, payload["job_id"], reset_attempts=True, max_attempts=processor.MAX_ATTEMPTS)
    with db_client.transaction() as conn:
        newer = worker_job_repo.claim_next_job(conn, max_attempts=processor.MAX_ATTEMPTS)
    Path(payload["newer_claim"]).write_text(f"{newer['id']}|{newer['claimed_at'].isoformat()}|{newer['attempt_count']}")
    return True, ""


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


def _gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while _alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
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


def _grandchild_then(payload):
    """Start a descendant that writes a marker later, then end as the
    scenario says. The descendant must never write."""
    code = f"import time, pathlib; time.sleep({payload['delay']}); pathlib.Path({payload['marker']!r}).write_text('late')"
    child = subprocess.Popen([sys.executable, "-c", code])
    Path(payload["pid_file"]).write_text(str(child.pid))
    if payload["then"] == "raise":
        raise RuntimeError("handler failed after starting a descendant")
    if payload["then"] == "hang":
        time.sleep(3600)
    if payload["then"] == "detach":
        # Double fork: the descendant's parent exits at once, so it is
        # re-parented away from the job, but stays in the job's group.
        if os.fork() == 0:
            subprocess.Popen([sys.executable, "-c", code.replace(".write_text('late')", ".with_suffix('.2').write_text('late')")])
            os._exit(0)
    return True, ""


@POSIX_ONLY
@pytest.mark.parametrize("then, timeout", [("return", 10), ("raise", 10), ("detach", 10), ("hang", 0.5)])
def test_no_descendant_survives_the_job(tmp_path, then, timeout):
    """P2-02: whether the handler returns, raises, detaches a grandchild
    or times out - and whether or not the handler process has already
    exited - every descendant is gone when _run_handler returns."""
    marker, pid_file = tmp_path / "late.txt", tmp_path / "descendant.pid"
    payload = {"delay": 1.5, "marker": str(marker), "pid_file": str(pid_file), "then": then}
    processor._run_handler(_grandchild_then, payload, timeout)
    # SIGKILL is already sent when _run_handler returns; delivery is
    # asynchronous, so allow the kernel a moment to finish it.
    assert _gone_within(int(pid_file.read_text()), 1.0)
    time.sleep(2.5)
    assert not marker.exists()
    assert not marker.with_suffix(".2").exists()
    assert not [c for c in multiprocessing.active_children() if c.is_alive()]


def _report_pid_start_grandchild_then_hang(payload):
    Path(payload["pid_file"]).write_text(str(os.getpid()))
    return _grandchild_then({**payload, "pid_file": payload["pid_file"] + ".descendant", "then": "hang"})


def _worker_running_one_job(payload) -> None:
    processor._run_handler(_report_pid_start_grandchild_then_hang, payload, 60)


@POSIX_ONLY
def test_killed_worker_leaves_no_job_process_or_descendant_behind(tmp_path):
    """P2-02 parent termination: kill -9 the worker mid-job (limit 60s);
    the supervisor notices at once and kills the handler and its
    descendants - nothing waits for the limit."""
    pid_file, marker = tmp_path / "handler.pid", tmp_path / "late.txt"
    payload = {"pid_file": str(pid_file), "marker": str(marker), "delay": 1.5}
    worker = multiprocessing.get_context("fork").Process(target=_worker_running_one_job, args=(payload,))
    worker.start()
    descendant_file = Path(str(pid_file) + ".descendant")
    deadline = time.monotonic() + 10
    while not descendant_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    handler_pid, descendant_pid = int(pid_file.read_text()), int(descendant_file.read_text())
    os.kill(worker.pid, signal.SIGKILL)
    worker.join(5)
    assert _gone_within(handler_pid, 1.0)
    assert _gone_within(descendant_pid, 1.0)
    time.sleep(2)
    assert not marker.exists()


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
    # Everything else (setup, install, enqueue, outbox, realtime) measured
    # at most ~50s together over the last 13 successful runs; reserve 4 min.
    assert (job_limit - step_limit) * 60 >= 240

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

        with db_client.transaction() as conn:  # controlled recovery: explicit reset at the limit
            assert not worker_job_repo.retry_job(conn, job_id, max_attempts=processor.MAX_ATTEMPTS)
            assert worker_job_repo.retry_job(conn, job_id, reset_attempts=True, max_attempts=processor.MAX_ATTEMPTS)
        row = self._row(job_id)
        assert (row["status"], row["attempt_count"]) == ("pending", 0)
        assert row["last_error"].startswith("Requeued by operator (attempts reset); previous error: ")

    def test_interrupted_job_keeps_its_attempt_count_and_stops_at_the_limit(self):
        job_id = self._enqueue("interrupted-1", "test.any")
        for expected_attempt in range(1, processor.MAX_ATTEMPTS + 1):
            with db_client.transaction() as conn:
                claimed = worker_job_repo.claim_next_job(conn, max_attempts=processor.MAX_ATTEMPTS)
            assert (claimed["id"], claimed["attempt_count"]) == (job_id, expected_attempt)
            # The worker is killed here: no result is ever recorded.
            db_client.execute("update worker_jobs set claimed_at = now() - interval '1 hour' where id = :id", {"id": job_id})
            with db_client.transaction() as conn:
                recovered = worker_job_repo.reclaim_stuck_processing(
                    conn, older_than=processor.RECLAIM_STALE_AFTER, max_attempts=processor.MAX_ATTEMPTS
                )
            assert [r["id"] for r in recovered] == [job_id]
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
            ) == []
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

    # --- P2-01: claim ownership -------------------------------------------

    def test_stale_claim_cannot_complete_retry_or_fail_a_newer_claim(self):
        job_id = self._enqueue("fence-1", "test.any")
        with db_client.transaction() as conn:
            stale = worker_job_repo.claim_next_job(conn, max_attempts=processor.MAX_ATTEMPTS)
        db_client.execute("update worker_jobs set claimed_at = now() - interval '1 hour' where id = :id", {"id": job_id})
        with db_client.transaction() as conn:
            worker_job_repo.reclaim_stuck_processing(conn, older_than=processor.RECLAIM_STALE_AFTER)
        with db_client.transaction() as conn:
            newer = worker_job_repo.claim_next_job(conn, max_attempts=processor.MAX_ATTEMPTS)
        assert newer["id"] == job_id

        stale_token = {"claimed_at": stale["claimed_at"], "attempt_count": stale["attempt_count"]}
        with db_client.transaction() as conn:
            assert not worker_job_repo.mark_completed(conn, job_id, **stale_token)
            assert not worker_job_repo.mark_retry(conn, job_id, **stale_token, error="stale", delay=timedelta(0))
            assert not worker_job_repo.mark_failed(conn, job_id, **stale_token, error="stale")
        row = self._row(job_id)
        assert (row["status"], row["attempt_count"], row["last_error"]) == (
            "processing", 2, worker_job_repo.INTERRUPTED_ERROR,
        )

        newer_token = {"claimed_at": newer["claimed_at"], "attempt_count": newer["attempt_count"]}
        with db_client.transaction() as conn:
            assert worker_job_repo.mark_completed(conn, job_id, **newer_token)
            assert not worker_job_repo.mark_completed(conn, job_id, **newer_token)  # already resolved
        assert self._row(job_id)["status"] == "completed"

    @pytest.mark.parametrize("path", ["reclaim", "retry"])
    def test_worker_whose_claim_was_taken_records_nothing(self, monkeypatch, tmp_path, path):
        """The exact race through the real processor: the attempt's claim is
        reclaimed (or failed and retried by an operator) and claimed by a
        newer worker while the attempt runs; the attempt's success must
        not overwrite the newer claim."""
        monkeypatch.setitem(processor.JOB_HANDLERS, "test.race", _reclaimed_and_reclaimed_meanwhile)
        newer_claim = tmp_path / "newer"
        job_id = self._enqueue("race-1", "test.race", {"path": path, "newer_claim": str(newer_claim)})
        db_client.execute(
            "update worker_jobs set payload = payload || jsonb_build_object('job_id', id) where id = :id", {"id": job_id}
        )

        result = processor.process_one(timeout_seconds=30)
        assert result["outcome"] == "superseded"

        newer_id, newer_claimed_at, newer_attempt = newer_claim.read_text().split("|")
        row = db_client.read_records(
            "select status, claimed_at, attempt_count, completed_at from worker_jobs where id = :id", {"id": job_id}
        )[0]
        assert int(newer_id) == job_id
        assert row["status"] == "processing"  # still the newer claim's
        assert row["claimed_at"] == datetime.fromisoformat(newer_claimed_at)
        assert row["attempt_count"] == int(newer_attempt)
        assert row["completed_at"] is None

    # --- P2-03: attempt limit at claim ----------------------------------------

    def test_pending_row_at_the_limit_is_never_claimed_and_is_failed_visibly(self):
        exhausted = self._enqueue("limit-1", "test.any")
        behind = self._enqueue("limit-2", "test.any")
        db_client.execute(
            "update worker_jobs set attempt_count = :n where id = :id", {"n": processor.MAX_ATTEMPTS, "id": exhausted}
        )
        with db_client.transaction() as conn:
            claimed = worker_job_repo.claim_next_job(conn, max_attempts=processor.MAX_ATTEMPTS)
        assert claimed["id"] == behind  # the exhausted row was skipped
        assert self._row(exhausted)["attempt_count"] == processor.MAX_ATTEMPTS  # no attempt started

        failed = processor.recover_jobs()
        assert [(r["id"], r["outcome"]) for r in failed] == [(exhausted, "failed")]
        row = self._row(exhausted)
        assert (row["status"], row["attempt_count"], row["last_error"]) == (
            "failed", processor.MAX_ATTEMPTS, worker_job_repo.EXHAUSTED_PENDING_ERROR,
        )

    def test_retry_all_requeues_only_jobs_with_attempts_left_unless_reset(self):
        spent = self._enqueue("retry-all-spent", "test.any")
        left = self._enqueue("retry-all-left", "test.any")
        db_client.execute("update worker_jobs set status = 'failed', attempt_count = :n where id = :id",
                          {"n": processor.MAX_ATTEMPTS, "id": spent})
        db_client.execute("update worker_jobs set status = 'failed', attempt_count = 2 where id = :id", {"id": left})
        with db_client.transaction() as conn:
            assert worker_job_repo.retry_all_failed(conn, max_attempts=processor.MAX_ATTEMPTS) == 1
        assert (self._row(spent)["status"], self._row(left)["status"]) == ("failed", "pending")
        with db_client.transaction() as conn:
            assert worker_job_repo.retry_all_failed(conn, reset_attempts=True, max_attempts=processor.MAX_ATTEMPTS) == 1
        assert (self._row(spent)["status"], self._row(spent)["attempt_count"]) == ("pending", 0)

    @pytest.mark.parametrize("operator_reclaim", [False, True])
    def test_cli_exits_non_zero_when_recovery_fails_a_job(self, monkeypatch, capsys, operator_reclaim):
        import scripts.process_worker_jobs as cli

        job_id = self._enqueue("cli-recovery-1", "test.any")
        db_client.execute(
            "update worker_jobs set status = 'processing', attempt_count = :n, claimed_at = now() - interval '1 hour' "
            "where id = :id",
            {"n": processor.MAX_ATTEMPTS, "id": job_id},
        )
        argv = ["process_worker_jobs.py", "process", "--job-timeout-seconds", "5"]
        if operator_reclaim:
            argv += ["--reclaim-stuck-minutes", "30"]
        monkeypatch.setattr(sys, "argv", argv)
        assert cli.main() == 1
        out = capsys.readouterr().out
        assert f"id={job_id} job_type=test.any outcome=failed" in out
        assert "1 terminally failed" in out
        assert self._row(job_id)["status"] == "failed"
