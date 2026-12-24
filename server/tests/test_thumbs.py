import dataclasses
import io
import os
import threading
from pathlib import Path

import pytest
from PIL import Image

from lazy_gallery.jobs import Jobs
from lazy_gallery.library import metadata
from lazy_gallery.media import thumbs
from lazy_gallery.media.cache import Cache
from lazy_gallery.media.ffmpeg import MediaError
from lazy_gallery.media.thumbs import (
    delete_thumbs,
    display_copy,
    is_whole,
    make_display,
    make_thumb,
    thumb_path,
)

FIXTURES = Path(os.environ["LG_FIXTURES"])


@pytest.fixture
def run_kind(db, config, run_jobs):
    jobs = Jobs(db)
    cache = Cache(db, config)
    jobs.register("thumb", lambda job: make_thumb(db, config, job))
    jobs.register("display", lambda job: make_display(db, config, cache, job))

    def run(kind, item_id, revision=1):
        with db.write() as connection:
            jobs.enqueue(connection, kind, f"{kind}:{item_id}", {"item_id": item_id, "revision": revision})
        run_jobs(jobs)

    return run


def error_of(db, item_id):
    with db.read() as connection:
        return connection.execute("SELECT error FROM items WHERE id = ?", (item_id,)).fetchone()["error"]


def partial_files(config):
    return list(config.home.rglob("*.partial"))


@pytest.fixture
def at_partial_write(monkeypatch):
    """at_partial_write(action) runs the action each time before a picture is written to its partial file."""

    def install(action):
        def write_bytes(path, data, real=Path.write_bytes):
            if path.suffix == ".partial":
                action()
            return real(path, data)

        monkeypatch.setattr(Path, "write_bytes", write_bytes)

    return install


def looks_like(image, other):
    """Compares two pictures at a size where noise and compression do not matter."""
    small = [picture.convert("RGB").resize((8, 6), Image.Resampling.BOX) for picture in (image, other)]
    pairs = zip(small[0].tobytes(), small[1].tobytes(), strict=True)
    return max(abs(a - b) for a, b in pairs) < 30


@pytest.mark.parametrize(
    "name",
    ["exif_date.jpg", "exif_rotated.jpg", "photo.png", "photo.webp", "photo.gif", "photo.heic", "photo.tiff"],
)
def test_photo_thumb(run_kind, add_item, config, name):
    item = add_item(FIXTURES / "photos" / name)
    run_kind("thumb", item)
    with (
        Image.open(thumb_path(config, item, 1)) as thumb,
        Image.open(FIXTURES / "photos/photo.png") as upright,
    ):
        assert (thumb.format, thumb.size) == ("WEBP", (400, 300))
        assert looks_like(thumb, upright)
        assert not looks_like(thumb, upright.rotate(180))
        assert not thumb.getexif()


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("direct/h264_aac.mp4", (400, 225)),
        ("edge_frame/rotated.mov", (225, 400)),
        ("edge_frame/odd_size.avi", (400, 225)),
        ("edge_timing/film_rate.mpg", (400, 225)),
    ],
)
def test_video_thumb(run_kind, add_item, config, db, name, size):
    """The item has no probe data yet, so the job probes it first."""
    item = add_item(FIXTURES / name)
    run_kind("thumb", item)
    with Image.open(thumb_path(config, item, 1)) as thumb:
        assert thumb.size == size
    with db.read() as connection:
        assert connection.execute("SELECT probe_json FROM items").fetchone()[0]


def test_video_thumb_is_from_10_percent(run_kind, add_item, config, db, monkeypatch):
    commands = []
    real = thumbs.run

    def run(command, *arguments):
        commands.append(command)
        # No picture at the first place.
        return b"" if len(commands) == 1 else real(command, *arguments)

    monkeypatch.setattr(thumbs, "run", run)
    item = add_item(FIXTURES / "direct/h264_aac.mp4")
    run_kind("thumb", item)
    places = [float(command[command.index("-ss") + 1]) for command in commands]
    assert places == [pytest.approx(1, abs=0.05), 0]
    assert thumb_path(config, item, 1).exists()


def test_new_revision_deletes_the_old_thumb(run_kind, add_item, config, db):
    item = add_item(FIXTURES / "photos/photo.png")
    neighbor = thumb_path(config, int(f"{item}1"), 1)
    run_kind("thumb", item)
    neighbor.touch()
    thumb_path(config, item, 1).with_suffix(".webp.partial").touch()  # left by a crash
    with db.write() as connection:
        connection.execute("UPDATE items SET revision = 2")
    run_kind("thumb", item, revision=1)
    assert not thumb_path(config, item, 2).exists()  # a job for an old revision does nothing
    run_kind("thumb", item, revision=2)
    assert not thumb_path(config, item, 1).exists()
    assert not partial_files(config)
    assert thumb_path(config, item, 2).exists()
    delete_thumbs(config, item)
    assert [path.name for path in config.thumbs.rglob("*.webp")] == [neighbor.name]


@pytest.mark.parametrize("name", ["photo.heic", "photo.tiff"])
def test_display_copy(run_kind, add_item, config, db, name):
    item = add_item(FIXTURES / "photos" / name)
    run_kind("display", item)
    with db.read() as connection:
        entry, path = display_copy(connection, config, item)
        row = connection.execute("SELECT * FROM cache_entries").fetchone()
    assert (row["id"], row["kind"], row["state"]) == (entry, "display", "complete")
    assert (row["bytes"], row["reserved_bytes"]) == (path.stat().st_size, 0)
    with Image.open(path) as copy, Image.open(FIXTURES / "photos/photo.png") as upright:
        assert (copy.format, copy.size) == ("JPEG", (640, 480))
        assert looks_like(copy, upright)
    # Again, for example because the file was deleted: the same entry.
    path.unlink()
    run_kind("display", item)
    assert path.exists()
    with db.read() as connection:
        assert connection.execute("SELECT count(*) FROM cache_entries").fetchone()[0] == 1


def saved(image, kind, **options):
    file = io.BytesIO()
    image.save(file, kind, **options)
    file.seek(0)
    return file


def small(image, kind, target="JPEG", size=100, **options):
    return Image.open(io.BytesIO(thumbs._shrink(saved(image, kind, **options), size, target, quality=90)))


def test_large_photo_gets_smaller():
    assert small(Image.new("RGB", (5120, 1000)), "TIFF", size=2560).size == (2560, 500)


@pytest.mark.parametrize("kind", ["JPEG", "TIFF", "PNG", "WEBP"])
def test_rotation_is_applied_once(kind):
    """Orientation 6: the left side of the stored picture is the top of the shown one."""
    stored = Image.new("RGB", (64, 32), "red")
    stored.paste("blue", (0, 0, 16, 32))
    exif = Image.Exif()
    exif[0x0112] = 6
    shown = small(stored, kind, exif=exif)
    assert shown.size == (32, 64)
    assert shown.getpixel((16, 4))[2] > 200
    assert shown.getpixel((16, 60))[0] > 200


def test_heic_is_not_turned_again():
    stored = Image.new("RGB", (64, 32), "red")
    stored.paste("blue", (0, 0, 16, 32))
    exif = Image.Exif()
    exif[0x0112] = 6
    shown = small(stored, "HEIF", exif=exif)
    assert shown.size == (64, 32)
    assert shown.getpixel((4, 16))[2] > 200


def test_color_modes():
    gray = small(Image.new("I;16", (8, 8), 32768), "PNG")
    assert abs(gray.getpixel((4, 4))[0] - 128) < 4
    assert small(Image.new("CMYK", (8, 8)), "TIFF").getpixel((4, 4)) == (255, 255, 255)
    assert small(Image.new("1", (8, 8), 1), "PNG").getpixel((4, 4)) == (255, 255, 255)
    clear = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    assert small(clear, "TIFF").getpixel((4, 4)) == (255, 255, 255)  # a JPEG has white paper
    assert small(clear, "PNG", "WEBP").convert("RGBA").getpixel((4, 4))[3] == 0
    palette = Image.new("P", (8, 8))
    palette.putpalette([255, 0, 0, 0, 0, 255])
    assert small(palette, "GIF").getpixel((4, 4))[0] > 240


@pytest.mark.parametrize("name", ["truncated.mp4", "playlist_as.mp4", "zero.jpg", "text_as.jpg"])
def test_broken_file(run_kind, add_item, config, db, name):
    item = add_item(FIXTURES / "hostile" / name)
    run_kind("thumb", item)
    assert error_of(db, item)
    assert not thumb_path(config, item, 1).exists()


def test_damaged_photo_with_a_good_header(run_kind, add_item, db, tmp_path):
    broken = tmp_path / "broken.jpg"
    data = (FIXTURES / "photos/exif_date.jpg").read_bytes()
    broken.write_bytes(data[: len(data) // 2])
    item = add_item(broken)
    run_kind("thumb", item)
    assert error_of(db, item) == "The photo is damaged or is not a photo."


def test_disk_error_is_not_an_error_of_the_photo(run_kind, add_item, db, monkeypatch):
    item = add_item(FIXTURES / "photos/photo.png")

    def fail(*arguments, **options):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(metadata.Image, "open", fail)
    run_kind("thumb", item)
    assert error_of(db, item) is None
    with db.read() as connection:
        assert "Input/output error" in connection.execute("SELECT error FROM jobs").fetchone()["error"]


def test_probe_and_thumb_use_the_same_unchanged_file(run_kind, add_item, config, monkeypatch):
    item = add_item(FIXTURES / "direct/h264_aac.mp4")
    real = thumbs._video_frame

    def replaced_meanwhile(db, file, job):
        frame = real(db, file, job)
        path = Path(file.root, file.rel_path)
        other = path.with_suffix(".new")
        other.write_bytes(b"other content")
        other.replace(path)
        return frame

    monkeypatch.setattr(thumbs, "_video_frame", replaced_meanwhile)
    run_kind("thumb", item)
    assert not thumb_path(config, item, 1).exists()


@pytest.mark.parametrize("kind", ["thumb", "display"])
def test_slow_disk_does_not_hold_up_other_writes(run_kind, add_item, config, db, at_partial_write, kind):
    item = add_item(FIXTURES / "photos/photo.tiff")
    in_time = []

    def add_tag():
        def write():
            with db.write() as connection:
                connection.execute("INSERT INTO tags(name, name_key) VALUES ('a', 'a')")

        thread = threading.Thread(target=write)
        thread.start()
        thread.join(5)
        in_time.append(not thread.is_alive())

    at_partial_write(add_tag)
    run_kind(kind, item)
    assert in_time == [True]
    assert not partial_files(config)


@pytest.mark.parametrize("kind", ["thumb", "display"])
@pytest.mark.parametrize("problem", ["edited", "disk"])
def test_no_partial_file_is_left(
    run_kind, add_item, config, db, monkeypatch, at_partial_write, kind, problem
):
    item = add_item(FIXTURES / "photos/photo.tiff")
    writes = []

    def edit():
        writes.append(kind)
        if problem == "edited":
            with db.write() as connection:
                connection.execute("UPDATE items SET revision = 2")

    def fail(*arguments):
        raise OSError(5, "Input/output error")

    at_partial_write(edit)
    if problem == "disk":
        monkeypatch.setattr(thumbs.os, "replace", fail)
    run_kind(kind, item)
    assert len(writes) == (1 if problem == "edited" else 3)
    assert not partial_files(config)
    with db.read() as connection:
        assert connection.execute("SELECT count(*) FROM cache_entries").fetchone()[0] == 0


def test_display_copy_obeys_the_cache_limit(run_kind, add_item, config, db):
    first, second = (add_item(FIXTURES / "photos/photo.tiff", name) for name in ("1.tiff", "2.tiff"))
    run_kind("display", first)
    with db.read() as connection:
        size = connection.execute("SELECT bytes FROM cache_entries").fetchone()["bytes"]
    small = dataclasses.replace(config, cache_limit_gb=1.5 * size / 10**9)
    jobs = Jobs(db)
    cache = Cache(db, small)
    jobs.register("display", lambda job: make_display(db, small, cache, job))
    with db.write() as connection:
        jobs.enqueue(connection, "display", "display", {"item_id": second, "revision": 1})
    assert jobs.run_next("media")
    with db.read() as connection:
        assert display_copy(connection, config, first) is None
        assert display_copy(connection, config, second)[1].exists()
    assert len(list(config.cache.glob("entry-*"))) == 1


def test_error_goes_away_when_a_later_attempt_succeeds(run_kind, add_item, config, db, monkeypatch):
    problems = [MediaError("Input/output error")]

    def slow(*arguments, real=thumbs.run):
        if problems:
            raise problems.pop()
        return real(*arguments)

    monkeypatch.setattr(thumbs, "run", slow)
    item = add_item(FIXTURES / "direct/h264_aac.mp4")
    run_kind("thumb", item)
    assert not problems
    assert thumb_path(config, item, 1).exists()
    assert error_of(db, item) is None


@pytest.mark.parametrize("content", [b"", bytes(500)])
def test_file_that_a_power_failure_emptied_is_made_again(run_kind, add_item, config, content):
    item = add_item(FIXTURES / "photos/photo.png")
    path = thumb_path(config, item, 1)
    run_kind("thumb", item)
    path.write_bytes(content)
    assert not is_whole(path)
    run_kind("thumb", item)
    assert is_whole(path)
