"""Shared fixtures. The imports are inside the fixtures, because a test target has only its own modules.

config    settings with a new, empty app home
db        an empty database. The app fixture uses the same one.
app       the app. Its workers and its schedule do not run.
client    a client in the home network, with the headers that a write needs
run_jobs  run_jobs(jobs) runs all waiting jobs in this thread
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
