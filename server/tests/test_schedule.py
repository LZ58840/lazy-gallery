import datetime

from lazy_gallery.db import backup_path
from lazy_gallery.jobs import Jobs
from lazy_gallery.schedule import Schedule

START = datetime.datetime(2026, 5, 1, 12, 0)


def test_startup_interval_and_manual(db, config, run_jobs):
    ran = []
    now = START

    def backup(job):
        ran.append("backup")
        config.backups.mkdir(exist_ok=True)
        backup_path(config.backups, now.date()).touch()

    jobs = Jobs(db)
    jobs.register("scan", lambda job: ran.append("scan"))
    jobs.register("backup", backup)
    schedule = Schedule(db, jobs, config)

    def at(moment):
        nonlocal now
        now = moment
        ran.clear()
        schedule.tick(now)
        run_jobs(jobs)
        return list(ran)

    assert at(START) == ["scan", "backup"]
    assert at(START + datetime.timedelta(minutes=59)) == []
    assert at(START + datetime.timedelta(minutes=60)) == ["scan"]
    assert at(START + datetime.timedelta(hours=11, minutes=59)) == ["scan"]
    assert at(START + datetime.timedelta(hours=13)) == ["scan", "backup"]
    assert at(START + datetime.timedelta(hours=14)) == ["scan"]
    # "Scan now" does not wait for the interval, and does not change it.
    with db.write() as connection:
        jobs.enqueue(connection, "scan", "scan")
    assert at(START + datetime.timedelta(hours=14, minutes=5)) == ["scan"]
    assert at(START + datetime.timedelta(hours=15)) == ["scan"]
    # The clock was set back.
    assert at(START - datetime.timedelta(days=30)) == ["scan", "backup"]


def test_failed_backup_is_tried_again_after_an_hour(db, config, run_jobs):
    calls = []

    def fail(job):
        calls.append(1)
        raise OSError("disk full")

    jobs = Jobs(db)
    jobs.register("backup", fail)
    schedule = Schedule(db, jobs, config)
    for minutes, expected in ((0, 3), (30, 3), (60, 6)):
        schedule.tick(START + datetime.timedelta(minutes=minutes))
        run_jobs(jobs)
        assert len(calls) == expected


def test_follow_up_scan(db, config, run_jobs):
    ran = []
    jobs = Jobs(db)
    jobs.register("scan", lambda job: ran.append(1))
    schedule = Schedule(db, jobs, config)
    schedule.tick(START)
    schedule.scan_soon(START)
    for seconds, scans in ((0, 1), (29, 1), (30, 2), (60, 2), (90, 2)):
        schedule.tick(START + datetime.timedelta(seconds=seconds))
        run_jobs(jobs)
        assert len(ran) == scans, seconds
    schedule.scan_soon(START + datetime.timedelta(seconds=90))
    schedule.tick(START)  # the clock was set back
    run_jobs(jobs)
    assert len(ran) == 3


def test_start_and_stop(db, config):
    schedule = Schedule(db, Jobs(db), config)
    schedule.start()
    schedule.scan_soon(datetime.datetime.now())
    schedule.stop()
