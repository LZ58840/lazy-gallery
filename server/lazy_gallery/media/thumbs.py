"""Thumbnails for the grid, and display copies of photos that browsers cannot show.

A thumbnail is a file in thumbs/, named by item id and revision. It has no row in the database.
When a new revision gets its thumbnail, the job deletes the old ones. A merge deletes an item, so the
code that applies the merge must call delete_thumbs() for the old id after its commit.

A display copy counts in the cache limit, so it has a row in cache_entries. Every cache entry owns the
folder cache/entry-<id>/, see entry_folder() in cache.py. The name does not contain the item id, because
a merge can give an entry to another item.

Both are written to a partial file before the write transaction, because a slow disk would otherwise hold
up every other write. The transaction only renames it.
"""

import io
import json
import os
import sqlite3
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageOps

from ..config import Config, claim_folder
from ..db import Database, utc_now
from ..errors import ApiError
from ..jobs import Job, TryLater
from ..library.item_files import ItemFile, run_item_job
from ..library.metadata import main_streams, open_photo, probe_item
from ..library.source import content_type, ffmpeg_input
from .cache import Cache, entry_folder
from .ffmpeg import QUIET, MediaError, run, safe_input

THUMB_SIZE = 400
DISPLAY_SIZE = 2560
DISPLAY_PROFILE = f"jpeg-{DISPLAY_SIZE}"
FRAME_SECONDS = 120


def thumb_path(config: Config, item_id: int, revision: int) -> Path:
    # At most 1,000 items in one folder.
    return config.thumbs / str(item_id // 1000) / f"{item_id}-{revision}.webp"


def delete_thumbs(config: Config, item_id: int, *, keep: Path | None = None) -> None:
    claim_folder(config.thumbs)
    for path in thumb_path(config, item_id, 0).parent.glob(f"{item_id}-*.webp*"):  # also a partial file
        if path != keep:
            path.unlink(missing_ok=True)


def is_whole(path: Path) -> bool:
    """False if there is no such picture. A power failure can also leave an empty file, or one with zeros."""
    try:
        with path.open("rb") as file:
            return file.read(1) not in (b"", b"\0")
    except FileNotFoundError:
        return False


def needs_display_copy(name: str) -> bool:
    return content_type(name) in ("image/heic", "image/heif", "image/tiff")


def display_copy(connection: sqlite3.Connection, config: Config, item_id: int) -> tuple[int, Path] | None:
    """The entry id and the file of the display copy, if there is one for the current revision."""
    row = connection.execute(
        """SELECT c.id FROM cache_entries c JOIN items i ON i.id = c.item_id AND i.revision = c.revision
           WHERE i.id = ? AND c.kind = 'display' AND c.profile = ? AND c.state = 'complete'""",
        (item_id, DISPLAY_PROFILE),
    ).fetchone()
    return (row["id"], entry_folder(config, row["id"]) / "display.jpg") if row else None


def make_thumb(db: Database, config: Config, job: Job) -> None:
    """The handler for "thumb"."""

    path = thumb_path(config, job.payload["item_id"], job.payload["revision"])
    partial = path.with_name(f"{path.name}.partial")

    def make(file: ItemFile, handle: BinaryIO) -> None:
        source = handle if file.media_type == "photo" else io.BytesIO(_video_frame(db, file, job))
        data = _shrink(source, THUMB_SIZE, "WEBP", quality=80)
        partial.parent.mkdir(exist_ok=True)
        partial.write_bytes(data)

    def save(connection: sqlite3.Connection, file: ItemFile, _: None) -> None:
        os.replace(partial, path)
        # An error of an earlier attempt. If there is no probe data, it is the error of the probe.
        if connection.execute(
            "UPDATE items SET error = NULL WHERE id = ? AND error IS NOT NULL AND probe_json IS NOT NULL",
            (file.item_id,),
        ).rowcount:
            db.content_changed()
        db.after_commit(lambda: delete_thumbs(config, file.item_id, keep=path))

    if not is_whole(path) and _probe(db, job):
        claim_folder(config.thumbs)
        try:
            run_item_job(db, job, make, save)
        finally:
            partial.unlink(missing_ok=True)


def make_display(db: Database, config: Config, cache: Cache, job: Job) -> None:
    """The handler for "display"."""

    # The folder of the entry is not known before the transaction. Cache.clean() knows this name.
    partial = config.cache / f"display-{job.payload['item_id']}-{job.payload['revision']}.partial"

    def make(file: ItemFile, handle: BinaryIO) -> int:
        data = _shrink(handle, DISPLAY_SIZE, "JPEG", quality=88)
        try:
            cache.make_room(len(data))
        except ApiError as error:
            raise TryLater(error.message) from error
        partial.write_bytes(data)
        return len(data)

    def save(connection: sqlite3.Connection, file: ItemFile, size: int) -> None:
        folder = entry_folder(config, add_display_entry(connection, file.item_id, file.revision, size))
        folder.mkdir(exist_ok=True)
        os.replace(partial, folder / "display.jpg")

    claim_folder(config.cache)
    try:
        run_item_job(db, job, make, save)
    finally:
        partial.unlink(missing_ok=True)


def add_display_entry(connection: sqlite3.Connection, item_id: int, revision: int, size: int) -> int:
    """Records a finished display copy, so that it counts in the cache limit. Returns the entry id."""
    return connection.execute(
        """INSERT INTO cache_entries(
             item_id, revision, kind, profile, state, bytes, reserved_bytes, last_watched_at)
           VALUES (?, ?, 'display', ?, 'complete', ?, 0, ?)
           ON CONFLICT(item_id, revision, kind, profile) WHERE state <> 'deleting'
           DO UPDATE SET state = excluded.state, bytes = excluded.bytes,
             last_watched_at = excluded.last_watched_at
           RETURNING id""",
        (item_id, revision, DISPLAY_PROFILE, size, utc_now()),
    ).fetchone()["id"]


def _probe(db: Database, job: Job) -> bool:
    """Probes a video that has no probe data yet. False if there is still none, because the item changed."""

    def ready() -> bool:
        with db.read() as connection:
            return (
                connection.execute(
                    "SELECT 1 FROM items WHERE id = ? AND (media_type = 'photo' OR probe_json IS NOT NULL)",
                    (job.payload["item_id"],),
                ).fetchone()
                is not None
            )

    if not ready():
        probe_item(db, job)
        return ready()
    return True


def _video_frame(db: Database, file: ItemFile, job: Job) -> bytes:
    """A small picture from 10% of the length, or the first frame if there is none at that place."""
    with db.read() as connection:
        item = connection.execute(
            "SELECT duration_ms, probe_json FROM items WHERE id = ?", (file.item_id,)
        ).fetchone()
    video, _ = main_streams(json.loads(item["probe_json"]))
    # The first scale makes pixels square. ffmpeg turns the picture itself.
    size = f"w=min({THUMB_SIZE}\\,iw):h=min({THUMB_SIZE}\\,ih):force_original_aspect_ratio=decrease"
    output = ["-map", f"0:{video['index']}", "-frames:v", "1", "-vf", f"scale=iw*sar:ih,scale={size}"]
    for seconds in ((item["duration_ms"] or 0) / 10_000, 0):
        source = safe_input(ffmpeg_input(file.root, file.rel_path))
        command = ["ffmpeg", *QUIET, "-ss", f"{seconds:.3f}", *source, *output]
        if frame := run(
            [*command, "-f", "image2pipe", "-c:v", "png", "pipe:1"], job.cancelled, FRAME_SECONDS
        ):
            return frame
    raise MediaError("The video has no picture that can be read.")


def _shrink(source: BinaryIO, size: int, target: str, *, quality: int) -> bytes:
    with open_photo(source) as image:
        # A JPEG decoder can skip most of the work for a small result.
        image.draft(None, (size * 2, size * 2))
        if image.mode.startswith("I;16"):
            image = image.point(lambda value: value / 256).convert("L")
        elif image.mode in ("P", "PA", "1"):  # these have no colors between two others
            image = image.convert("RGBA" if "transparency" in image.info or image.mode == "PA" else "RGB")
        # Before the rotation, which costs less on the small image. The size is a square, so this is the same.
        image.thumbnail((size, size))
        image = ImageOps.exif_transpose(image)
        profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
        if image.has_transparency_data:
            image = image.convert("RGBA")
            if target == "JPEG":
                paper = Image.new("RGBA", image.size, "white")
                image = Image.alpha_composite(paper, image).convert("RGB")
        else:
            image = image.convert("RGB")
        output = io.BytesIO()
        image.save(output, target, quality=quality, icc_profile=profile, exif=b"")
        return output.getvalue()
