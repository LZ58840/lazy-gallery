import sqlite3
import threading
import time

import pytest

from lazy_gallery.jobs import INTERRUPTED, MAX_ATTEMPTS, URGENT, Jobs, TryLater


@pytest.fixture
def jobs(db):
    jobs = Jobs(db)
    yield jobs
    jobs.stop()


def add(db, jobs, kind, key=None, **options):
    with db.write() as connection:
        return jobs.enqueue(connection, kind, key or kind, **options)


def rows(db):
    with db.read() as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM jobs ORDER BY id")]


def wait_until(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "this took too long"
        time.sleep(0.005)


def test_lowest_priority_number_first_then_oldest(db, jobs, run_jobs):
    order = []
    for kind in ("scan", "backup", "hash"):
        jobs.register(kind, lambda job: order.append(job.key))
    add(db, jobs, "hash", "hash:1")
    add(db, jobs, "hash", "hash:2")
    add(db, jobs, "backup")
    add(db, jobs, "hash", "hash:3", priority=URGENT)
    add(db, jobs, "scan")
    run_jobs(jobs)
    assert order == ["scan", "hash:3", "backup", "hash:1", "hash:2"]
    assert rows(db) == []


def test_same_key_is_one_job_and_can_become_more_urgent(db, jobs):
    first = add(db, jobs, "thumb", "thumb:1:1", payload={"item_id": 1})
    assert add(db, jobs, "thumb", "thumb:1:1", priority=URGENT) == first
    assert add(db, jobs, "thumb", "thumb:1:1") == first
    [row] = rows(db)
    assert (row["priority"], row["payload"]) == (URGENT, '{"item_id": 1}')


def test_job_fails_after_three_attempts(db, jobs, run_jobs):
    calls = []

    def fail(job):
        calls.append(job.payload)
        raise ValueError("bad file")

    jobs.register("hash", fail)
    add(db, jobs, "hash", payload={"item_id": 7})
    run_jobs(jobs)
    assert calls == [{"item_id": 7}] * MAX_ATTEMPTS
    [row] = rows(db)
    assert (row["state"], row["error"], row["attempts"]) == ("failed", "bad file", 3)

    # A new job with the same key replaces the old failure.
    add(db, jobs, "hash")
    run_jobs(jobs)
    assert [row["state"] for row in rows(db)] == ["failed"]


def test_playback_job_fails_at_first_error(db, jobs, run_jobs):
    calls = []

    def fail(job):
        calls.append(1)
        raise ValueError

    jobs.register("remux", fail)
    add(db, jobs, "remux")
    run_jobs(jobs)
    assert len(calls) == 1
    [row] = rows(db)
    assert (row["state"], row["error"]) == ("failed", "ValueError")


def test_cancel_and_queue_again_in_one_transaction(db, jobs):
    started, stopped, second = threading.Event(), threading.Event(), threading.Event()

    def scan(job):
        if started.is_set():
            second.set()
            return
        started.set()
        assert job.cancelled.wait(10)
        stopped.set()
        job.check()

    jobs.register("scan", scan)
    jobs.start()
    first = add(db, jobs, "scan")
    assert started.wait(10)
    with db.write() as connection:
        jobs.cancel(connection, "scan")
        assert jobs.enqueue(connection, "scan", "scan") != first
        assert not stopped.wait(0.1)  # not before the commit
    assert second.wait(10)
    wait_until(lambda: rows(db) == [])


def test_cancel_that_is_rolled_back_does_nothing(db, jobs):
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def scan(job):
        started.set()
        release.wait(10)
        job.check()
        finished.set()

    jobs.register("scan", scan)
    jobs.start()
    add(db, jobs, "scan")
    assert started.wait(10)
    with pytest.raises(ZeroDivisionError), db.write() as connection:
        jobs.cancel(connection, "scan")
        1 / 0  # noqa: B018
    release.set()
    assert finished.wait(10)


def test_cancel_queued_job(db, jobs):
    add(db, jobs, "scan")
    with db.write() as connection:
        jobs.cancel(connection, "scan")
        jobs.cancel(connection, "no such key")
    assert rows(db) == []


def test_start_repairs_the_queue(db, jobs):
    for kind in ("hash", "remux", "hls", "scan"):
        add(db, jobs, kind)
    with db.write() as connection:
        connection.execute("UPDATE jobs SET state = 'running', progress = 0.5 WHERE kind <> 'scan'")
        connection.execute("UPDATE jobs SET state = 'cancelled' WHERE kind = 'scan'")
    jobs.start()  # without handlers, nothing runs
    [row] = rows(db)
    assert (row["kind"], row["state"], row["progress"], row["attempts"]) == ("hash", "queued", None, 0)


def test_stop_queues_the_running_job_again(db):
    jobs = Jobs(db)
    started = threading.Event()

    def hash_file(job):
        started.set()
        job.cancelled.wait(10)
        raise OSError("the child process was stopped")

    jobs.register("hash", hash_file)
    jobs.start()
    add(db, jobs, "hash")
    assert started.wait(10)
    jobs.stop()
    [row] = rows(db)
    assert (row["state"], row["attempts"], row["error"]) == ("queued", 0, None)
    assert not jobs.run_next("disk")


def test_stop_does_not_count_for_a_job_that_goes_on(db, monkeypatch):
    monkeypatch.setattr("lazy_gallery.jobs.STOP_SECONDS", 0.05)
    jobs = Jobs(db)
    started, release = threading.Event(), threading.Event()

    def hash_file(job):
        started.set()
        release.wait(10)

    jobs.register("hash", hash_file)
    jobs.start()
    add(db, jobs, "hash")
    assert started.wait(10)
    jobs.stop()
    [row] = rows(db)
    assert (row["state"], row["attempts"]) == ("running", 0)
    release.set()
    wait_until(lambda: rows(db) == [])


def test_job_that_kills_the_server_is_not_tried_forever(db):
    def start():
        jobs = Jobs(db)
        jobs.start()  # without handlers, nothing runs
        jobs.stop()

    add(db, Jobs(db), "hash")
    for attempt in range(1, MAX_ATTEMPTS + 1):
        start()
        assert Jobs(db)._claim(["hash"], 99)  # and then the process ends
        assert rows(db)[0]["attempts"] == attempt
    start()
    [row] = rows(db)
    assert (row["state"], row["error"]) == ("failed", INTERRUPTED)
    assert row["finished_at"]


def test_job_runs_again_when_its_end_could_not_be_saved(db, jobs, monkeypatch):
    ran = []
    jobs.register("scan", lambda job: ran.append(job.id))
    first = add(db, jobs, "scan")
    finish, problems = jobs._finish, [sqlite3.OperationalError("database or disk is full")]

    def finish_with_problems(*arguments):
        if problems:
            raise problems.pop()
        finish(*arguments)

    monkeypatch.setattr(jobs, "_finish", finish_with_problems)
    with pytest.raises(sqlite3.OperationalError):
        jobs.run_next("disk")
    assert add(db, jobs, "scan") == first
    assert jobs.run_next("disk")
    assert ran == [first, first]
    assert rows(db) == []


def test_cancelled_job_goes_away_when_its_end_could_not_be_saved(db, jobs, monkeypatch):
    def scan(job):
        with db.write() as connection:
            jobs.cancel(connection, "scan")

    jobs.register("scan", scan)
    add(db, jobs, "scan")
    monkeypatch.setattr(jobs, "_finish", lambda job, error: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        jobs.run_next("disk")
    assert not jobs.run_next("disk")
    assert rows(db) == []


def test_no_second_attempt_when_there_is_no_room(db, jobs, run_jobs):
    calls = []

    def display(job):
        calls.append(1)
        raise TryLater("The disk is full.")

    jobs.register("display", display)
    add(db, jobs, "display")
    run_jobs(jobs)
    [row] = rows(db)
    assert (len(calls), row["state"], row["error"], row["attempts"]) == (1, "failed", "The disk is full.", 1)


def test_failed_job_is_found_with_an_index(db):
    for sql in ("SELECT 1 FROM", "DELETE FROM"):
        with db.write() as connection:
            [plan] = connection.execute(
                f"EXPLAIN QUERY PLAN {sql} jobs WHERE state = 'failed' AND dedupe_key = 'thumb:1:1'"
            ).fetchall()
        assert "jobs_failed_key" in plan["detail"]


def test_lanes_have_their_own_workers(db, jobs):
    """A lane with a full backlog does not delay another lane, and uses all its workers."""
    release = threading.Event()
    media = threading.Semaphore(0)
    playback = threading.Event()

    def thumb(job):
        media.release()
        release.wait(10)

    jobs.register("thumb", thumb)
    jobs.register("remux", lambda job: playback.set())
    jobs.start()
    with db.write() as connection:
        for number in range(20):
            jobs.enqueue(connection, "thumb", f"thumb:{number}")
    for _ in range(4):
        assert media.acquire(timeout=10)
    assert not media.acquire(timeout=0.05)
    add(db, jobs, "remux")
    assert playback.wait(10)
    release.set()


def test_worker_survives_a_problem_in_the_queue(db, jobs, monkeypatch):
    done = threading.Event()
    jobs.register("hash", lambda job: done.set())
    monkeypatch.setattr(jobs._stopping, "wait", lambda seconds: time.sleep(0.01))
    claim, problems = jobs._claim, [OSError("disk full"), OSError("disk full")]

    def claim_with_problems(*arguments):
        if problems:
            raise problems.pop()
        return claim(*arguments)

    monkeypatch.setattr(jobs, "_claim", claim_with_problems)
    jobs.start()
    add(db, jobs, "hash")
    assert done.wait(10)


def test_progress(db, jobs, run_jobs, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    seen = []

    def scan(job):
        job._saved_at = 0.0
        for second, fraction in ((0.5, 0.1), (1.5, 0.2), (1.6, 0.3), (3, 0.4)):
            clock[0] = second
            job.progress(fraction)
            seen.append(rows(db)[0]["progress"])

    jobs.register("scan", scan)
    add(db, jobs, "scan")
    run_jobs(jobs)
    assert seen == [None, 0.2, 0.2, 0.4]


def test_scan_now_not_delayed_by_bulk_tag(db, jobs):
    """10,000 urgent hashes: only the running one ends before the scan, and one runs between batches."""
    order = []
    first_hash, release, scanned = threading.Event(), threading.Event(), threading.Event()

    def hash_file(job):
        order.append("hash")
        first_hash.set()
        release.wait(10)

    def scan(job):
        for _ in range(3):
            order.append("batch")
            jobs.run_urgent_hash()
        order.append("end")
        scanned.set()

    jobs.register("hash", hash_file)
    jobs.register("scan", scan)
    jobs.start()
    for start in range(0, 10_000, 500):
        with db.write() as connection:
            for number in range(start, start + 500):
                jobs.enqueue(connection, "hash", f"hash:{number}:1", priority=URGENT)
    assert first_hash.wait(10)
    add(db, jobs, "scan")
    release.set()
    assert scanned.wait(10)
    assert order[: order.index("end")] == ["hash", "batch", "hash", "batch", "hash", "batch", "hash"]


def test_only_urgent_hashes_run_inside_a_scan(db, jobs):
    jobs.register("hash", lambda job: None)
    add(db, jobs, "hash", priority=25)
    assert not jobs.run_urgent_hash()
    add(db, jobs, "hash", priority=URGENT)
    assert jobs.run_urgent_hash()
