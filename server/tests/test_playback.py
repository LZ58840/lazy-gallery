"""Conversions with the real ffmpeg. A small program in front of it can slow it down or break it."""

import asyncio
import dataclasses
import itertools
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import pytest

from lazy_gallery.media import cache as cache_module
from lazy_gallery.media import playback as playback_module
from lazy_gallery.media.ffmpeg import Timeline, hls_command, hls_preroll

FIXTURES = Path(os.environ["LG_FIXTURES"])
AVI = FIXTURES / "mpeg4/mpeg4_mp3.avi"  # 10 seconds, 3 segments
MKV = FIXTURES / "remux/h264_aac.mkv"
FLV = FIXTURES / "remux/h264_aac.flv"


@pytest.fixture
def config(config):
    return dataclasses.replace(config, stall_seconds=20)


@pytest.fixture
def server(app):
    """The app with its workers. The schedule does not run, so there are no scans."""
    app.state.jobs.start()
    app.state.playback.start()
    yield app.state
    app.state.playback.stop()
    app.state.jobs.stop()
    assert not processes(app.state.config.home)


@pytest.fixture
def fake_ffmpeg(tmp_path, monkeypatch):
    """fake_ffmpeg("sleep 2") runs these shell lines before the real ffmpeg, which is "$real"."""

    def install(lines):
        folder = tmp_path / "bin"
        folder.mkdir(exist_ok=True)
        script = folder / "ffmpeg.new"
        script.write_text(f'#!{shutil.which("bash")}\nreal={REAL}\n{lines}\n"$real" "$@"\n')
        script.chmod(0o755)
        script.replace(folder / "ffmpeg")
        monkeypatch.setenv("PATH", f"{folder}:{PATH}")

    return install


PATH = os.environ["PATH"]
REAL = shutil.which("ffmpeg")


def processes(home):
    """The process ids of every program that works in the cache of this app, also behind the fake."""
    found = []
    for process in Path("/proc").iterdir():
        try:
            if process.name.isdigit() and Path(os.readlink(process / "cwd")).is_relative_to(home / "cache"):
                found.append(int(process.name))
        except OSError:
            pass  # another user, or it has ended
    return found


def wait(condition, seconds=30):
    end = time.monotonic() + seconds
    while not (result := condition()):
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)
    return result


def play(client, item, mode="hls", start=0, prepare=False, expect=201):
    answer = client.post(
        f"/api/items/{item}/playback", json={"mode": mode, "start_seconds": start, "prepare": prepare}
    )
    assert answer.status_code == expect, answer.text
    return answer.json() if expect == 201 else answer.json()["error"]


def segment(client, player, number):
    return client.get(f"/api/playback/{player['token']}/{number}.ts")


def state(client, player):
    return client.get(f"/api/playback/{player['token']}").json()


def end(client, player):
    assert client.delete(f"/api/playback/{player['token']}").status_code == 204


def rows(db, sql):
    with db.read() as connection:
        return [dict(row) for row in connection.execute(sql)]


def ffprobe(path, *arguments):
    command = ["ffprobe", "-v", "error", "-of", "json", *arguments, str(path)]
    return json.loads(subprocess.run(command, check=True, capture_output=True).stdout)


def stream_hashes(path):
    command = ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-map", "0:a", "-c", "copy"]
    output = subprocess.run([*command, "-f", "streamhash", "-"], check=True, capture_output=True, text=True)
    return output.stdout.split()


# Remux


@pytest.mark.parametrize("source", [MKV, FLV])
def test_remux_keeps_stream_hashes(server, client, add_item, tmp_path, source):
    player = play(client, add_item(source), "remux")
    assert player["url"] == f"/api/playback/{player['token']}/video.mp4"
    assert re.fullmatch("[0-9a-f]{32}", player["token"])
    wait(lambda: state(client, player)["state"] == "ready")
    answer = client.get(player["url"])
    assert (answer.status_code, answer.headers["content-type"]) == (200, "video/mp4")
    copy = tmp_path / "copy.mp4"
    copy.write_bytes(answer.content)
    assert stream_hashes(copy) == stream_hashes(source)
    assert answer.content.index(b"moov") < answer.content.index(b"mdat")
    part = client.get(player["url"], headers={"Range": "bytes=100-199"})
    assert (part.status_code, part.content) == (206, answer.content[100:200])
    assert rows(server.db, "SELECT state, bytes, reserved_bytes FROM cache_entries") == [
        {"state": "complete", "bytes": len(answer.content), "reserved_bytes": 0}
    ]


def test_remuxed_hevc_has_the_tag_for_apple(server, client, add_item, tmp_path):
    player = play(client, add_item(FIXTURES / "hevc_4k/hevc_4k.mkv"), "remux")
    wait(lambda: state(client, player)["state"] == "ready")
    copy = tmp_path / "copy.mp4"
    copy.write_bytes(client.get(player["url"]).content)
    assert ffprobe(copy, "-show_streams")["streams"][0]["codec_tag_string"] == "hvc1"


def test_remux_is_shared_and_kept(server, client, add_item, fake_ffmpeg):
    fake_ffmpeg("sleep 1")
    item = add_item(MKV)
    first, second = play(client, item, "remux"), play(client, item, "remux")
    assert len(rows(server.db, "SELECT id FROM jobs")) == 1
    early = client.get(first["url"])
    assert (early.status_code, early.json()["error"]["code"]) == (503, "not_ready")
    end(client, first)
    wait(lambda: state(client, second)["state"] == "ready")
    end(client, second)
    wait(lambda: not rows(server.db, "SELECT id FROM jobs"))
    fake_ffmpeg("exit 1")
    assert play(client, item, "remux")["state"] == "ready"  # a replay needs no job


def test_remux_stops_with_its_last_viewer(server, client, add_item, fake_ffmpeg):
    fake_ffmpeg("sleep 30")
    player = play(client, add_item(MKV), "remux")
    wait(lambda: processes(server.config.home))
    end(client, player)
    wait(lambda: not processes(server.config.home), 5)
    wait(lambda: not rows(server.db, "SELECT id FROM jobs"))
    assert not rows(server.db, "SELECT id FROM cache_entries")
    assert client.get(player["url"]).status_code == 404


def test_retry_stops_when_an_older_viewer_leaves_last(server, client, add_item, fake_ffmpeg):
    """The first viewer saw a failure. The second one started the work again, and left."""
    item = add_item(MKV)
    fake_ffmpeg("exit 1")
    first = play(client, item, "remux")
    failed(client, first)
    fake_ffmpeg("sleep 60")
    second = play(client, item, "remux")
    wait(lambda: processes(server.config.home))
    end(client, second)
    end(client, first)
    wait(lambda: not processes(server.config.home), 5)
    assert not server.playback._runs


def test_what_cannot_be_played(server, client, add_item):
    avi, photo = add_item(AVI), add_item(AVI, "photo.jpg")
    broken = add_item(FIXTURES / "hostile/truncated.mp4")
    playlist = add_item(FIXTURES / "hostile/playlist_as.mp4")
    assert play(client, avi, "remux", expect=422)["code"] == "unsupported"
    for item in (photo, broken, playlist):
        assert play(client, item, expect=422)["code"] == "unsupported"
    assert play(client, 999, expect=404)["code"] == "not_found"
    for body in ({}, {"mode": "direct"}, {"mode": "hls", "start_seconds": -1}):
        assert client.post(f"/api/items/{avi}/playback", json=body).status_code == 422
    assert not rows(server.db, "SELECT id FROM jobs UNION ALL SELECT id FROM cache_entries")


# HLS


EDGES = {
    "mpeg4/mpeg4_mp3.avi": 3,
    "edge_timing/film_rate.mpg": 3,
    "edge_timing/vfr.mkv": 3,
    "edge_timing/long_audio.mkv": 3,
    "edge_timing/silent.avi": 3,
    "edge_frame/odd_size.avi": 3,
    "edge_frame/rotated.mov": 3,
    "hevc_4k/hevc_4k.mkv": 2,
}


@pytest.mark.parametrize("name", EDGES)
def test_transcode(server, client, add_item, tmp_path, name):
    """The playlist is complete, each segment is there, and they join without a gap."""
    player = play(client, add_item(FIXTURES / name))
    playlist = client.get(player["url"])
    assert playlist.headers["content-type"] == "application/vnd.apple.mpegurl"
    lines = playlist.text.splitlines()
    assert (lines[0], lines[-1]) == ("#EXTM3U", "#EXT-X-ENDLIST")
    lengths = [float(line[8:-1]) for line in lines if line.startswith("#EXTINF:")]
    assert [line for line in lines if line.endswith(".ts")] == [f"{n}.ts" for n in range(EDGES[name])]
    whole = tmp_path / "whole.ts"
    with whole.open("wb") as file:
        for number in range(EDGES[name]):
            answer = segment(client, player, number)
            assert (answer.status_code, answer.headers["content-type"]) == (200, "video/mp2t")
            file.write(answer.content)
    assert segment(client, player, EDGES[name]).status_code == 404
    found = ffprobe(whole, "-show_streams", "-show_packets")
    video = next(stream for stream in found["streams"] if stream["codec_type"] == "video")
    assert (video["codec_name"], video["pix_fmt"], video["profile"]) == ("h264", "yuv420p", "High")
    assert max(video["width"], video["height"]) <= 1920
    assert (video["height"] > video["width"]) == ("rotated" in name)
    times = [float(packet["pts_time"]) for packet in found["packets"] if packet["codec_type"] == "video"]
    frame = float(1 / Fraction(video["r_frame_rate"]))
    assert times[0] == pytest.approx(0, abs=0.001)
    assert all(b - a == pytest.approx(frame, abs=0.002) for a, b in itertools.pairwise(times))
    assert times[-1] + frame == pytest.approx(sum(lengths), abs=0.01)
    assert ("silent" in name) == (len(found["streams"]) == 1)
    wait(lambda: rows(server.db, "SELECT state FROM cache_entries") == [{"state": "complete"}])
    (entry,) = rows(server.db, "SELECT bytes, reserved_bytes FROM cache_entries")
    assert entry == {"bytes": whole.stat().st_size, "reserved_bytes": 0}
    wait(lambda: not rows(server.db, "SELECT id FROM jobs"))
    assert play(client, 1)["state"] == "ready"
    assert not rows(server.db, "SELECT id FROM jobs")  # a replay needs no job


@pytest.fixture(scope="module")
def interlaced(tmp_path_factory):
    path = tmp_path_factory.mktemp("interlaced") / "interlaced.mpg"
    source = "testsrc2=size=720x576:rate=50:duration=10,tinterlace=interleave_top,setfield=tff"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-f", "lavfi", "-i", "sine=duration=10"]
    options = ["-c:v", "mpeg2video", "-flags", "+ildct+ilme", "-b:v", "8M", "-bf", "2", "-g", "15"]
    subprocess.run([*command, *options, str(path)], check=True)
    return path


@pytest.mark.parametrize("name", [*EDGES, "interlaced"])
def test_restarted_run_makes_the_same_segment(request, tmp_path, name):
    """A run that starts at segment 1 joins the segments of a run that started at 0."""
    source = request.getfixturevalue("interlaced") if name == "interlaced" else FIXTURES / name
    probe = ffprobe(source, "-show_streams", "-show_format")
    streams = {stream["codec_type"]: stream for stream in reversed(probe["streams"])}
    video, audio = streams["video"], streams.get("audio")
    if name == "interlaced":
        assert video["field_order"] in ("tt", "tb")
    timeline = Timeline.of(video, Fraction(probe["format"]["duration"]))
    pictures_end = float(video.get("duration", 6 if "long_audio" in name else math.inf))
    results = []
    for first in (0, 1):
        folder = tmp_path / str(first)
        folder.mkdir()
        command = hls_command(
            f"file:{source}",
            video,
            audio,
            timeline,
            first,
            preroll=hls_preroll(probe["format"]["format_name"]),
            video_end=pictures_end,
            encoder="libx264",
        )
        assert ("bwdif" in " ".join(command)) == (name == "interlaced")
        subprocess.run(command, cwd=folder, check=True)
        assert len(list(folder.glob("*.ts"))) == timeline.count - first
        results.append(folder / "1.ts")
    starts = []
    for path in results:
        packets = ffprobe(path, "-show_packets")["packets"]
        kinds = {kind: [p for p in packets if p["codec_type"] == kind] for kind in ("video", "audio")}
        starts.append([float(found[0]["pts_time"]) for found in kinds.values() if found])
        assert "K" in kinds["video"][0]["flags"]
    # The time of a segment is its place in the whole video, up to one frame.
    assert starts[1][0] == pytest.approx(4, abs=float(1 / timeline.rate))
    assert starts[0] == pytest.approx(starts[1], abs=0.001)
    if audio:
        assert abs(starts[1][0] - starts[1][1]) < 0.08
    compare = ["ffmpeg", "-v", "info", "-i", str(results[0]), "-i", str(results[1])]
    output = subprocess.run([*compare, "-lavfi", "psnr", "-f", "null", "-"], capture_output=True, text=True)
    assert float(re.search(r"min:([\d.]+|inf)", output.stderr)[1]) > 30


def test_seek_moves_the_run(server, client, add_item, fake_ffmpeg):
    fake_ffmpeg('case "$*" in *" -start_number 0 "*) sleep 30;; esac')
    item = add_item(FIXTURES / "edge_timing/silent.avi")
    player = play(client, item)
    reserved = rows(server.db, "SELECT reserved_bytes FROM cache_entries")
    # Four segments ahead are worth a wait. This video is too short for that, so move the limit.
    wait(lambda: processes(server.config.home))
    playback_module.WAIT_AHEAD, before = 0, playback_module.WAIT_AHEAD
    try:
        assert segment(client, player, 2).status_code == 200
    finally:
        playback_module.WAIT_AHEAD = before
    wait(lambda: not processes(server.config.home), 5)
    assert rows(server.db, "SELECT reserved_bytes FROM cache_entries") == reserved
    assert not (server.playback.find(player["token"]).video.folder / "0.ts").exists()


def test_start_at_a_position(server, client, add_item):
    player = play(client, add_item(AVI), start=9)
    wait(lambda: state(client, player)["state"] == "ready")
    folder = server.playback.find(player["token"]).video.folder
    assert not (folder / "0.ts").exists()
    assert segment(client, player, 0).status_code == 200
    # This run stops where the other one began.
    wait(lambda: rows(server.db, "SELECT state FROM cache_entries") == [{"state": "complete"}])


def test_two_sessions_do_not_stop_each_other(server, client, add_item, fake_ffmpeg):
    """The second player waits for the run of the first. When that one ends, it starts its own."""
    fake_ffmpeg('[ -e "$LG_FAST" ] || sleep 60')
    fast = server.config.home / "fast"
    os.environ["LG_FAST"] = str(fast)
    item = add_item(AVI)
    first, second = play(client, item), play(client, item, start=5)
    (video,) = {server.playback.find(player["token"]).video for player in (first, second)}
    assert [run.next for run in video.runs] == [0]
    wait(lambda: processes(server.config.home))
    with ThreadPoolExecutor() as pool:
        answer = pool.submit(segment, client, second, 1)
        time.sleep(0.3)
        assert not answer.done()
        fast.touch()
        end(client, first)
        assert answer.result(30).status_code == 200
    assert state(client, second)["state"] == "ready"


def test_two_positions_have_two_runs(server, client, add_item, fake_ffmpeg, monkeypatch):
    monkeypatch.setattr(playback_module, "WAIT_AHEAD", 0)
    fake_ffmpeg("sleep 0.5")
    item = add_item(AVI)
    first, second = play(client, item), play(client, item, start=9)
    assert len(rows(server.db, "SELECT id FROM jobs")) == 2
    with ThreadPoolExecutor() as pool:
        answers = [pool.submit(segment, client, *wanted) for wanted in ((first, 0), (second, 2))]
        assert [answer.result(30).status_code for answer in answers] == [200, 200]


def test_newest_request_wins(server, client, add_item, fake_ffmpeg, monkeypatch):
    """An older request must not take the run back. It ends when no run comes near it."""
    monkeypatch.setattr(playback_module, "WAIT_AHEAD", 0)
    fake_ffmpeg('case "$*" in *" -start_number 0 "*) sleep 60;; esac')
    player = play(client, add_item(AVI))
    with ThreadPoolExecutor() as pool:
        old = pool.submit(segment, client, player, 0)
        wait(lambda: server.playback.find(player["token"]).asked == 1)
        assert segment(client, player, 2).status_code == 200
        answer = old.result(10)
    assert (answer.status_code, answer.json()["error"]["code"]) == (503, "superseded")


def test_waiting_request_ends_with_its_client(server, client, add_item, fake_ffmpeg):
    """It holds no thread, does not keep the session alive, and starts nothing."""
    fake_ffmpeg("sleep 60")
    player = play(client, add_item(AVI))
    session = server.playback.find(player["token"]).session
    left = threading.Event()

    async def gone():
        return left.is_set()

    async def many():
        waiting = [asyncio.create_task(server.playback.segment(player["token"], 1, gone)) for _ in range(60)]
        await asyncio.sleep(1)
        seen = session.seen
        await asyncio.sleep(1)
        assert session.seen == seen
        # The thread pool has 40 threads. It is still free.
        assert (await asyncio.to_thread(state, client, player))["state"] == "running"
        end_of_run = asyncio.to_thread(server.playback._stop, server.playback.find(player["token"]).run)
        left.set()
        await end_of_run
        return await asyncio.gather(*waiting, return_exceptions=True)

    codes = {error.code for error in asyncio.run(many())}
    assert codes == {"superseded"}
    wait(lambda: not processes(server.config.home), 5)
    assert not rows(server.db, "SELECT id FROM jobs WHERE state <> 'cancelled'")


def test_idle_run_stops_and_the_session_continues(server, client, add_item, fake_ffmpeg):
    now = [time.time()]
    server.playback._cache.clock = lambda: now[0]
    fake_ffmpeg("sleep 2")
    player = play(client, add_item(AVI))
    wait(lambda: processes(server.config.home))
    now[0] += 61
    wait(lambda: not processes(server.config.home), 5)
    wait(lambda: not rows(server.db, "SELECT id FROM jobs"))
    assert segment(client, player, 0).status_code == 200
    now[0] += 299
    assert client.post(f"/api/playback/{player['token']}/heartbeat").status_code == 204
    now[0] += 301
    for method, path in (("POST", "/heartbeat"), ("POST", "/activate"), ("GET", ""), ("GET", "/0.ts")):
        assert client.request(method, f"/api/playback/{player['token']}{path}").status_code == 404
    wait(lambda: not server.playback._players, 10)


def test_playback_job_limit(server, client, add_item, fake_ffmpeg):
    fake_ffmpeg("sleep 60")
    items = [add_item(AVI, f"{n}.avi") for n in range(4)]
    players = [play(client, item) for item in items[:3]]
    entries = rows(server.db, "SELECT * FROM cache_entries")
    refused = play(client, items[3], expect=503)
    assert refused["code"] == "server_busy"
    assert rows(server.db, "SELECT * FROM cache_entries") == entries
    joined = play(client, items[0])  # needs no job of its own
    end(client, joined)
    end(client, players[0])
    play(client, items[3])


# Failures


def failed(client, player):
    return wait(lambda: (found := state(client, player))["state"] == "failed" and found["error"])


@pytest.mark.parametrize("mode", ["hls", "remux"])
def test_failure_is_reported_once(server, client, add_item, fake_ffmpeg, mode):
    fake_ffmpeg(f'echo x >> {server.config.home}/starts; echo "/secret/path: No picture" >&2; exit 1')
    item = add_item(MKV)
    player = play(client, item, mode)
    error = failed(client, player)
    assert error == {
        "code": "conversion_failed",
        "message": "The video could not be converted. No picture",
    }
    for _ in range(3):
        answer = segment(client, player, 0) if mode == "hls" else client.get(player["url"])
        assert (answer.status_code, answer.json()["error"]) == (500, error)
    assert (server.config.home / "starts").read_text() == "x\n"  # not again and again
    wait(lambda: rows(server.db, "SELECT state FROM jobs") == [{"state": "failed"}])
    fake_ffmpeg("")
    again = play(client, item, mode)
    wait(lambda: state(client, again)["state"] == "ready")
    wait(lambda: not rows(server.db, "SELECT state FROM jobs"))


@pytest.mark.parametrize("mode", ["hls", "remux"])
def test_stalled_conversion_fails(app, client, add_item, fake_ffmpeg, mode, request):
    object.__setattr__(app.state.config, "stall_seconds", 1)
    request.getfixturevalue("server")
    fake_ffmpeg("echo out_time_us=5 > progress.txt; touch part; sleep 60")
    player = play(client, add_item(MKV), mode)
    assert "no progress" in failed(client, player)["message"]
    assert not processes(app.state.config.home)


def test_slow_conversion_does_not_stall(app, client, add_item, fake_ffmpeg, request):
    """The end of a remux: ffmpeg rewrites the file and reports nothing. The size stays the same."""
    object.__setattr__(app.state.config, "stall_seconds", 1)
    request.getfixturevalue("server")
    fake_ffmpeg("for i in 1 2 3 4 5 6; do echo $i > part; sleep 0.5; done")
    player = play(client, add_item(MKV), "remux")
    wait(lambda: state(client, player)["state"] == "ready")


def test_disk_gets_full_during_a_conversion(server, client, add_item, fake_ffmpeg, monkeypatch):
    monkeypatch.setattr(playback_module, "CLOCK_SECONDS", 0.2)
    free = [cache_module.MIN_FREE * 10]
    server.playback._cache._free_space = lambda: free[0]
    fake_ffmpeg('case "$*" in *" -start_number 1 "*) sleep 60;; esac')
    monkeypatch.setattr(playback_module, "WAIT_AHEAD", 0)
    player = play(client, add_item(AVI))
    assert segment(client, player, 0).status_code == 200
    wait(lambda: not server.playback._runs)
    shutil.rmtree(server.playback.find(player["token"]).video.folder)
    server.playback.find(player["token"]).video.folder.mkdir()
    with ThreadPoolExecutor() as pool:
        answer = pool.submit(segment, client, player, 1)
        wait(lambda: processes(server.config.home))
        free[0] = 10**9
        refused = answer.result(10)
    assert (refused.status_code, refused.json()["error"]["code"]) == (507, "disk_full")
    assert state(client, player)["error"]["code"] == "disk_full"


def test_changed_source_ends_the_conversion(server, client, add_item, tmp_path, fake_ffmpeg):
    fake_ffmpeg("sleep 1")
    player = play(client, add_item(AVI))
    wait(lambda: processes(server.config.home))
    with (tmp_path / "media" / AVI.name).open("ab") as file:
        file.write(b"more")
    assert "has changed" in failed(client, player)["message"]
    assert not (server.playback.find(player["token"]).video.folder / "0.ts").exists()


def test_unknown_length_is_measured(server, client, add_item, tmp_path):
    """A recording of a browser does not tell its length."""
    stream = tmp_path / "stream.mkv"
    with stream.open("wb") as file:  # to a pipe, ffmpeg cannot go back and write the length
        command = ["ffmpeg", "-v", "error", "-i", str(MKV), "-c", "copy", "-f", "matroska", "-live", "1", "-"]
        file.write(subprocess.run(command, check=True, capture_output=True).stdout)
    assert "duration" not in ffprobe(stream, "-show_format")["format"]
    item = add_item(stream)
    player = play(client, item)
    assert client.get(player["url"]).text.count("#EXTINF") == 3
    assert client.get(f"/api/items/{item}").json()["duration_ms"] == pytest.approx(10_000, abs=100)
    assert segment(client, player, 2).status_code == 200


# Changes of the library


def test_session_survives_merge(server, client, add_item, fake_ffmpeg):
    """Both items convert when they merge. Each player continues, also after a seek."""
    from lazy_gallery.library.identity import Merge
    from lazy_gallery.library.scan import merge_items, refresh_items

    fake_ffmpeg("sleep 1")
    survivor, merged = add_item(MKV, "a.mkv"), add_item(MKV, "b.mkv")
    players = [play(client, survivor), play(client, merged)]
    copying = play(client, merged, "remux")
    with server.db.write() as connection:
        merge_items(connection, server.jobs, Merge(survivor_id=survivor, merged_id=merged))
        refresh_items(connection, [survivor], "2026-01-01T00:00:00Z")
    for player in players:
        assert segment(client, player, 0).status_code == 200
    wait(lambda: state(client, copying)["state"] == "ready")
    assert client.get(copying["url"]).status_code == 200
    # The entry that lost waits for its session. A new run finds the source through the survivor.
    folder = server.playback.find(players[1]["token"]).video.folder
    wait(lambda: not server.playback._runs)
    (folder / "2.ts").unlink()
    assert segment(client, players[1], 2).status_code == 200
    assert play(client, merged)["state"] == "ready"  # the old id gives the survivor
    states = {row["state"] for row in rows(server.db, "SELECT state FROM cache_entries WHERE kind = 'hls'")}
    assert states == {"complete", "deleting"}
    end(client, players[1])
    assert not folder.exists()


def test_removed_folder_ends_the_session(server, client, add_item):
    player = play(client, add_item(AVI))
    assert segment(client, player, 0).status_code == 200
    assert client.delete("/api/folders/1").status_code == 200
    assert segment(client, player, 0).status_code == 404
    assert play(client, 1, expect=404)["code"] == "not_found"
    assert not server.playback._players


def test_no_process_is_left_after_a_stop(app, client, add_item, fake_ffmpeg):
    fake_ffmpeg("sleep 60 & wait $!")
    app.state.jobs.start()
    app.state.playback.start()
    play(client, add_item(AVI, "a.avi"))
    play(client, add_item(MKV), "remux")
    wait(lambda: len(processes(app.state.config.home)) >= 2)
    app.state.playback.stop()
    app.state.jobs.stop()
    assert not processes(app.state.config.home)
    assert not rows(app.state.db, "SELECT id FROM jobs WHERE state = 'running'")


def test_session_ends_although_its_job_could_not_be_cancelled(
    server, client, add_item, fake_ffmpeg, monkeypatch
):
    fake_ffmpeg("sleep 60")
    player = play(client, add_item(AVI))
    problems = [sqlite3.OperationalError("database or disk is full")]

    def cancel(connection, key, real=server.jobs.cancel):
        if problems:
            raise problems.pop()
        real(connection, key)

    monkeypatch.setattr(server.jobs, "cancel", cancel)
    with pytest.raises(sqlite3.OperationalError):
        server.playback.close(player["token"])
    server.playback.close(player["token"])  # the clock tries again
    assert not server.playback._cache._sessions
    assert rows(server.db, "SELECT reserved_bytes FROM cache_entries") == [{"reserved_bytes": 0}]


@pytest.mark.parametrize(
    ("seconds", "code"),
    [("5000000000", "unsupported"), ("nan", "unsupported"), ("100000", "video_too_large")],
)
def test_false_length_is_refused_before_the_timeline(
    server, client, add_item, db, monkeypatch, seconds, code
):
    item = add_item(AVI)
    play(client, item)
    probe = json.loads(rows(db, "SELECT probe_json FROM items")[0]["probe_json"])
    probe["format"]["duration"] = seconds
    with db.write() as connection:
        connection.execute("UPDATE items SET probe_json = ?", (json.dumps(probe),))
    monkeypatch.setattr(Timeline, "of", lambda *arguments: pytest.fail("made a timeline"))
    assert play(client, item, expect=507 if code == "video_too_large" else 422)["code"] == code


def test_one_length_is_measured_at_a_time(server, client, add_item, db, monkeypatch):
    item = add_item(AVI)
    play(client, item)
    probe = json.loads(rows(db, "SELECT probe_json FROM items")[0]["probe_json"])
    del probe["format"]["duration"]
    with db.write() as connection:
        connection.execute("UPDATE items SET duration_ms = NULL, probe_json = ?", (json.dumps(probe),))
    started, release = threading.Event(), threading.Event()

    def slow(*arguments):
        started.set()
        assert release.wait(10)
        return 10.0

    monkeypatch.setattr(playback_module, "last_time", slow)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(play, client, item)
        assert started.wait(10)
        try:
            assert play(client, item, expect=503)["code"] == "server_busy"
        finally:
            release.set()
        assert first.result()
