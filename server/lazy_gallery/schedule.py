"""Adds the scan at the start, at each interval and after an unsettled file, and the backups.

A backup is made when there are changes, at most once in an hour, and at least once each day.
"""

import datetime
import logging
import threading

from .config import Config
from .db import Database, needs_backup
from .jobs import Jobs

log = logging.getLogger(__name__)

HOUR = datetime.timedelta(hours=1)
FOLLOW_UP = datetime.timedelta(seconds=30)


class Schedule:
    def __init__(self, db: Database, jobs: Jobs, config: Config):
        self._db = db
        self._jobs = jobs
        self._backups = config.backups
        self._scan_interval = datetime.timedelta(minutes=config.scan_interval_minutes)
        self._last_scan: datetime.datetime | None = None
        self._last_backup: datetime.datetime | None = None
        self._follow_up_at: datetime.datetime | None = None
        self._stopping = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._work, name="schedule", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()
        self._thread.join()

    def scan_soon(self, now: datetime.datetime) -> None:
        """Adds one more scan in 30 seconds, because files were still being written."""
        self._follow_up_at = now + FOLLOW_UP
        self._wake.set()

    def tick(self, now: datetime.datetime) -> None:
        """Adds the jobs that are due. The first call adds a scan."""
        # A time further away than FOLLOW_UP means that the clock was set back.
        follow_up = self._follow_up_at
        follow_up_due = follow_up is not None and not now < follow_up <= now + FOLLOW_UP
        if follow_up_due or _due(self._last_scan, self._scan_interval, now):
            self._follow_up_at = None
            with self._db.write() as connection:
                self._jobs.enqueue(connection, "scan", "scan")
            self._last_scan = now
        # The hour also counts after a failure.
        if _due(self._last_backup, HOUR, now) and needs_backup(self._db, self._backups, now.date()):
            with self._db.write() as connection:
                self._jobs.enqueue(connection, "backup", "backup")
            self._last_backup = now

    def _work(self) -> None:
        # The wall clock also counts the time that the machine was asleep.
        while not self._stopping.is_set():
            try:
                self.tick(datetime.datetime.now())
            except Exception:
                log.exception("The schedule has a problem. Trying again in a minute.")
            self._wake.wait(60 if self._follow_up_at is None else FOLLOW_UP.total_seconds())
            self._wake.clear()  # before the check of _stopping, so that stop() is always seen


def _due(last: datetime.datetime | None, interval: datetime.timedelta, now: datetime.datetime) -> bool:
    # "now < last" means that the clock was set back.
    return last is None or now < last or now - last >= interval
