"""A cache of 20 MB with a grace of 8 MB, a clock and a free space that the test sets."""

import dataclasses
import shutil

import pytest

from lazy_gallery.config import MARKER
from lazy_gallery.errors import ApiError
from lazy_gallery.media import cache
from lazy_gallery.media.cache import MIN_FREE, Cache, entry_folder

MB = 10**6


class Small:
    """Writes the files of the entries, and checks after each step that the numbers fit the disk."""

    def __init__(self, db, config):
        self.db = db
        self.config = dataclasses.replace(config, cache_limit_gb=0.02, cache_grace_gb=0.008)
        self.now = 1_800_000_000.0
        self.disk = 100 * 10**9  # free with an empty cache
        self.restart()

    def restart(self):
        self.cache = Cache(self.db, self.config, clock=lambda: self.now, free_space=self.free)

    def free(self):
        return self.disk - self.on_disk()

    def on_disk(self):
        return sum(file.stat().st_size for file in self.config.cache.glob("entry-*/**/*") if file.is_file())

    def item(self):
        with self.db.write() as connection:
            return connection.execute(
                """INSERT INTO items(media_type, name, name_sort, taken_at, taken_from, created_at)
                   VALUES ('video', '', '', '', 'mtime', '')"""
            ).lastrowid

    def open(self, size, item=None, kind="hls", prepare=False):
        self.now += 1
        session = self.cache.open(item or self.item(), 1, kind, "p", int(size * MB), prepare=prepare)
        self.check()
        return session

    def write(self, session, size, name=None):
        """Writes like a conversion: a file in a run folder, counted, then moved to its place."""
        folder = entry_folder(self.config, session.entry_id)
        made = folder / "made"
        with made.open("wb") as file:
            file.truncate(int(size * MB))
        try:
            self.cache.grow(session.entry_id, int(size * MB))
        except ApiError:
            made.unlink()
            raise
        made.rename(folder / (name or f"{len(list(folder.iterdir()))}.ts"))
        self.check()

    def close(self, session):
        self.now += 1
        self.cache.close(session.token)
        self.check()

    def watched(self, size):
        """An entry that was converted and watched. Returns its id."""
        session = self.open(size)
        self.write(session, size)
        self.cache.complete(session.entry_id)
        self.close(session)
        return session.entry_id

    def rows(self):
        with self.db.read() as connection:
            return {row["id"]: row for row in connection.execute("SELECT * FROM cache_entries")}

    def in_use(self):
        return sum(max(row["bytes"], row["reserved_bytes"]) for row in self.rows().values()) / MB

    def check(self):
        assert self.on_disk() == sum(row["bytes"] for row in self.rows().values())
        assert self.in_use() <= 28
        assert self.free() >= MIN_FREE

    def refused(self, code, action, *arguments, **options):
        before = [tuple(row) for row in self.rows().values()]
        with pytest.raises(ApiError) as error:
            action(*arguments, **options)
        assert (error.value.status, error.value.code) == (507, code)
        assert [tuple(row) for row in self.rows().values()] == before
        self.check()


@pytest.fixture
def small(db, config):
    return Small(db, config)


def test_least_recently_watched_goes_first(small):
    first, second, third = (small.watched(6) for _ in range(3))
    again = small.open(6, item=small.rows()[first]["item_id"])  # a replay needs no space
    assert again.entry_id == first
    assert small.in_use() == 18
    small.close(again)
    small.open(6)
    assert second not in small.rows()
    assert {first, third} < set(small.rows())
    assert not entry_folder(small.config, second).exists()


def test_session_protects_its_entry_until_it_expires(small):
    paused = small.open(10)
    small.write(paused, 10)
    small.cache.complete(paused.entry_id)
    for _ in range(3):
        small.now += 299
        small.cache.touch(paused.token)
    small.open(10)
    small.refused("cache_full", small.open, 9)
    small.now += 301
    assert paused.token in small.cache.expired()
    with pytest.raises(ApiError) as error:
        small.cache.touch(paused.token)
    assert error.value.status == 404
    for token in small.cache.expired():
        small.cache.close(token)
    small.open(9)
    assert small.in_use() <= 20


def test_grace_and_return_under_the_limit(small):
    old = small.watched(5)
    playing = small.open(15)
    small.write(playing, 15)
    more = small.open(12)  # 27 of 28 MB
    assert old not in small.rows()
    small.write(more, 12)
    assert small.in_use() == 27
    small.close(playing)
    assert small.in_use() == 12
    small.close(more)
    assert list(small.rows()) == [more.entry_id]


def test_video_larger_than_the_limit_goes_after_it_was_watched(small):
    large = small.open(25)
    small.write(large, 25)
    small.cache.complete(large.entry_id)
    small.check()
    assert large.entry_id in small.rows()
    small.close(large)
    assert not small.rows()


def test_refusal_beyond_the_grace_removes_nothing(small):
    small.watched(5)
    small.open(10)
    small.refused("video_too_large", small.open, 29)
    small.refused("cache_full", small.open, 19)
    small.open(18)


def test_preparation_does_not_use_the_grace(small):
    small.watched(5)
    small.open(12)
    small.refused("cache_full", small.open, 9, prepare=True)
    small.refused("video_too_large", small.open, 21, prepare=True)
    assert len(small.rows()) == 2
    next_slide = small.open(8, prepare=True)
    small.write(next_slide, 8)
    small.refused("cache_full", small.write, next_slide, 1)
    small.cache.activate(next_slide.token)
    small.cache.activate(next_slide.token)
    small.write(next_slide, 1)
    assert small.in_use() == 21


def test_two_reservations_at_once(small):
    first, second = small.open(14), small.open(14)
    small.refused("cache_full", small.open, 1)
    small.write(first, 14)
    small.write(second, 14)


def test_written_bytes_are_not_counted_twice(small):
    session = small.open(10)
    for _ in range(5):
        small.write(session, 2)
        assert small.in_use() == 10
    small.write(session, 2)  # more than its reservation
    assert small.in_use() == 12
    small.refused("video_too_large", small.write, session, 17)


def test_two_sessions_of_one_entry(small):
    item = small.item()
    first, second = small.open(10, item), small.open(10, item)
    assert first.entry_id == second.entry_id
    assert small.in_use() == 10
    small.write(first, 4)
    small.close(first)
    assert small.in_use() == 10  # the reservation belongs to the entry, so a seek keeps it too
    small.close(second)
    assert small.in_use() == 4
    assert small.rows()[first.entry_id]["state"] == "partial"
    assert small.open(10, item).entry_id == first.entry_id
    assert small.in_use() == 10


def test_part_of_a_repackaged_file_is_not_kept(small):
    session = small.open(10, kind="remux")
    small.write(session, 4, "video.mp4")
    small.close(session)
    assert not small.rows()


def test_low_disk_space_before_a_conversion(small):
    old, new = small.watched(5), small.watched(5)
    small.disk = MIN_FREE + 11 * MB
    small.refused("disk_full", small.open, 12)
    small.open(5)  # fits below the limit, but not on the disk
    assert old not in small.rows()
    assert new in small.rows()
    small.refused("disk_full", small.open, 7)  # the rest of the other reservation counts
    small.open(6)
    assert new not in small.rows()


def test_low_disk_space_during_a_conversion(small):
    old = small.watched(5)
    running = small.open(10)
    small.write(running, 4)
    small.cache.check_disk()
    assert old in small.rows()
    small.disk = MIN_FREE + 5 * MB
    small.cache.check_disk()
    assert old not in small.rows()
    small.check()
    small.disk = MIN_FREE + 3 * MB
    with pytest.raises(ApiError) as error:
        small.cache.check_disk()
    assert error.value.code == "disk_full"
    assert small.on_disk() == 4 * MB  # what is finished stays playable


def test_delete_that_fails_is_tried_again(small, monkeypatch):
    real, failures = cache.shutil.rmtree, [PermissionError("open on Windows")]

    def rmtree(*arguments, **options):
        if failures:
            raise failures.pop()
        real(*arguments, **options)

    monkeypatch.setattr(cache.shutil, "rmtree", rmtree)
    old = small.watched(15)
    first = small.open(12)  # the old entry stays, so this uses the grace
    assert small.rows()[old]["state"] == "deleting"
    assert small.in_use() == 27
    small.open(1)
    assert old not in small.rows()
    assert small.in_use() == 13
    small.close(first)


def test_entry_of_old_content_waits_for_its_session(small):
    session = small.open(10)
    small.write(session, 4)
    with small.db.write() as connection:
        connection.execute("UPDATE cache_entries SET state = 'deleting'")
        connection.execute("UPDATE items SET revision = 2")
    small.cache.make_room(MB)
    small.write(session, 4)
    small.cache.complete(session.entry_id)
    assert small.rows()[session.entry_id]["state"] == "deleting"
    small.close(session)
    assert not small.rows()


def test_changed_item_is_refused(small):
    with pytest.raises(ApiError) as error:
        small.cache.open(small.item(), 2, "hls", "p", MB)
    assert error.value.code == "not_ready"
    assert not small.rows()


def test_deleted_folder_is_noticed(small):
    entry = small.watched(5)
    item = small.rows()[entry]["item_id"]
    shutil.rmtree(entry_folder(small.config, entry))
    session = small.open(5, item)
    assert small.rows()[session.entry_id]["state"] == "partial"
    assert small.in_use() == 5


def test_restart(small):
    done, transcode, remux = small.watched(3), small.open(5), small.open(5, kind="remux")
    small.write(transcode, 2)
    small.write(remux, 2)
    run = entry_folder(small.config, transcode.entry_id) / "run-7"
    run.mkdir()
    (run / "9.ts.tmp").write_bytes(b"partial")
    (small.config.cache / "entry-999").mkdir()
    for name in ("2023", "entry-x", "notes"):
        (small.config.cache / name).mkdir()
    for name in ("display-5-1.partial", "other.partial"):
        (small.config.cache / name).touch()
    with small.db.write() as connection:
        connection.execute("UPDATE cache_entries SET bytes = 0 WHERE id = ?", (transcode.entry_id,))
    for _ in range(2):
        small.restart()
        small.cache.clean()
        small.check()
        assert set(small.rows()) == {done, transcode.entry_id}
        assert small.in_use() == 5
    assert {path.name for path in small.config.cache.iterdir()} == {
        f"entry-{done}",
        f"entry-{transcode.entry_id}",
        "2023",
        "entry-x",
        "notes",
        "other.partial",
        MARKER,
    }
    assert not run.exists()


def test_close_that_fails_is_tried_again(small, monkeypatch):
    session = small.open(10)
    monkeypatch.setattr(small.db, "write", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        small.cache.close(session.token)
    monkeypatch.undo()
    small.close(session)
    assert small.in_use() == 0
