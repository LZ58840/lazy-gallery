import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from lazy_gallery.jobs import Cancelled, Jobs
from lazy_gallery.library import metadata
from lazy_gallery.library.metadata import original_type, photo_metadata, probe_item, probe_video, remux_type
from lazy_gallery.library.source import ffmpeg_input
from lazy_gallery.media.ffmpeg import MediaError, ProgramStopped, run, safe_input

FIXTURES = Path(os.environ["LG_FIXTURES"])


@pytest.fixture
def zone(monkeypatch):
    """The server is two hours east of UTC."""
    monkeypatch.setenv("TZ", "XXX-2")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def probe(db, add_item, run_jobs):
    """Probes one fixture as a job, and returns the item row."""

    def run_probe(source, name=None):
        item_id = add_item(source, name)
        jobs = Jobs(db)
        jobs.register("probe", lambda job: probe_item(db, job))
        with db.write() as connection:
            jobs.enqueue(connection, "probe", f"probe:{item_id}:1", {"item_id": item_id, "revision": 1})
        run_jobs(jobs)
        with db.read() as connection:
            return connection.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()

    return run_probe


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("exif_date.jpg", (640, 480)),
        ("exif_rotated.jpg", (640, 480)),  # stored as 480x640
        ("photo.png", (640, 480)),
        ("photo.webp", (640, 480)),
        ("photo.gif", (640, 480)),
        ("photo.heic", (640, 480)),
        ("photo.tiff", (640, 480)),
    ],
)
def test_photo_size(probe, name, size):
    row = probe(FIXTURES / "photos" / name)
    assert (row["width"], row["height"], row["error"]) == (*size, None)
    assert row["probe_json"]


def test_photo_date(probe, zone):
    row = probe(FIXTURES / "photos/exif_date.jpg")
    assert (row["taken_at"], row["taken_from"]) == ("2021-06-15T12:30:45", "metadata")
    # Without a date in the file: the time of the file, in the zone of the server.
    row = probe(FIXTURES / "photos/no_exif.jpg")
    assert (row["taken_at"], row["taken_from"]) == ("2020-09-13T14:26:40", "mtime")


@pytest.mark.parametrize("kind", ["JPEG", "TIFF", "WEBP", "PNG", "HEIF"])
def test_rotated_photo_size(kind):
    exif = Image.Exif()
    exif[0x0112] = 6
    file = io.BytesIO()
    Image.new("RGB", (64, 32)).save(file, kind, exif=exif)
    found = photo_metadata(file)
    # In HEIC, the decoder turns the image by its own fields, and EXIF has no effect.
    assert (found.width, found.height) == ((64, 32) if kind == "HEIF" else (32, 64))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2021:06:15 12:30:45\0", "2021-06-15T12:30:45"),
        ("0000:00:00 00:00:00", None),
        ("    :  :     :  :  ", None),
        ("2021:13:15 12:30:45", None),
        (None, None),
        (b"\xff", None),
    ],
)
def test_exif_dates(text, expected):
    assert metadata._exif_time(text) == expected


@pytest.mark.parametrize(
    ("name", "size", "original", "remux", "has_audio"),
    [
        ("direct/h264_aac.mp4", (1280, 720), "video/mp4; {}", "video/mp4; {}", True),
        ("remux/h264_aac.mkv", (1280, 720), "video/x-matroska; {}", "video/mp4; {}", True),
        ("remux/h264_aac.flv", (1280, 720), None, "video/mp4; {}", True),
        ("edge_frame/rotated.mov", (720, 1280), "video/mp4; {}", "video/mp4; {}", True),
        ("mpeg4/mpeg4_mp3.avi", (1280, 720), None, None, True),
        ("edge_timing/silent.avi", (1280, 720), None, None, False),
        ("edge_timing/film_rate.mpg", (1280, 720), None, None, True),
        ("edge_frame/odd_size.avi", (641, 361), None, None, True),
    ],
)
def test_video(probe, name, size, original, remux, has_audio):
    row = probe(FIXTURES / name)
    codecs = 'codecs="avc1.64001F, mp4a.40.2"'
    assert (row["width"], row["height"], row["error"]) == (*size, None)
    assert 9_000 <= row["duration_ms"] <= 11_000
    data = json.loads(row["probe_json"])
    assert original_type(name, data) == (original and original.format(codecs))
    assert remux_type(data) == (remux and remux.format(codecs))
    assert (metadata.main_streams(data)[1] is not None) == has_audio
    assert str(FIXTURES) not in row["probe_json"]


def test_hevc(probe):
    data = json.loads(probe(FIXTURES / "hevc_4k/hevc_4k.mkv")["probe_json"])
    assert remux_type(data).startswith('video/mp4; codecs="hvc1.2.4.L')


def codec(name, **fields):
    return {"codec_type": "video", "codec_name": name, **fields}


AAC = {"codec_type": "audio", "codec_name": "aac", "profile": "LC"}


@pytest.mark.parametrize(
    ("file", "container", "streams", "expected"),
    [
        ("a.mp4", "mov,mp4", [codec("h264", profile="Main", level=40), AAC], "avc1.4D4028, mp4a.40.2"),
        ("a.mp4", "mov,mp4", [codec("h264", profile="Constrained Baseline", level=30)], "avc1.42E01E"),
        ("a.mp4", "mov,mp4", [codec("h264", profile="High", level=-99)], None),
        ("a.mp4", "mov,mp4", [codec("h264", profile="Unheard of", level=40)], None),
        ("a.mp4", "mov,mp4", [codec("hevc", profile="Main", level=120)], "hvc1.1.6.L120.B0"),
        ("a.mp4", "mov,mp4", [codec("hevc", profile="Main", level=93, codec_tag_string="hev1")],
         "hev1.1.6.L93.B0"),
        ("a.mp4", "mov,mp4", [codec("hevc", profile="Rext", level=93)], None),
        ("a.mp4", "mov,mp4", [codec("av1", profile="Main", level=8, pix_fmt="yuv420p10le")], "av01.0.08M.10"),
        ("a.mp4", "mov,mp4", [codec("h264", profile="High", level=31), {**AAC, "profile": "HE-AAC"}],
         "avc1.64001F, mp4a.40.5"),
        ("a.mp4", "mov,mp4", [codec("h264", profile="High", level=31), {**AAC, "codec_name": "mp2"}], None),
        ("a.mp4", "mov,mp4", [codec("mpeg4", profile="Simple Profile", level=1)], None),
        ("a.webm", "matroska,webm", [codec("vp9", profile="Profile 0", level=-99),
         {"codec_type": "audio", "codec_name": "opus"}], "vp9, opus"),
        ("a.webm", "matroska,webm", [codec("vp9", profile="Profile 0", level=31)], "vp09.00.31.08"),
        ("a.webm", "matroska,webm", [codec("h264", profile="High", level=31)], None),
        # The name says MP4, and the content is something else.
        ("a.mp4", "avi", [codec("h264", profile="High", level=31)], None),
    ],
)  # fmt: skip
def test_codec_names(file, container, streams, expected):
    found = original_type(file, {"format": {"format_name": container}, "streams": streams})
    assert (found and found.split("; ")[1]) == (expected and f'codecs="{expected}"')


def test_main_streams():
    cover = {**codec("mjpeg"), "index": 0, "disposition": {"default": 1, "attached_pic": 1}}
    video = {**codec("h264"), "index": 1}
    first = {**AAC, "index": 2, "disposition": {"default": 0}}
    default = {**AAC, "index": 3, "disposition": {"default": 1}}
    assert metadata.main_streams({"streams": [cover, video, first, default]}) == (video, default)
    assert metadata.main_streams({"streams": [cover, first]}) == (None, first)


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ({"creation_time": "2021-06-15T22:30:45.000000Z"}, "2021-06-16T00:30:45"),
        # Apple: the wall clock at the place of the video.
        (
            {
                "creation_time": "2021-06-15T10:30:45Z",
                "com.apple.quicktime.creationdate": "2021-06-15T19:30:45+0900",
            },
            "2021-06-15T19:30:45",
        ),
        ({"creation_time": "1904-01-01T00:00:00.000000Z"}, None),
        ({"creation_time": "1970-01-01T00:00:00.000000Z"}, None),
        ({"creation_time": "yesterday"}, None),
        ({}, None),
    ],
)
def test_video_dates(zone, tags, expected):
    probe = {"format": {"tags": tags}, "streams": [codec("h264", width=1, height=1)]}
    assert metadata.video_metadata(probe).taken_at == expected


@pytest.mark.parametrize("name", ["truncated.mp4", "zero.jpg", "text_as.jpg"])
def test_broken_file_gets_an_error(probe, db, name):
    row = probe(FIXTURES / "hostile" / name)
    assert row["error"]
    assert str(FIXTURES) not in row["error"]
    assert row["probe_json"] is None
    with db.read() as connection:
        assert connection.execute("SELECT state FROM jobs").fetchone()["state"] == "failed"


def test_disguised_playlist_is_rejected(tmp_path):
    folder = tmp_path / "media"
    shutil.copytree(FIXTURES / "hostile", folder)
    hls = folder / "playlist_as.mp4"
    concat = folder / "concat.mp4"
    concat.write_text("ffconcat version 1.0\nfile playlist_target.ts\n")
    never = threading.Event()
    show = ["ffprobe", "-loglevel", "error", "-show_entries", "stream=codec_name"]
    # Both work without the limits of safe_input(). ffmpeg finds the concat list by itself.
    assert b"h264" in run([*show, "-i", str(concat)], never, 30)
    assert b"h264" in run([*show, "-f", "hls", "-allowed_extensions", "ALL", "-i", str(hls)], never, 30)
    for path in (hls, concat):
        with pytest.raises(MediaError):
            probe_video(ffmpeg_input(folder, path.name), never)
    with pytest.raises(MediaError):  # also when the format is given
        run([*show, "-f", "hls", *safe_input(ffmpeg_input(folder, hls.name))], never, 30)


@pytest.mark.parametrize(
    "name", ["-i.mp4", "a;b.mp4", "$(x).mp4", "%d.mp4", "a\nb.mp4", "a: b.mp4", "file:x.mp4"]
)
def test_hostile_filenames(tmp_path, name):
    shutil.copyfile(FIXTURES / "direct/h264_aac.mp4", tmp_path / name)
    found = probe_video(ffmpeg_input(tmp_path, name), threading.Event())
    assert found["streams"][0]["codec_name"] == "h264"
    assert [path.name for path in tmp_path.iterdir()] == [name]


def test_changed_file_is_discarded(db, add_item, run_jobs, monkeypatch):
    jobs = Jobs(db)
    jobs.register("probe", lambda job: probe_item(db, job))
    real = metadata.photo_metadata
    changes = {
        "size": lambda path, item: path.write_bytes(b"x"),
        "time": lambda path, item: os.utime(path, ns=(1, 1)),
        "deleted": lambda path, item: path.unlink(),
        "revision": lambda path, item: write(db, "UPDATE items SET revision = 2 WHERE id = ?", item),
        "missing": lambda path, item: write(db, "UPDATE files SET present = 0 WHERE item_id = ?", item),
        "removed": lambda path, item: write(db, "UPDATE folders SET active = 0 WHERE ? > 0", item),
    }
    for name, change in changes.items():
        write(db, "UPDATE folders SET active = 1 WHERE ? > 0", 1)
        item_id = add_item(FIXTURES / "photos/exif_date.jpg", f"{name}.jpg")
        with db.read() as connection:
            row = connection.execute(
                """SELECT path || '/' || rel_path FROM files JOIN folders ON folders.id = folder_id
                   WHERE item_id = ?""",
                (item_id,),
            ).fetchone()

        def changed_meanwhile(handle, change=change, path=Path(row[0]), item_id=item_id):
            found = real(handle)
            change(path, item_id)
            return found

        monkeypatch.setattr(metadata, "photo_metadata", changed_meanwhile)
        with db.write() as connection:
            jobs.enqueue(connection, "probe", "probe", {"item_id": item_id, "revision": 1})
        run_jobs(jobs)
        with db.read() as connection:
            item = connection.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            assert (item["width"], item["probe_json"], item["error"]) == (None, None, None), name
            assert connection.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0


def write(db, sql, *values):
    with db.write() as connection:
        connection.execute(sql, values)


def test_too_many_pixels(monkeypatch):
    file = io.BytesIO()
    Image.new("1", (300, 200)).save(file, "PNG")
    monkeypatch.setattr(metadata, "MAX_PIXELS", 59_999)
    with pytest.raises(MediaError, match="200 megapixels"):
        photo_metadata(file)
    # Pillow has its own, higher limit. Its error gives the same message.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 20_000)
    with pytest.raises(MediaError, match="200 megapixels"):
        photo_metadata(file)


def test_other_photo_formats_are_refused():
    file = io.BytesIO()
    Image.new("RGB", (8, 8)).save(file, "EPS")
    with pytest.raises(MediaError):
        photo_metadata(file)


def test_run_stops_the_program():
    cancelled = threading.Event()
    threading.Timer(0.3, cancelled.set).start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        run(["sleep", "30"], cancelled, 30)
    with pytest.raises(ProgramStopped, match="too long"):
        run(["sleep", "30"], threading.Event(), 0.1)
    assert time.monotonic() - started < 5


def test_only_a_signal_is_not_a_fault_of_the_file():
    with pytest.raises(ProgramStopped):
        run(["bash", "-c", "kill -KILL $$"], threading.Event(), 10)
    with pytest.raises(MediaError) as error:
        run(["bash", "-c", "exit 1"], threading.Event(), 10)
    assert error.type is MediaError


def test_background_program_has_low_priority():
    command = ["bash", "-c", "sleep 0.2; ps -o ni= -p $$ 2>/dev/null || cut -d' ' -f19 /proc/$$/stat"]
    assert int(run(command, threading.Event(), 10)) == 10
    assert int(run(command, threading.Event(), 10, background=False)) == 0


def test_local_time(zone):
    stamp = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC).timestamp()
    assert metadata.local_time(int(stamp * 10**9) + 999_999_999) == "2020-01-01T02:00:00"
    assert metadata.local_time(2**80) == "1970-01-01T00:00:00"


def test_error_goes_away_when_a_later_attempt_succeeds(db, probe, monkeypatch):
    problems = [MediaError("Input/output error")]

    def slow(*arguments, real=probe_video):
        if problems:
            raise problems.pop()
        return real(*arguments)

    monkeypatch.setattr(metadata, "probe_video", slow)
    item = probe(FIXTURES / "mpeg4/mpeg4_mp3.avi")
    assert not problems
    assert item["error"] is None
    assert item["probe_json"]


def test_probe_keeps_the_error_of_the_thumbnail(db, add_item, probe, monkeypatch):
    """The header of a damaged photo can be fine."""

    def damaged_meanwhile(handle, real=photo_metadata):
        write(db, "UPDATE items SET error = 'The photo is damaged.'")
        return real(handle)

    monkeypatch.setattr(metadata, "photo_metadata", damaged_meanwhile)
    assert probe(FIXTURES / "photos/exif_date.jpg")["error"] == "The photo is damaged."


def test_large_photo_file_is_refused_before_it_is_decoded(tmp_path, monkeypatch):
    large = tmp_path / "large.heic"
    with large.open("wb") as file:
        file.truncate(metadata.MAX_PHOTO_BYTES + 1)
    monkeypatch.setattr(metadata.Image, "open", lambda *arguments, **options: pytest.fail("decoded"))
    with large.open("rb") as file, pytest.raises(MediaError, match="500 MB"):
        photo_metadata(file)


@pytest.mark.parametrize("limit", ["LARGE_PIXELS", "LARGE_BYTES"])
def test_one_large_photo_at_a_time(monkeypatch, limit):
    small, large = io.BytesIO(), io.BytesIO()
    Image.new("RGB", (8, 8)).save(small, "PNG", compress_level=0)
    Image.new("RGB", (80, 80)).save(large, "PNG", compress_level=0)
    monkeypatch.setattr(metadata, limit, 1000)
    done = threading.Event()
    thread = threading.Thread(target=lambda: (photo_metadata(large), done.set()))
    with metadata.open_photo(io.BytesIO(large.getvalue())):
        thread.start()
        photo_metadata(small)
        assert not done.wait(0.2)
    assert done.wait(10)
    thread.join()


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux can tie a program to its parent")
def test_programs_end_with_a_killed_server():
    code = (
        "import threading; from lazy_gallery.media.ffmpeg import run\n"
        "command = ['bash', '-c', 'echo $$ >&2; exec sleep 60 2>&-']\n"
        "import lazy_gallery.media.ffmpeg as ffmpeg, subprocess\n"
        "real = subprocess.Popen\n"
        "def popen(*arguments, **options):\n"
        "    process = real(*arguments, **options); print(process.pid, flush=True); return process\n"
        "ffmpeg.subprocess.Popen = popen\n"
        "work = threading.Thread(target=run, args=(command, threading.Event(), 60)); work.start()\n"
    )
    server = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    child = int(server.stdout.readline())
    command = Path(f"/proc/{child}/cmdline")
    deadline = time.monotonic() + 10
    while not command.read_bytes().startswith(b"sleep"):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    server.kill()
    server.communicate()
    while command.exists() and command.read_bytes():
        assert time.monotonic() < deadline, "the program goes on"
        time.sleep(0.01)
