"""The job queue and its workers.

A module registers one function for a job kind of KINDS, in create_app() in app.py:

    jobs.register("thumb", make_thumb)

    def make_thumb(job: Job) -> None:
        item_id = job.payload["item_id"]
        for block in blocks:
            job.check()             # raises Cancelled; call it often. Let Cancelled pass through.
            job.progress(0.5)

A handler applies its own result to the database. When it returns, the job row is deleted.
When it raises, the job runs again, and stays "failed" with the message after MAX_ATTEMPTS.
An attempt that ends with the server also counts, unless the server was stopped in order.
Playback jobs and TryLater fail at the first error. To wait for a cancellation, for example while a child
process runs, use job.cancelled.wait(seconds) or job.cancelled.is_set().

To add or cancel a job, pass the connection of a write transaction. Both take effect after the commit:

    with db.write() as connection:
        jobs.cancel(connection, "scan")
        jobs.enqueue(connection, "scan", "scan")
        jobs.enqueue(connection, "thumb", f"thumb:{item_id}:{revision}", {"item_id": item_id}, URGENT)

A key has at most one active job. Adding it again returns that job and can only make it more
urgent. A cancelled key is free at once, although its handler can still be running.
A job of a kind without a handler waits until a later start has the handler.
"""

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .db import Database, utc_now

log = logging.getLogger(__name__)

URGENT = 5
MAX_ATTEMPTS = 3
STOP_SECONDS = 10
# To count a backlog of 100,000 items takes tens of milliseconds, and every open page asks for it.
LONG_BACKLOG = 1000
COUNT_SECONDS = 1

LANES = {"playback": 3, "media": 4, "disk": 1}  # number of workers

# kind: (lane, default priority). The lowest number runs first.
KINDS = {
    "remux": ("playback", 0),
    "hls": ("playback", 0),
    "display": ("media", 10),
    "probe": ("media", 15),
    "thumb": ("media", 20),
    "scan": ("disk", 1),
    "backup": ("disk", 20),
    "hash": ("disk", 30),
}


INTERRUPTED = "The server stopped in the middle of this job, more than once. It is not tried again."


def stopped_the_server(connection: sqlite3.Connection, key: str) -> bool:
    """Do not add this job again. Another revision of the item has another key."""
    row = connection.execute(
        "SELECT error FROM jobs WHERE state = 'failed' AND dedupe_key = ?", (key,)
    ).fetchone()
    return row is not None and row["error"] == INTERRUPTED


class TryLater(Exception):
    """There is no room now. The job fails without another attempt; whoever needs it adds it again."""


class Cancelled(Exception):
    """The job was cancelled, or the server is stopping."""


@dataclass(eq=False)
class Job:
    """What a handler receives."""

    id: int
    kind: str
    key: str
    payload: dict
    _db: Database = field(repr=False)
    cancelled: threading.Event = field(default_factory=threading.Event, repr=False)
    _saved_at: float = field(default_factory=time.monotonic, repr=False)

    def check(self) -> None:
        if self.cancelled.is_set():
            raise Cancelled

    def progress(self, fraction: float) -> None:
        """Saves the progress, from 0 to 1, at most once each second."""
        if time.monotonic() - self._saved_at >= 1:
            self._saved_at = time.monotonic()
            with self._db.write() as connection:
                connection.execute(
                    "UPDATE jobs SET progress = ? WHERE id = ? AND state = 'running'", (fraction, self.id)
                )


type Handler = Callable[[Job], None]


class Jobs:
    def __init__(self, db: Database):
        self._db = db
        self._handlers: dict[str, Handler] = {}
        self._running: dict[int, Job] = {}
        self._counts: tuple[float, dict[str, dict[str, int]]] = (float("-inf"), {})
        self._unfinished: set[int] = set()  # their end could not be saved
        self._stopping = threading.Event()
        self._threads: list[threading.Thread] = []
        # One event for each worker, so that a busy worker cannot take the signal of an idle one.
        self._wake: dict[str, list[threading.Event]] = {lane: [] for lane in LANES}

    def register(self, kind: str, handler: Handler) -> None:
        if kind not in KINDS or kind in self._handlers:
            raise ValueError(f"unknown or repeated job kind: {kind}")
        self._handlers[kind] = handler

    def enqueue(
        self,
        connection: sqlite3.Connection,
        kind: str,
        key: str,
        payload: dict | None = None,
        priority: int | None = None,
    ) -> int:
        """Adds a job, or makes the active job with this key more urgent. Returns the job id."""
        lane, default = KINDS[kind]
        row = connection.execute(
            """INSERT INTO jobs(kind, dedupe_key, priority, payload, state, created_at)
               VALUES (?, ?, ?, ?, 'queued', ?)
               ON CONFLICT(dedupe_key) WHERE state IN ('queued', 'running')
               DO UPDATE SET priority = min(priority, excluded.priority)
               RETURNING id""",
            (kind, key, default if priority is None else priority, json.dumps(payload or {}), utc_now()),
        ).fetchone()
        self._db.after_commit(lambda: self._wake_lane(lane))
        return row["id"]

    def cancel(self, connection: sqlite3.Connection, key: str) -> None:
        """Removes a queued job, or tells a running one to stop. Does nothing if there is none."""
        # The condition on state is the one of the index jobs_active_key.
        row = connection.execute(
            "SELECT id, state FROM jobs WHERE dedupe_key = ? AND state IN ('queued', 'running')", (key,)
        ).fetchone()
        if row and row["state"] == "queued":
            connection.execute("DELETE FROM jobs WHERE id = ?", (row["id"],))
        elif row:
            connection.execute("UPDATE jobs SET state = 'cancelled' WHERE id = ?", (row["id"],))
            if job := self._running.get(row["id"]):
                self._db.after_commit(job.cancelled.set)

    def counts(self, connection: sqlite3.Connection) -> dict[str, dict[str, int]]:
        """The number of jobs for each kind and state. With a long backlog, it can be a second old."""
        counted_at, counts = self._counts
        if time.monotonic() - counted_at < COUNT_SECONDS:
            return counts
        counts, total = {}, 0
        for kind, state, count in connection.execute(
            """SELECT kind, state, count(*) FROM jobs
               WHERE state IN ('queued', 'running', 'failed') GROUP BY kind, state"""
        ):
            counts.setdefault(kind, {"queued": 0, "running": 0, "failed": 0})[state] = count
            total += count
        if total >= LONG_BACKLOG:
            self._counts = time.monotonic(), counts
        return counts

    def start(self) -> None:
        """Repairs the queue after a stop or a crash, then starts the workers."""
        playback = [kind for kind, (lane, _) in KINDS.items() if lane == "playback"]
        with self._db.write() as connection:
            connection.execute("DELETE FROM jobs WHERE state = 'cancelled'")
            # Playback sessions do not survive a restart, so their jobs have no use.
            connection.execute(f"DELETE FROM jobs WHERE kind IN ({_marks(playback)})", playback)
            connection.execute(
                """UPDATE jobs SET state = 'failed', error = ?, finished_at = ?
                   WHERE state = 'running' AND attempts >= ?""",
                (INTERRUPTED, utc_now(), MAX_ATTEMPTS),
            )
            connection.execute(
                "UPDATE jobs SET state = 'queued', progress = NULL, started_at = NULL WHERE state = 'running'"
            )
        for lane, count in LANES.items():
            for number in range(count):
                wake = threading.Event()
                self._wake[lane].append(wake)
                thread = threading.Thread(
                    target=self._work, args=(lane, wake), name=f"{lane}-{number}", daemon=True
                )
                self._threads.append(thread)
                thread.start()

    def stop(self) -> None:
        """Stops the workers. The jobs that were running are queued again."""
        # In one transaction, so that a worker sees both or nothing.
        with self._db.write() as connection:
            self._stopping.set()
            connection.execute("UPDATE jobs SET attempts = attempts - 1 WHERE state = 'running'")
            running = list(self._running.values())
        for job in running:
            job.cancelled.set()
        for lane in LANES:
            self._wake_lane(lane)
        deadline = time.monotonic() + STOP_SECONDS
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
            if thread.is_alive():
                log.warning("%s did not stop in time. Its job starts again next time.", thread.name)

    def run_next(self, lane: str) -> bool:
        """Runs the next job of a lane in this thread. Returns False if there is none."""
        return self._run_one([kind for kind in self._handlers if KINDS[kind][0] == lane])

    def run_urgent_hash(self) -> bool:
        """Runs at most one hash job with priority 5, in this thread.

        A scan calls this between two batches, because it occupies the only worker of its lane.
        """
        return self._run_one(["hash"] if "hash" in self._handlers else [], URGENT)

    def _wake_lane(self, lane: str) -> None:
        for event in self._wake[lane]:
            event.set()

    def _work(self, lane: str, wake: threading.Event) -> None:
        while not self._stopping.is_set():
            wake.clear()
            try:
                if not self.run_next(lane):
                    wake.wait()
            except Exception:
                # For example a full disk. The worker must survive it.
                log.exception("The job queue has a problem. Trying again in 5 seconds.")
                self._stopping.wait(5)

    def _run_one(self, kinds: list[str], max_priority: int = 99) -> bool:
        job = self._claim(kinds, max_priority)
        if job is None:
            return False
        error = None
        try:
            self._handlers[job.kind](job)
        except Exception as raised:
            error = raised
        try:
            self._finish(job, error)
        except Exception:  # for example a full disk
            self._unfinished.add(job.id)
            raise
        finally:
            del self._running[job.id]
        return True

    def _claim(self, kinds: list[str], max_priority: int) -> Job | None:
        self._repair()
        while kinds:
            # One search for each kind, so that a backlog of another kind costs nothing.
            with self._db.read() as connection:
                first = [
                    connection.execute(
                        """SELECT priority, id FROM jobs WHERE state = 'queued' AND kind = ? AND priority <= ?
                           ORDER BY priority, id LIMIT 1""",
                        (kind, max_priority),
                    ).fetchone()
                    for kind in kinds
                ]
            found = min((tuple(row) for row in first if row), default=None)
            if found is None:
                return None
            with self._db.write() as connection:
                if self._stopping.is_set():
                    return None
                row = connection.execute(
                    """UPDATE jobs SET state = 'running', started_at = ?, attempts = attempts + 1
                       WHERE id = ? AND state = 'queued'
                       RETURNING kind, dedupe_key, payload""",
                    (utc_now(), found[1]),
                ).fetchone()
                if row:  # otherwise another worker was faster
                    job = Job(found[1], row["kind"], row["dedupe_key"], json.loads(row["payload"]), self._db)
                    self._running[job.id] = job
                    return job
        return None

    def _repair(self) -> None:
        """Queues the jobs again whose end could not be saved. Otherwise they would block their keys."""
        if not self._unfinished:
            return
        with self._db.write() as connection:
            # Another worker can have repaired and claimed one of them already.
            for job_id in self._unfinished - self._running.keys():
                connection.execute("DELETE FROM jobs WHERE id = ? AND state = 'cancelled'", (job_id,))
                connection.execute(
                    """UPDATE jobs SET state = 'queued', progress = NULL, started_at = NULL
                       WHERE id = ? AND state = 'running'""",
                    (job_id,),
                )
                self._db.after_commit(lambda job_id=job_id: self._unfinished.discard(job_id))
            self._db.after_commit(lambda: [self._wake_lane(lane) for lane in LANES])

    def _finish(self, job: Job, error: Exception | None) -> None:
        with self._db.write() as connection:
            # The claim has counted this attempt.
            row = connection.execute("SELECT state, attempts FROM jobs WHERE id = ?", (job.id,)).fetchone()
            if row["state"] == "cancelled":
                connection.execute("DELETE FROM jobs WHERE id = ?", (job.id,))
                return
            if error and self._stopping.is_set():  # the stop caused the error, so it does not count
                self._queue_again(connection, job)
                return
            final = isinstance(error, TryLater) or KINDS[job.kind][0] == "playback"
            if error and not final and row["attempts"] < MAX_ATTEMPTS:
                log.warning("Job %s failed, attempt %d: %s", job.key, row["attempts"], error)
                self._queue_again(connection, job)
                return
            # The new result replaces an earlier failure of the same job.
            connection.execute("DELETE FROM jobs WHERE state = 'failed' AND dedupe_key = ?", (job.key,))
            if error:
                log.error("Job %s failed", job.key, exc_info=error)
                connection.execute(
                    "UPDATE jobs SET state = 'failed', error = ?, finished_at = ? WHERE id = ?",
                    (str(error) or type(error).__name__, utc_now(), job.id),
                )
                if isinstance(error, TryLater):  # whoever needs the job finds this mark
                    connection.execute(
                        "UPDATE jobs SET payload = json_set(payload, '$.try_later', 1) WHERE id = ?",
                        (job.id,),
                    )
            else:
                connection.execute("DELETE FROM jobs WHERE id = ?", (job.id,))

    def _queue_again(self, connection: sqlite3.Connection, job: Job) -> None:
        connection.execute(
            "UPDATE jobs SET state = 'queued', progress = NULL, started_at = NULL WHERE id = ?",
            (job.id,),
        )
        self._db.after_commit(lambda: self._wake_lane(KINDS[job.kind][0]))


def _marks(values: list[str]) -> str:
    return ", ".join("?" * len(values))
