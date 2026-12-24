import datetime

import pytest

from lazy_gallery.db import Database, make_backup
from lazy_gallery.jobs import Jobs
from lazy_gallery.schedule import Schedule

START = datetime.datetime(2026, 5, 1, 12, 0)


def add_tag(db, name):
    with db.write() as connection:
        connection.execute("INSERT INTO tags(name, name_key) VALUES (?1, ?1)", (name,))
        db.content_changed()


@pytest.fixture
def at(db, config, run_jobs):
    """at(moment) runs the schedule and its jobs at a time, and returns the names of the jobs."""
    ran = []
    now = START

    def backup(job):
        ran.append("backup")
        make_backup(db, config.backups, now.date())

    jobs = Jobs(db)
    jobs.register("scan", lambda job: ran.append("scan"))
    jobs.register("backup", backup)
    schedule = Schedule(db, jobs, config)

    def run(moment, manual=False):
        nonlocal now
        now = moment
        ran.clear()
        if manual:
            with db.write() as connection:
                jobs.enqueue(connection, "scan", "scan")
        schedule.tick(now)
        run_jobs(jobs)
        return list(ran)

    return run


def test_startup_interval_and_manual(db, at):
    add_tag(db, "a")
    assert at(START) == ["scan", "backup"]
    assert at(START + datetime.timedelta(minutes=59)) == []
    assert at(START + datetime.timedelta(minutes=60)) == ["scan"]
    assert at(START + datetime.timedelta(hours=11, minutes=59)) == ["scan"]
    assert at(START + datetime.timedelta(hours=13)) == ["scan", "backup"]
    assert at(START + datetime.timedelta(hours=14)) == ["scan"]
    # "Scan now" does not wait for the interval, and does not change it.
    assert at(START + datetime.timedelta(hours=14, minutes=5), manual=True) == ["scan"]
    assert at(START + datetime.timedelta(hours=15)) == ["scan"]
    # The clock was set back.
    assert at(START - datetime.timedelta(days=30)) == ["scan", "backup"]


def test_backup_follows_the_changes_of_the_day(db, config, at):
    def minute(number):
        return "backup" in at(START + datetime.timedelta(minutes=number))

    assert not minute(0)  # nothing to save
    assert not list(config.home.glob("backups/*.db"))
    add_tag(db, "first")
    assert minute(1)
    assert not minute(2)
    add_tag(db, "second")
    assert not minute(60)
    assert minute(61)
    assert not minute(200)
    [copy] = config.backups.glob("*.db")
    saved = Database(copy)
    with saved.read() as connection:
        assert connection.execute("SELECT count(*) FROM tags").fetchone()[0] == 2
    saved.close()
    with db.write() as connection:
        connection.execute("DELETE FROM tags")
        db.content_changed()
    before = copy.read_bytes()
    assert not minute(300)
    assert not minute(24 * 60)  # the next day
    assert [file.read_bytes() for file in config.backups.glob("*.db")] == [before]


def test_failed_backup_is_tried_again_after_an_hour(db, config, run_jobs):
    calls = []

    def fail(job):
        calls.append(1)
        raise OSError("disk full")

    jobs = Jobs(db)
    jobs.register("backup", fail)
    schedule = Schedule(db, jobs, config)
    add_tag(db, "a")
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
