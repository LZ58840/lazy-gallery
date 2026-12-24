import dataclasses
import gc
import shutil
import sqlite3
import threading
import tomllib
from pathlib import Path

import pytest

from lazy_gallery import db as db_module
from lazy_gallery.config import Config, ConfigError, load_config
from lazy_gallery.db import Database

ITEM = """INSERT INTO items(media_type, name, name_sort, taken_at, taken_from, created_at)
          VALUES ('photo', 'a', 'a', '', 'mtime', '')"""
FOLDER = "INSERT INTO folders(name, name_key, path, state) VALUES ('f', 'f', '/f', 'ok')"
FILE = "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns) VALUES (?, ?, 'a', 1, 1)"
ALBUM = "INSERT INTO albums(name, kind, created_at) VALUES ('a', 'manual', '')"
ENTRY = """INSERT INTO cache_entries(
             item_id, revision, kind, profile, state, bytes, reserved_bytes, last_watched_at)
           VALUES (?, 1, 'hls', '', 'partial', 0, 0, '')"""


def count(db, table):
    with db.read() as connection:
        return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_settings_of_both_connections(db):
    with db.write() as writer, db.read() as reader:
        for connection in (writer, reader):
            assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2
            assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
            assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute(FOLDER)


def test_error_rolls_back_and_drops_callbacks(db):
    called = []
    with pytest.raises(ZeroDivisionError), db.write() as connection:
        connection.execute(FOLDER)
        db.after_commit(lambda: called.append("rolled back"))
        1 / 0  # noqa: B018
    assert count(db, "folders") == 0
    with db.write() as connection:
        connection.execute(FOLDER)
        db.after_commit(lambda: called.append(count(db, "folders")))
        assert called == []
    assert called == [1]


def test_nested_write_fails_without_a_partial_change(db):
    with pytest.raises(sqlite3.OperationalError), db.write() as connection:
        connection.execute(FOLDER)
        with db.write():
            pass
    assert count(db, "folders") == 0


def test_writers_wait_for_each_other(db):
    def add():
        for _ in range(20):
            with db.write() as connection:
                number = connection.execute("SELECT count(*) FROM folders").fetchone()[0]
                connection.execute(
                    "INSERT INTO folders(name, name_key, path, state) VALUES ('', ?, '', 'ok')",
                    (str(number),),
                )

    threads = [threading.Thread(target=add) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert count(db, "folders") == 80


def test_read_keeps_one_view_during_a_write(db):
    with db.read() as connection:
        before = connection.execute("SELECT count(*) FROM folders").fetchone()[0]
        with db.write() as writer:
            writer.execute(FOLDER)
        assert connection.execute("SELECT count(*) FROM folders").fetchone()[0] == before
    assert count(db, "folders") == before + 1


def test_connection_closes_with_its_thread(db):
    count(db, "folders")
    thread = threading.Thread(target=count, args=(db, "folders"))
    thread.start()
    thread.join()
    del thread
    gc.collect()
    assert len(db._readers) == 1


def test_deleted_ids_are_not_reused(db):
    with db.write() as connection:
        folder = connection.execute(FOLDER).lastrowid
        item = connection.execute(ITEM).lastrowid
        file = connection.execute(FILE, (item, folder)).lastrowid
        album = connection.execute(ALBUM).lastrowid
        entry = connection.execute(ENTRY, (item,)).lastrowid
        for table in ("cache_entries", "files", "items", "albums"):
            connection.execute(f"DELETE FROM {table}")
        new_item = connection.execute(ITEM).lastrowid
        assert new_item > item
        assert connection.execute(FILE, (new_item, folder)).lastrowid > file
        assert connection.execute(ALBUM).lastrowid > album
        assert connection.execute(ENTRY, (new_item,)).lastrowid > entry


def test_first_read_of_a_thread_does_not_wait_for_a_writer(db):
    def read():
        with db.read() as connection:
            connection.execute("SELECT count(*) FROM items").fetchone()

    thread = threading.Thread(target=read)
    with db.write():
        thread.start()
        thread.join(5)
        assert not thread.is_alive()


def test_open_again_keeps_the_data(config):
    first = Database(config.database)
    with first.write() as connection:
        connection.execute(FOLDER)
    first.close()
    second = Database(config.database)
    assert count(second, "folders") == 1
    second.close()


def test_failed_migration_changes_nothing(config, tmp_path, monkeypatch):
    Database(config.database).close()
    schema = tmp_path / "schema"
    schema.mkdir()
    (schema / "001_initial.sql").write_text("")
    (schema / "002_next.sql").write_text("CREATE TABLE extra(id INTEGER); SELECT * FROM no_such_table;")
    monkeypatch.setattr(db_module, "SCHEMA", schema)
    with pytest.raises(sqlite3.OperationalError):
        Database(config.database)
    (schema / "002_next.sql").write_text("CREATE TABLE extra(id INTEGER);")
    db = Database(config.database)
    assert count(db, "extra") == 0
    db.close()


def test_newer_database_is_refused(config):
    db = Database(config.database)
    db.close()
    with sqlite3.connect(config.database) as connection:
        connection.execute("PRAGMA user_version = 999")
    connection.close()
    with pytest.raises(RuntimeError, match="newer version"):
        Database(config.database)


def test_old_sqlite_is_refused(config, monkeypatch):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 51, 2))
    with pytest.raises(RuntimeError, match="too old"):
        Database(config.database)
    assert not config.database.exists()


def test_config_file(config):
    assert load_config(config.home) == config
    (config.home / "config.toml").write_text(
        'port = 9000\nallowed_hosts = ["nas"]\nallowed_clients = ["203.0.113.0/24"]\n'
    )
    loaded = load_config(config.home)
    assert (loaded.port, loaded.allowed_hosts) == (9000, ("nas",))


def test_example_config_shows_the_defaults(config):
    shutil.copy(Path(__file__).parents[2] / "config.example.toml", config.home / "config.toml")
    assert load_config(config.home) == config
    text = (config.home / "config.toml").read_text()
    assert set(tomllib.loads(text)) == {field.name for field in dataclasses.fields(Config)} - {"home"}


@pytest.mark.parametrize(
    "line",
    [
        "prot = 1",
        "port = '1'",
        "port = true",
        "port = 70000",
        "cache_grace_gb = -1",
        "bind = 'x'",
        "bind = ['localhost']",
        "bind = []",
        "allowed_clients = ['nas']",
        "allowed_hosts = ['nas:80']",
        "port =",
    ],
)
def test_wrong_config_is_refused(config, line):
    (config.home / "config.toml").write_text(line)
    with pytest.raises(ConfigError, match=r"config\.toml"):
        load_config(config.home)
