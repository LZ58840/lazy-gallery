"""Builds the app. The state that routes use, through request.app.state:

    config: Config    db: Database    jobs: Jobs    playback: Playback

Each module in routes/ has a "router" and is included without a change here. Routes that use the
database are ordinary functions, not async, so they run in the thread pool.
Job handlers are registered in create_app(). A route reports an error with ApiError from errors.py.
"""

import datetime
import importlib
import logging
import pkgutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from . import routes
from .config import Config, ConfigError, claim_folder
from .db import Database, make_backup, needs_backup
from .errors import add_error_handlers
from .jobs import Jobs
from .library.folders import check_own_folders
from .library.metadata import probe_item
from .library.scan import Scanner
from .media.cache import Cache
from .media.playback import Playback
from .media.thumbs import make_display, make_thumb
from .schedule import Schedule
from .security import HEADERS, Security

log = logging.getLogger(__name__)


class Page(StaticFiles):
    """The built page. The page itself handles paths such as /item/5, so they return index.html."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404)
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as error:
            if error.status_code != 404 or path.startswith("assets/"):
                raise
            path = "index.html"
            response = await super().get_response(path, scope)
        # The names in assets/ contain a hash of the content. The other files keep their names.
        lasting = path.startswith("assets/")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if lasting else "no-cache"
        return response


def create_app(config: Config, dist: Path | None = None) -> FastAPI:
    """dist is the folder of the built page. Without it, the app has only the API."""
    db = Database(config.database)
    try:
        check_own_folders(db, config.home)
        for folder in (config.backups, config.thumbs, config.cache):
            claim_folder(folder)
    except ConfigError:
        db.close()
        raise
    jobs = Jobs(db)
    cache = Cache(db, config)
    jobs.register("backup", lambda job: make_backup(db, config.backups, datetime.date.today()))
    jobs.register("probe", lambda job: probe_item(db, job))
    jobs.register("thumb", lambda job: make_thumb(db, config, job))
    jobs.register("display", lambda job: make_display(db, config, cache, job))
    playback = Playback(db, jobs, cache, config)
    jobs.register("remux", playback.remux)
    jobs.register("hls", playback.hls)
    schedule = Schedule(db, jobs, config)
    scanner = Scanner(db, jobs, config, schedule.scan_soon)
    jobs.register("scan", scanner.scan)
    jobs.register("hash", scanner.hash)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cache.clean()
        jobs.start()
        playback.start()
        schedule.start()
        yield
        schedule.stop()
        playback.stop()
        jobs.stop()
        try:
            if needs_backup(db, config.backups, datetime.date.today()):
                make_backup(db, config.backups, datetime.date.today())
        except Exception:
            log.exception("The last changes are not in a backup.")
        db.close()

    # The generated documentation pages load scripts from another website.
    app = FastAPI(lifespan=lifespan, openapi_url=None)
    add_error_handlers(app, HEADERS)
    app.state.config = config
    app.state.db = db
    app.state.jobs = jobs
    app.state.playback = playback
    for module in pkgutil.iter_modules(routes.__path__, f"{routes.__name__}."):
        app.include_router(importlib.import_module(module.name).router)
    if dist:
        app.mount("/", Page(directory=dist, html=True))
    app.add_middleware(Security, allowed_hosts=config.allowed_hosts, allowed_clients=config.allowed_clients)
    return app
