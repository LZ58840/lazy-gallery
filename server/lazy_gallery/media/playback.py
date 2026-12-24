"""Playback of videos that a browser cannot play as they are: copied to MP4, or converted to HLS.

    player = playback.open(item_id, "hls", start_seconds, prepare=False)     # starts the work
    playback.status(player.session.token)
    path = await playback.segment(token, number, gone)                       # waits for ffmpeg

A Player is one viewer. Its session (cache.py) keeps the files, and refers to the cache entry, so a merge
of the item does not disturb it. A Video is what the players of one cache entry share: the source, the
timeline and the finished files. A Run is one ffmpeg process, and one job in the playback lane.

HLS. The playlist names all segments at once. A segment that is missing waits for a run of any player that
will reach it soon, or else moves the run of its own player there. Only the newest request of a player can
do that: an older one that wakes up would take the run back from the position that the viewer chose.
A run writes into its own folder and moves each finished segment into the folder of the entry.

The state is in memory and guarded by _lock, which is taken before the locks of the cache and the
database. The event loop never takes it, because its holder can wait for the disk.
"""

import asyncio
import itertools
import json
import logging
import math
import shutil
import threading
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Literal

from starlette.concurrency import run_in_threadpool

from ..config import Config
from ..db import Database
from ..errors import ApiError
from ..jobs import LANES, Cancelled, Job, Jobs
from ..library.item_files import ItemFile, current_item, open_first, present_files
from ..library.metadata import main_streams, probe_item, remux_type
from ..library.source import ffmpeg_input, file_state, open_source
from .cache import Cache, Session, entry_folder
from .ffmpeg import (
    NO_INDEX,
    MediaError,
    Timeline,
    convert,
    hls_command,
    hls_preroll,
    last_time,
    remux_command,
)

log = logging.getLogger(__name__)

type Mode = Literal["remux", "hls"]

MAX_RUNS = LANES["playback"]
WAIT_AHEAD = 4  # segments
IDLE_SECONDS = 60  # a transcode stops this long after the last sign of life of its viewer
CLOCK_SECONDS = 5  # between two checks of the free space, and of expired sessions
POLL_SECONDS = 0.05
HLS_BYTES_PER_SECOND = 1_100_000  # the bitrate ceiling with sound and packaging, 66 MB for each minute
HLS_BYTES_EXTRA = 2_000_000  # the encoder can go over the ceiling by its buffer
MAX_SECONDS = 48 * 3600  # more is a damaged length
REMUX = "video.mp4"


@dataclass(eq=False)
class Video:
    entry_id: int
    folder: Path
    source: ItemFile
    probe: dict
    seconds: float | None
    timeline: Timeline | None  # only for HLS
    runs: list[Run] = field(default_factory=list)  # waiting or running
    pictures_end: float | None = None

    def has(self, name: str) -> bool:
        return (self.folder / name).is_file()

    def will_have(self, number: int) -> bool:
        return any(run.covers(number) for run in self.runs)


@dataclass(eq=False)
class Run:
    id: int
    key: str  # of its job
    video: Video
    session: Session
    next: int = 0  # the segment that ffmpeg is working on
    started: bool = False
    progress: float | None = None
    error: ApiError | None = None
    check_disk_at: float = field(default_factory=time.monotonic)

    def covers(self, number: int) -> bool:
        return self.next <= number <= self.next + WAIT_AHEAD


@dataclass(eq=False)
class Player:
    session: Session
    mode: Mode
    video: Video
    first: str  # the file that playback starts with
    run: Run | None = None  # the newest one, also after its end
    asked: int = 0  # number of segment requests
    closed: bool = False


class Playback:
    def __init__(self, db: Database, jobs: Jobs, cache: Cache, config: Config):
        self._db = db
        self._jobs = jobs
        self._cache = cache
        self._config = config
        self._lock = threading.RLock()
        self._players: dict[str, Player] = {}
        self._runs: dict[int, Run] = {}  # waiting or running
        self._run_ids = itertools.count(1)
        self._measuring = threading.Lock()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._work, name="playback-clock", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Ends all sessions. The workers of the job queue must still run."""
        self._stopping.set()
        self._thread.join()
        for token in list(self._players):
            self.close(token)

    # Requests

    def open(self, item_id: int, mode: Mode, start_seconds: float, prepare: bool) -> Player:
        source, probe, seconds = self._read_item(item_id)
        video, _ = main_streams(probe)
        if video is None or (mode == "remux" and remux_type(probe) is None):
            raise ApiError(422, "unsupported", "This video cannot be played in this way.")
        timeline, number = None, 0
        if mode == "hls":
            seconds = seconds or self._measure(source, probe)
            if not seconds <= MAX_SECONDS:  # also nan
                raise ApiError(
                    422,
                    "unsupported",
                    "The file says that it is longer than 48 hours. It cannot be converted.",
                )
            # Another encoder must not continue the segments of this one.
            profile = f"1080p-{self._config.encoder}"
            size = math.ceil(seconds * HLS_BYTES_PER_SECOND) + HLS_BYTES_EXTRA
            self._cache.check_size(
                size, grace=not prepare
            )  # before the timeline, which a long video makes long
            timeline = Timeline.of(video, Fraction(str(seconds)))
            number = timeline.segment_at(start_seconds)
        else:
            profile, size = "mp4", math.ceil(source.size * 1.02)
        first = f"{number}.ts" if timeline else REMUX
        with self._lock:
            entry_id = self._cache.find(source.item_id, source.revision, mode, profile)
            if entry_id is None or not self._is_coming(entry_id, first, number):
                self._check_free_worker()  # before the cache removes anything
            session = self._cache.open(source.item_id, source.revision, mode, profile, size, prepare=prepare)
            shared = self._video(session.entry_id)
            if shared is None:
                folder = entry_folder(self._config, session.entry_id)
                shared = Video(session.entry_id, folder, source, probe, seconds, timeline)
            player = Player(session, mode, shared, first)
            self._players[session.token] = player
            try:
                self._need(player, number, player.asked)
            except BaseException:
                self.close(session.token)
                raise
        return player

    def find(self, token: str) -> Player:
        """The player of a request, which is a sign of life. 404 if the session has ended."""
        self._cache.touch(token)
        player = self._players.get(token)
        if player is None:
            raise _ended()
        with self._db.read() as connection:
            visible = connection.execute(
                """SELECT 1 FROM cache_entries c JOIN files f ON f.item_id = c.item_id
                     JOIN folders d ON d.id = f.folder_id WHERE c.id = ? AND d.active = 1""",
                (player.video.entry_id,),
            ).fetchone()
        if not visible:  # all its source folders were removed
            self.close(token)
            raise _ended()
        return player

    def activate(self, token: str) -> None:
        self.find(token)
        self._cache.activate(token)

    def close(self, token: str) -> None:
        with self._lock:
            # If an earlier call failed, the player is gone, but its session can be left.
            if player := self._players.pop(token, None):
                player.closed = True
                video = player.video
                # The players of a repackaged file share its run, so it ends with the last of them.
                last = self._video(video.entry_id) is None
                for run in list(video.runs):
                    if last or (player.mode == "hls" and run.session is player.session):
                        self._stop(run)
            self._cache.close(token)

    def status(self, token: str) -> dict:
        player = self.find(token)
        run = player.run
        ready = player.video.has(player.first)
        if run and run.error:
            state = "failed"
        elif ready:
            state = "ready"
        else:
            state = "running" if run and run.started else "waiting"
        return {
            "state": state,
            "progress": run.progress if run and state == "running" else None,
            "error": {"code": run.error.code, "message": run.error.message} if run and run.error else None,
        }

    def playlist(self, token: str) -> str:
        timeline = self.find(token).video.timeline
        if timeline is None:
            raise ApiError(404, "not_found", "This playback has no playlist.")
        return timeline.playlist()

    def remuxed(self, token: str) -> Path:
        player = self.find(token)
        if player.mode != "remux":
            raise ApiError(404, "not_found", "This playback has no single file.")
        if player.run and player.run.error:
            raise player.run.error
        if not player.video.has(REMUX):
            raise ApiError(503, "not_ready", "The video is not ready yet.", headers={"Retry-After": "2"})
        return player.video.folder / REMUX

    async def segment(self, token: str, number: int, gone: Callable[[], Awaitable[bool]]) -> Path:
        """Waits until the segment exists. gone() tells that the client has closed its request.

        Waiting uses no thread, and does not keep the session alive.
        """

        def arrive() -> tuple[Player, int]:
            player = self.find(token)
            if player.video.timeline is None or number >= player.video.timeline.count:
                raise ApiError(404, "not_found", "This segment does not exist.")
            with self._lock:
                player.asked += 1
                return player, player.asked

        player, ticket = await run_in_threadpool(arrive)
        name = f"{number}.ts"
        while not player.video.has(name):
            if player.closed:
                raise _ended()
            if await gone():
                raise _superseded()
            if not player.video.will_have(number):
                await run_in_threadpool(self._need, player, number, ticket)
            await asyncio.sleep(POLL_SECONDS)
        return player.video.folder / name

    # Runs

    def _need(self, player: Player, number: int, ticket: int) -> None:
        """Starts a run for a file, unless it exists or another run will make it soon."""
        with self._lock:
            video, run = player.video, player.run
            if player.closed:
                raise _ended()
            if video.has(REMUX if player.mode == "remux" else f"{number}.ts"):
                return
            if player.mode == "remux" and video.runs:
                player.run = video.runs[0]
                return
            if video.will_have(number):
                return
            if run and run.error and run.covers(number):
                raise run.error  # not again and again
            if ticket != player.asked:
                raise _superseded()
            if run:
                self._stop(run)
            self._check_free_worker()
            token = player.session.token
            # Not the item id, because a merge of the item must not cancel the job.
            key = f"hls:{token}" if player.mode == "hls" else f"remux:entry-{video.entry_id}"
            run = Run(next(self._run_ids), key, video, player.session, number)
            player.run = self._runs[run.id] = run
            video.runs.append(run)
            item_id = video.source.item_id
            with self._db.write() as connection:
                # An older run can have ended already, while its job still holds the key.
                self._jobs.cancel(connection, key)
                connection.execute(
                    """DELETE FROM jobs WHERE state = 'failed' AND kind IN ('remux', 'hls')
                       AND json_extract(payload, '$.item_id') = ?""",
                    (item_id,),
                )
                self._jobs.enqueue(connection, player.mode, key, {"item_id": item_id, "run": run.id})

    def _stop(self, run: Run) -> None:
        if self._forget(run):
            with self._db.write() as connection:
                self._jobs.cancel(connection, run.key)

    def _forget(self, run: Run) -> bool:
        """The run makes nothing more. Requests that wait for it look for another one."""
        if self._runs.pop(run.id, None) is None:
            return False
        run.video.runs.remove(run)
        return True

    def _check_free_worker(self) -> None:
        if len(self._runs) >= MAX_RUNS:
            raise _busy()

    def _is_coming(self, entry_id: int, name: str, number: int) -> bool:
        """True if a new player needs no run of its own for its first file."""
        video = self._video(entry_id)
        return (entry_folder(self._config, entry_id) / name).is_file() or (
            video is not None and video.will_have(number)
        )

    def _video(self, entry_id: int) -> Video | None:
        players = self._players.values()
        return next((player.video for player in players if player.video.entry_id == entry_id), None)

    # Jobs

    def remux(self, job: Job) -> None:
        """The handler for "remux"."""

        def work(run: Run, folder: Path, source: str) -> None:
            video, output, counted = run.video, folder / REMUX, 0
            count_at = time.monotonic()

            def tick(seconds: float) -> bool:
                nonlocal counted, count_at
                if video.seconds:
                    run.progress = min(1, seconds / video.seconds)
                if time.monotonic() >= count_at:
                    count_at = time.monotonic() + 1
                    counted += self._count(run, output, counted)
                return False

            command = remux_command(source, *main_streams(video.probe))
            convert(command, folder, job.cancelled, self._config.stall_seconds, tick)
            self._check_unchanged(video.source)
            with self._lock:
                job.check()
                self._count(run, output, counted)
                output.replace(video.folder / REMUX)
                self._cache.complete(video.entry_id)

        self._convert(job, work)

    def hls(self, job: Job) -> None:
        """The handler for "hls"."""

        def work(run: Run, folder: Path, source: str) -> None:
            video, timeline = run.video, run.video.timeline
            command = hls_command(
                source,
                *main_streams(video.probe),
                timeline,
                run.next,
                preroll=hls_preroll(video.probe["format"]["format_name"]),
                video_end=self._pictures_end(video, source, run.next, job.cancelled),
                encoder=self._config.encoder,
            )
            stall = self._config.stall_seconds
            if not convert(command, folder, job.cancelled, stall, lambda _: self._collect(run, folder)):
                raise MediaError("ffmpeg ended too early.")
            if all(video.has(f"{number}.ts") for number in range(timeline.count)):
                with self._lock:
                    job.check()
                    self._cache.complete(video.entry_id)

        self._convert(job, work)

    def _convert(self, job: Job, work: Callable[[Run, Path, str], None]) -> None:
        """What both handlers share: the folder of the run, and how it ends."""
        run = self._runs.get(job.payload["run"])
        if run is None:
            return
        folder = run.video.folder / f"run-{run.id}"
        error = None
        try:
            folder.mkdir()
            run.started = True
            run.video.source = source = self._current_source(run.video)
            work(run, folder, ffmpeg_input(source.root, source.rel_path))
        except Cancelled:
            raise
        except ApiError as raised:
            error = raised
            raise
        except Exception as raised:
            reason = (
                str(raised) if isinstance(raised, MediaError) else "The server cannot read or write a file."
            )
            error = ApiError(500, "conversion_failed", f"The video could not be converted. {reason}")
            raise
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            with self._lock:
                run.error = error
                self._forget(run)

    def _collect(self, run: Run, folder: Path) -> bool:
        """Moves the finished segments. True if the rest of the run is not needed."""
        video = run.video
        while run.next < video.timeline.count and not video.has(f"{run.next}.ts"):
            made = folder / f"{run.next}.ts"
            if not made.is_file():
                self._check_disk(run)
                return self._is_idle(run)
            self._check_unchanged(video.source)
            with self._lock:
                if run.id not in self._runs:
                    raise Cancelled
                self._count(run, made, 0)
                made.replace(video.folder / made.name)
                run.next += 1
        return True

    def _count(self, run: Run, file: Path, counted: int) -> int:
        """Counts the new bytes of a file in the cache limit, and returns their number."""
        self._check_disk(run)
        added = file.stat().st_size - counted if file.exists() else 0
        with self._lock:
            if run.id not in self._runs:
                raise Cancelled
            if added > 0:
                self._cache.grow(run.video.entry_id, added)
        return max(0, added)

    def _is_idle(self, run: Run) -> bool:
        return self._cache.clock() - run.session.seen > IDLE_SECONDS

    def _check_disk(self, run: Run) -> None:
        if time.monotonic() >= run.check_disk_at:
            run.check_disk_at = time.monotonic() + CLOCK_SECONDS
            self._cache.check_disk()

    # The source file

    def _read_item(self, item_id: int) -> tuple[ItemFile, dict, float | None]:
        """A file of the item, its probe data and its length. Probes the item first if necessary."""
        for probed in (False, True):
            with self._db.read() as connection:
                current = current_item(connection, item_id)
                item = connection.execute(
                    "SELECT media_type, revision, duration_ms, probe_json FROM items WHERE id = ?", (current,)
                ).fetchone()
                files = present_files(connection, current) if item else []
            if not files:
                raise ApiError(404, "not_found", "This video does not exist, or its file is missing.")
            if item["media_type"] != "video":
                raise ApiError(422, "unsupported", "This item is not a video.")
            if item["probe_json"] or probed:
                break
            payload = {"item_id": current, "revision": item["revision"]}
            try:
                probe_item(self._db, Job(0, "probe", "probe", payload, self._db, self._stopping))
            except MediaError as error:
                raise ApiError(422, "unsupported", f"This video cannot be read. {error}") from None
            except OSError:
                break  # open_first() below gives the answer
        try:
            source, handle = open_first(files)
        except OSError:
            raise ApiError(404, "not_found", "The file of this video cannot be read.") from None
        with handle:
            if not item["probe_json"] or file_state(handle) != (source.size, source.mtime_ns):
                raise ApiError(503, "not_ready", "The file of this video has just changed. Try again later.")
        probe = json.loads(item["probe_json"])
        seconds = float(probe.get("format", {}).get("duration") or 0) or (item["duration_ms"] or 0) / 1000
        return source, probe, seconds or None

    def _measure(self, source: ItemFile, probe: dict) -> float:
        """The length of a video whose file does not tell it. The item keeps it, so this runs once."""
        video, _ = main_streams(probe)
        # It reads the whole file and is not a job, so the limit for jobs does not cover it.
        if not self._measuring.acquire(blocking=False):
            raise _busy()
        try:
            end = last_time(ffmpeg_input(source.root, source.rel_path), video["index"], self._stopping)
        except (MediaError, OSError) as error:
            raise ApiError(422, "unsupported", "The length of this video cannot be found.") from error
        finally:
            self._measuring.release()
        duration_ms = max(1, round((end - _start_time(probe)) * 1000))
        with self._db.write() as connection:
            connection.execute(
                "UPDATE items SET duration_ms = ? WHERE id = ? AND revision = ?",
                (duration_ms, source.item_id, source.revision),
            )
            self._db.content_changed()
        return duration_ms / 1000

    def _pictures_end(self, video: Video, source: str, first: int, cancelled: threading.Event) -> float:
        """The end of the pictures in seconds, if a seek needs it. Sound can be longer."""
        if first == 0 or video.probe["format"]["format_name"] not in NO_INDEX:
            return math.inf
        if video.pictures_end is None:
            stream, _ = main_streams(video.probe)
            if "duration" in stream:
                end = float(stream["duration"]) + float(stream.get("start_time", 0))
            else:
                end = last_time(source, stream["index"], cancelled)
            video.pictures_end = end - _start_time(video.probe)
        return video.pictures_end

    def _current_source(self, video: Video) -> ItemFile:
        """A file with the content that the session began with. A scan can have moved or merged it."""
        with self._db.read() as connection:
            entry = connection.execute(
                "SELECT item_id FROM cache_entries WHERE id = ?", (video.entry_id,)
            ).fetchone()
            files = present_files(connection, entry["item_id"]) if entry else []
        state = (video.source.size, video.source.mtime_ns)
        found, handle = open_first([file for file in files if (file.size, file.mtime_ns) == state])
        with handle:
            if file_state(handle) != state:
                raise _changed()
        return found

    def _check_unchanged(self, source: ItemFile) -> None:
        """Called before a result is kept."""
        with suppress(FileNotFoundError), open_source(source.root, source.rel_path) as handle:
            if file_state(handle) != (source.size, source.mtime_ns):
                raise _changed()
        # A file that was moved or deleted is no problem: ffmpeg still has the old content open.

    def _work(self) -> None:
        while not self._stopping.wait(CLOCK_SECONDS):
            try:
                for token in self._cache.expired():
                    self.close(token)
            except Exception:
                log.exception("A session could not be closed. Trying again in %d seconds.", CLOCK_SECONDS)


def _start_time(probe: dict) -> float:
    return float(probe.get("format", {}).get("start_time") or 0)


def _changed() -> MediaError:
    return MediaError("Its file has changed.")


def _busy() -> ApiError:
    return ApiError(
        503,
        "server_busy",
        "The server is busy with other videos. Try again in a moment.",
        headers={"Retry-After": "5"},
    )


def _ended() -> ApiError:
    return ApiError(404, "not_found", "This playback has ended.")


def _superseded() -> ApiError:
    return ApiError(503, "superseded", "The player asked for another part of the video.")
