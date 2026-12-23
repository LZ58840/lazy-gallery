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
