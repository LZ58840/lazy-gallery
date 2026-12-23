"""Shared fixtures. The imports are inside the fixtures, because a test target has only its own modules.

config    settings with a new, empty app home
db        an empty database. The app fixture uses the same one.
app       the app. Its workers and its schedule do not run.
client    a client in the home network, with the headers that a write needs
run_jobs  run_jobs(jobs) runs all waiting jobs in this thread
library   source folders in tmp_path, and a scanner; see the class Library
"""

import pytest


@pytest.fixture
def config(tmp_path):
    from lazy_gallery.config import Config

    home = tmp_path / "home"
    home.mkdir()
    return Config(home=home)


@pytest.fixture
def app(config):
    from lazy_gallery.app import create_app

    app = create_app(config)
    yield app
    app.state.db.close()


@pytest.fixture
def db(config, request):
    if "app" in request.fixturenames:
        yield request.getfixturevalue("app").state.db
        return
    from lazy_gallery.db import Database

    db = Database(config.database)
    yield db
    db.close()


@pytest.fixture
def client(app):
    from starlette.testclient import TestClient

    headers = {"X-Lazy-Gallery": "1", "Content-Type": "application/json"}
    return TestClient(app, base_url="http://localhost", headers=headers, client=("127.0.0.1", 50000))


@pytest.fixture
def run_jobs():
    from lazy_gallery.jobs import LANES

    def run(jobs):
        while any(jobs.run_next(lane) for lane in LANES):
            pass

    return run


@pytest.fixture
def add_item(db, tmp_path):
    """add_item(path, name) copies a file into a source folder and adds it as a new item. Returns its id."""
    import os
    import shutil

    from lazy_gallery.library.source import media_type

    root = tmp_path / "media"
    root.mkdir()
    with db.write() as connection:
        folder = connection.execute(
            "INSERT INTO folders(name, name_key, path, state) VALUES ('Media', 'media', ?, 'ok')",
            (str(root),),
        ).lastrowid

    def add(source, name=None, taken_at="2020-09-13T12:26:40"):
        path = root / (name or source.name)
        shutil.copyfile(source, path)
        os.utime(path, ns=(1_600_000_000 * 10**9,) * 2)
        with db.write() as connection:
            item = connection.execute(
                """INSERT INTO items(media_type, name, name_sort, taken_at, taken_from, created_at)
                   VALUES (?, ?, ?, ?, 'mtime', '2020-09-13T12:26:40Z')""",
                (media_type(path.name), path.name, path.name.casefold(), taken_at),
            ).lastrowid
            connection.execute(
                "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns) VALUES (?, ?, ?, ?, ?)",
                (item, folder, path.name, path.stat().st_size, path.stat().st_mtime_ns),
            )
        return item

    return add


class Library:
    """Source folders on the disk, and a scanner. The jobs "probe" and "thumb" wait in the queue."""

    def __init__(self, db, config, root):
        from lazy_gallery.jobs import Jobs
        from lazy_gallery.library.scan import Scanner

        self.db = db
        self.config = config
        self.root = root
        self.jobs = Jobs(db)
        self.follow_ups = []
        scanner = Scanner(db, self.jobs, config, self.follow_ups.append)
        self.jobs.register("scan", scanner.scan)
        self.jobs.register("hash", scanner.hash)
        self.clock = 1_700_000_000

    def add(self, name):
        from lazy_gallery.library.folders import add_folder

        path = self.root / name
        path.mkdir(exist_ok=True)
        return add_folder(self.db, self.jobs, self.config.home, str(path), name)

    def write(self, path, text):
        """Writes a file with a new, old enough time. Texts of one length have one size."""
        import os

        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        self.clock += 60
        os.utime(file, (self.clock, self.clock))

    def move(self, source, target):
        (self.root / target).parent.mkdir(parents=True, exist_ok=True)
        (self.root / source).rename(self.root / target)

    def scan(self):
        """Runs one scan, and no hash jobs."""
        with self.db.write() as connection:
            self.jobs.enqueue(connection, "scan", "scan")
        self.jobs.run_next("disk")

    def hash_all(self):
        while self.jobs.run_next("disk"):
            pass

    def rows(self, sql, *parameters):
        with self.db.read() as connection:
            return [tuple(row) for row in connection.execute(sql, parameters)]

    def value(self, sql, *parameters):
        return self.rows(sql, *parameters)[0][0]

    def run(self, sql, *parameters):
        with self.db.write() as connection:
            connection.execute(sql, parameters)

    def item(self, path):
        """The item of a present file, or None."""
        folder, _, rel_path = path.partition("/")
        found = self.rows(
            """SELECT f.item_id FROM files f JOIN folders d ON d.id = f.folder_id
               WHERE f.present = 1 AND d.name = ? AND f.rel_path = ?""",
            folder,
            rel_path,
        )
        return found[0][0] if found else None

    def tag(self, path, name, created_at="2026-01-01T00:00:00Z"):
        self.run("INSERT OR IGNORE INTO tags(name, name_key) VALUES (?1, ?1)", name)
        self.run(
            "INSERT INTO item_tags(item_id, tag_id, created_at) SELECT ?, id, ? FROM tags WHERE name = ?",
            self.item(path),
            created_at,
            name,
        )

    def tags(self, item_id):
        sql = "SELECT t.name FROM item_tags i JOIN tags t ON t.id = i.tag_id WHERE i.item_id = ? ORDER BY 1"
        return "".join(name for (name,) in self.rows(sql, item_id))

    def names(self):
        return [
            name for (name,) in self.rows("SELECT name FROM items WHERE missing_since IS NULL ORDER BY 1")
        ]

    def failed(self):
        return self.rows("SELECT kind, error FROM jobs WHERE state = 'failed'")


@pytest.fixture
def library(db, config, tmp_path):
    root = tmp_path / "media"
    root.mkdir()
    return Library(db, config, root)
