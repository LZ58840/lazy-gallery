import datetime
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from lazy_gallery.app import create_app
from lazy_gallery.config import MARKER, Config, claim_folder
from lazy_gallery.db import BACKUPS_KEPT, Database, make_backup, needs_backup

README = Path(__file__).parents[2] / "README.md"
DAY = datetime.date(2026, 5, 1)


def names(db):
    with db.read() as connection:
        return [
            [row["name"] for row in connection.execute(f"SELECT name FROM {table} ORDER BY id")]
            for table in ("tags", "albums")
        ]


def add(db, name):
    with db.write() as connection:
        connection.execute("INSERT INTO tags(name, name_key) VALUES (?, ?)", (name, name))
        connection.execute("INSERT INTO albums(name, kind, created_at) VALUES (?, 'manual', '')", (name,))
        db.content_changed()


def restore_steps(config):
    """The commands of the README, with the home of the test."""
    steps = re.search(r"<!-- restore -->\n```sh\n(.*?)```", README.read_text(), re.DOTALL)[1]
    steps = re.sub(r"^home=.*$", f"home='{config.home}'", steps, flags=re.MULTILINE)
    return re.sub(r"^day=.*$", f"day={DAY}", steps, flags=re.MULTILINE)


@pytest.mark.parametrize("linked", [True, False])
def test_restore_backup(config, tmp_path, linked):
    """Runs the restore commands of the README."""
    for folder in (config.backups, config.thumbs, config.cache):
        if linked:
            (tmp_path / "disk" / folder.name).mkdir(parents=True)
            folder.symlink_to(tmp_path / "disk" / folder.name)
        claim_folder(folder)
    db = Database(config.database)
    add(db, "old")
    make_backup(db, config.backups, DAY)
    add(db, "new")
    with db.write() as connection:
        connection.execute("DELETE FROM tags WHERE name = 'old'")
    # Leave a write-ahead log behind, as a crash does. The old log must not reach the restored database.
    log = config.home / "gallery.db-wal"
    left = log.read_bytes()
    assert left
    db.close()
    log.write_bytes(left)
    for file in (config.thumbs / "0/1-1.webp", config.cache / "entry-1/video.mp4"):
        file.parent.mkdir()
        file.touch()

    subprocess.run(["bash", "-c", restore_steps(config)], check=True)

    app = create_app(config)
    with TestClient(app):
        assert names(app.state.db) == [["old"], ["old"]]
    # The ids can get other contents, so no picture and no video of the old database is left.
    for folder in (config.thumbs, config.cache):
        assert [file.name for file in folder.iterdir()] == [MARKER]
        assert folder.is_symlink() == linked
    kept = Database(next(config.home.glob("before-restore*/gallery.db")))
    assert names(kept) == [["new"], ["old", "new"]]
    kept.close()


def test_restore_after_the_app_home_was_lost(config, tmp_path):
    """The steps of the README: one start with a new home, the copy into backups, then the commands."""
    db = Database(config.database)
    add(db, "old")
    make_backup(db, config.backups, DAY)
    db.close()
    disk = tmp_path / "disk"
    disk.mkdir()
    copy = shutil.copy(config.backups / f"gallery-{DAY}.db", disk)
    shutil.rmtree(config.home)

    new = Config(home=tmp_path / "new")
    new.home.mkdir()
    with TestClient(create_app(new)):
        pass
    shutil.copy(copy, new.backups)
    subprocess.run(["bash", "-c", restore_steps(new)], check=True)

    app = create_app(new)
    with TestClient(app):
        assert names(app.state.db) == [["old"], ["old"]]


def test_restore_of_a_day_without_a_copy_changes_nothing(config):
    db = Database(config.database)
    add(db, "a")
    db.close()
    before = sorted(config.home.rglob("*"))
    assert subprocess.run(["bash", "-c", restore_steps(config)]).returncode != 0
    assert sorted(config.home.rglob("*")) == before


def test_newest_copies_are_kept(db, config):
    claim_folder(config.backups)
    (config.backups / "backup.partial").write_text("left by a crash")
    for number in range(BACKUPS_KEPT + 3):
        make_backup(db, config.backups, DAY + datetime.timedelta(days=number))
    make_backup(db, config.backups, DAY + datetime.timedelta(days=number))
    files = sorted(file.name for file in config.backups.iterdir() if file.name != MARKER)
    assert files == [f"gallery-2026-05-{day:02}.db" for day in range(4, 11)]


def test_failed_backup_keeps_the_earlier_copy(db, config, monkeypatch):
    make_backup(db, config.backups, DAY)
    before = (config.backups / f"gallery-{DAY}.db").read_bytes()
    monkeypatch.setattr(db, "read", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        make_backup(db, config.backups, DAY)
    assert (config.backups / f"gallery-{DAY}.db").read_bytes() == before


def test_new_database_does_not_replace_the_copy_of_the_old_one(db, config):
    """The database was lost, and the user starts again with a new one on the same day."""
    add(db, "old")
    make_backup(db, config.backups, DAY)
    new = Database(config.home / "new.db")
    add(new, "new")
    make_backup(new, config.backups, DAY)
    assert not needs_backup(new, config.backups, DAY)
    make_backup(new, config.backups, DAY + datetime.timedelta(days=1))
    new.close()
    for day, expected in ((DAY, "old"), (DAY + datetime.timedelta(days=1), "new")):
        copy = Database(config.backups / f"gallery-{day}.db")
        assert names(copy) == [[expected], [expected]]
        copy.close()


def test_copy_without_a_library_number_is_replaced(db, config):
    """The copy was made before libraries had numbers."""
    add(db, "old")
    make_backup(db, config.backups, DAY)
    copy = sqlite3.connect(config.backups / f"gallery-{DAY}.db")
    copy.execute("PRAGMA application_id = 0")
    copy.close()
    add(db, "new")
    make_backup(db, config.backups, DAY)
    copy = Database(config.backups / f"gallery-{DAY}.db")
    assert names(copy) == [["old", "new"], ["old", "new"]]
    copy.close()


def test_changes_are_saved_when_the_server_stops(config):
    for tags in ([], ["a"], ["a", "b"]):
        app = create_app(config)
        with TestClient(app):
            for tag in tags[-1:]:
                add(app.state.db, tag)
        copies = list(config.backups.glob("*.db"))
        assert len(copies) == bool(tags)
        for path in copies:
            copy = Database(path)
            assert names(copy) == [tags, tags]
            copy.close()


def test_server_stops_when_the_last_backup_fails(config, caplog):
    app = create_app(config)
    with TestClient(app):
        (config.backups / MARKER).unlink()
        (config.backups / "photo.jpg").touch()
        add(app.state.db, "a")
    assert "did not make" in caplog.text


def test_copy_does_not_name_cache_files(db, config):
    with db.write() as connection:
        connection.execute(
            """INSERT INTO items(media_type, name, name_sort, taken_at, taken_from, created_at)
               VALUES ('photo', 'a', 'a', '', 'mtime', '')"""
        )
        connection.execute(
            """INSERT INTO cache_entries(item_id, revision, kind, profile, state, bytes, reserved_bytes,
               last_watched_at) VALUES (1, 1, 'display', '', 'complete', 1, 0, '')"""
        )
    make_backup(db, config.backups, DAY)
    copy = Database(config.backups / f"gallery-{DAY}.db")
    with copy.read() as connection:
        assert connection.execute("SELECT count(*) FROM items").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM cache_entries").fetchone()[0] == 0
    copy.close()
