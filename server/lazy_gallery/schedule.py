"""Adds the scan at the start and then at each interval, and one backup each day."""

import datetime
import logging
import threading

from .config import Config
from .db import Database, backup_path
from .jobs import Jobs

log = logging.getLogger(__name__)

HOUR = datetime.timedelta(hours=1)


class Schedule:
    def __init__(self, db: Database, jobs: Jobs, config: Config):
        self._db = db
        self._jobs = jobs
        self._backups = config.backups
        self._scan_interval = datetime.timedelta(minutes=config.scan_interval_minutes)
        self._last_scan: datetime.datetime | None = None
        self._last_backup_check: datetime.datetime | None = None
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._work, name="schedule", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._thread.join()

    def tick(self, now: datetime.datetime) -> None:
        """Adds the jobs that are due. The first call adds a scan."""
        if _due(self._last_scan, self._scan_interval, now):
            with self._db.write() as connection:
                self._jobs.enqueue(connection, "scan", "scan")
            self._last_scan = now
        # A backup that fails is tried again after an hour.
        if _due(self._last_backup_check, HOUR, now):
            if not backup_path(self._backups, now.date()).exists():
                with self._db.write() as connection:
                    self._jobs.enqueue(connection, "backup", "backup")
            self._last_backup_check = now

    def _work(self) -> None:
        # The wall clock also counts the time that the machine was asleep.
        while not self._stopping.is_set():
            try:
                self.tick(datetime.datetime.now())
            except Exception:
                log.exception("The schedule has a problem. Trying again in a minute.")
            self._stopping.wait(60)


def _due(last: datetime.datetime | None, interval: datetime.timedelta, now: datetime.datetime) -> bool:
    # "now < last" means that the clock was set back.
    return last is None or now < last or now - last >= interval
