"""Throwaway spike (plan step 0.4): HLS with a precomputed playlist and ffmpeg restarts.

python server.py --cache DIR --hlsjs PATH/hls.min.js [--host 0.0.0.0] [--port 8123] [--preset veryfast] FILE_OR_DIR...
"""
import argparse
import atexit
import json
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import threading
import time
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SEG = 4            # seconds per segment
WAIT_AHEAD = 4     # wait for a run that is at most this many segments away
IDLE = 60          # stop a run this long after the session's last sign of life
SR = 48000
AAC = 1024         # samples in one AAC frame
HERE = Path(__file__).parent
EXTS = {".mpg", ".mkv", ".mp4", ".avi", ".mov", ".flv", ".ts", ".webm", ".wmv", ".m2ts", ".vob"}
lock = threading.Condition()   # guards everything below
videos, sessions, runs = {}, {}, []


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_format",
                          "-show_streams", "-of", "json", str(path)], capture_output=True, check=True)
    info = json.loads(out.stdout)
    v = next(s for s in info["streams"] if s["codec_type"] == "video"
             and not s.get("disposition", {}).get("attached_pic"))
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    guess, avg = (Fraction(v[k]) if v.get(k, "0/0")[-2:] != "/0" else Fraction(0)
                  for k in ("r_frame_rate", "avg_frame_rate"))
    # r_frame_rate is a guess; above 60 it is noise (variable rate) or a real high rate.
    rate = guess if 1 <= guess <= 60 else Fraction(60 if avg > 30 else 30)
    # Seconds from the file's start to the last picture. Only files without an index need it (see preroll).
    video_end, first = math.inf, float(info["format"].get("start_time", 0))
    if info["format"]["format_name"] in ("mpeg", "mpegts"):
        if "duration" in v:
            video_end = float(v["duration"]) + float(v.get("start_time", 0)) - first
        else:   # ffprobe saw no picture near the end, so read all packets once
            out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", str(v["index"]), "-show_entries",
                                  "packet=pts_time", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
            video_end = max(float(x) for x in re.findall(r"^[\d.]+", out.stdout, re.M)) - first
    return {"path": str(path), "video_end": video_end, "v": v["index"], "a": a and a["index"], "rate": rate,
            "duration": float(info["format"]["duration"]), "codec": v["codec_name"],
            "size": f'{v["width"]}x{v["height"]}', "format": info["format"]["format_name"]}


def plan(info):
    """First output frame of each segment, plus the total frame count at the end."""
    rate = info["rate"]
    frames = max(1, math.floor(Fraction(info["duration"]) * rate + Fraction(1, 100)))
    # A tail under one second joins the previous segment, so the last segment is 1 to 5 seconds long.
    count = max(1, math.floor((frames / rate - 1) / SEG) + 1)
    return [math.ceil(n * SEG * rate) for n in range(count)] + [frames]


def playlist(info):
    b = plan(info)
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{SEG + 1}", "#EXT-X-MEDIA-SEQUENCE:0",
             "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS"]
    for n in range(len(b) - 1):
        lines += [f"#EXTINF:{float((b[n + 1] - b[n]) / info['rate']):.6f},", f"{n}.ts"]
    return "\n".join(lines + ["#EXT-X-ENDLIST", ""])


def command(info, n, out, preset, height=1080):
    b, rate = plan(info), info["rate"]
    start, end = float(b[n] / rate), float(b[-1] / rate)
    # MPEG program and transport streams have no index, so a seek can land after the last keyframe.
    # -noaccurate_seek keeps the frames before the seek point. The fps filter then finds the frame
    # that is on screen at `start`, also when that frame is old or the picture has already ended.
    preroll = 3 if info["format"] in ("mpeg", "mpegts") else 0.1   # 0.1 s: audio for the early frames
    seek = max(0, min(start, info["video_end"]) - preroll)
    long = round(height * 16 / 9)
    fit = f"if(gte(iw,ih),{long},{height})", f"if(gte(iw,ih),{height},{long})"
    # The first fps gives a constant rate and tpad repeats the last picture for ever. The second fps
    # starts exactly at `start`: it drops earlier frames, or repeats the first one if it comes late.
    vf = (f"fps={rate},tpad=stop=-1:stop_mode=clone,fps=fps={rate}:start_time={start:.6f},"
          f"scale=w='trunc(iw*min(1,min({fit[0]}/iw,{fit[1]}/ih))/2)*2'"
          f":h='trunc(ih*min(1,min({fit[0]}/iw,{fit[1]}/ih))/2)*2',"
          f"format=yuv420p,trim=end={end:.6f}")
    # Start two AAC frames early on the global 1024-sample grid, so the encoder settles first (one
    # frame gives an audible click at the join). The bitstream filter drops the packets before `start`.
    a0 = max(0, (math.ceil(start * SR / AAC) - 2) * AAC)
    # Two resamplers: first_pts counts in the INPUT rate, so convert to 48 kHz before it is used.
    af = f"aresample={SR},aresample=async=1:first_pts={a0},apad,atrim=end={end:.6f}"
    cmd = ["ffmpeg", "-nostdin", "-v", "warning", "-y", "-copyts", "-start_at_zero",
           "-protocol_whitelist", "file", "-noaccurate_seek", "-ss", f"{seek:.6f}", "-i", info["path"],
           "-map", f"0:{info['v']}", "-vf", vf, "-c:v", "libx264", "-preset", preset, "-profile:v", "high",
           "-crf", "21", "-maxrate", "8M", "-bufsize", "16M", "-bf", "0", "-g", "600", "-sc_threshold", "0",
           "-forced-idr", "1", "-force_key_frames",
           f"expr:gte(t+{start:.6f},{SEG}*(n_forced+{n})-0.0005)*lt(n_forced+{n},{len(b) - 1})"]
    if info["a"] is not None:
        cmd += ["-map", f"0:{info['a']}", "-af", af, "-c:a", "aac", "-b:a", "160k", "-ac", "2",
                "-bsf:a", f"noise=drop='lt(pts,{math.ceil(start * SR)})'"]
    return cmd + ["-map_metadata", "-1", "-map_chapters", "-1",
                  "-max_interleave_delta", "0", "-muxdelay", "0", "-muxpreload", "0",
                  "-f", "hls", "-hls_time", "2", "-hls_list_size", "0", "-hls_segment_type", "mpegts",
                  "-hls_flags", "temp_file", "-start_number", str(n),
                  "-hls_segment_filename", f"{out}/%d.ts", f"{out}/run.m3u8"]


class Run:
    """One ffmpeg process. It writes to its own folder; finished segments move to the shared folder."""

    def __init__(self, video, session, n):
        self.video, self.session, self.first, self.next = video, session, n, n
        self.dir = video["dir"] / f"run-{secrets.token_hex(4)}"
        self.dir.mkdir(parents=True)
        self.alive, self.error, self.started = True, None, time.time()
        self.log = open(self.dir / "log.txt", "wb")
        self.proc = subprocess.Popen(command(video["info"], n, self.dir, ARGS.preset, ARGS.height), stderr=self.log)
        runs.append(self)
        threading.Thread(target=self.watch, daemon=True).start()

    def collect(self):
        while (self.dir / f"{self.next}.ts").exists():
            os.replace(self.dir / f"{self.next}.ts", self.video["dir"] / f"{self.next}.ts")
            self.next += 1
            lock.notify_all()
            if (self.video["dir"] / f"{self.next}.ts").exists():
                return self.stop()   # joined work that already exists

    def watch(self):
        while True:
            code = self.proc.poll()   # before collect, so the last segment is not missed
            with lock:
                if self.alive:
                    self.collect()
                if self.alive and time.time() - self.session["seen"] > IDLE:
                    self.stop()
                if self.alive and code is not None:
                    if code or self.next < self.video["count"]:
                        self.error = (self.dir / "log.txt").read_text(errors="replace")[-2000:] or f"exit {code}"
                    self.stop()
                if not self.alive:
                    break
            time.sleep(0.03)
        self.proc.wait()
        self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def stop(self):
        if self.alive:
            self.alive = False
            runs.remove(self)
            self.proc.kill()
            self.proc.wait()   # SIGKILL: returns at once
            if self.session["run"] is self:
                self.session["run"] = None
            lock.notify_all()


def segment(session, n, gone):
    """Path of segment n when it is ready, or an error text."""
    video = session["video"]
    path = video["dir"] / f"{n}.ts"
    with lock:
        session["asked"] += 1
        # Only here, not in the loop: a waiting request must not keep its own session alive.
        ticket, mine, session["seen"] = session["asked"], None, time.time()
        while True:
            if path.exists():
                return path
            if mine and not mine.alive and mine.error:
                return "conversion failed: " + mine.error
            if gone() or session["closed"]:   # else a closed page would start a run that nobody watches
                return "superseded: the viewer is gone"
            if not any(r.video is video and r.next <= n <= r.next + WAIT_AHEAD for r in runs):
                # Only the newest request may move the run. Otherwise an old, abandoned request that
                # wakes up would take the run back from the position the viewer just chose.
                if ticket != session["asked"]:
                    return "superseded by a newer request"
                if session["run"]:
                    session["run"].stop()
                mine = session["run"] = Run(video, session, n)
            lock.wait(1)


def stop_all():
    with lock:
        for r in runs[:]:
            r.stop()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, body, kind="application/json", status=200):
        if not isinstance(body, (bytes, str)):
            body = json.dumps(body, default=str)
        body = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def gone(self):
        """True when the client closed the connection while it waited for this answer."""
        try:
            return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/":
            return self.send((HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        if p == "/hls.js":
            return self.send(Path(ARGS.hlsjs).read_bytes(), "text/javascript")
        if p == "/api/videos":
            return self.send([{"id": k, "name": Path(v["info"]["path"]).name, "count": v["count"], **v["info"], "video_end": None,
                               "have": sorted(int(f.stem) for f in v["dir"].glob("*.ts"))}
                              for k, v in videos.items()])
        if p == "/api/runs":
            with lock:
                return self.send([{"video": r.video["id"], "first": r.first, "next": r.next, "pid": r.proc.pid}
                                  for r in runs])
        if m := re.fullmatch(r"/s/([0-9a-f]+)/(index\.m3u8|(\d+)\.ts)", p):
            s = sessions.get(m[1])
            if not s:
                return self.send("no session", "text/plain", 404)
            if not m[3]:
                return self.send(playlist(s["video"]["info"]), "application/vnd.apple.mpegurl")
            if int(m[3]) >= s["video"]["count"]:
                return self.send("no such segment", "text/plain", 404)
            got = segment(s, int(m[3]), self.gone)
            if isinstance(got, Path):
                return self.send(got.read_bytes(), "video/mp2t")
            return self.send(got, "text/plain", 503 if got.startswith("super") else 500)
        self.send("not found", "text/plain", 404)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if m := re.fullmatch(r"/api/session/(\d+)", self.path):
            if m[1] not in videos:
                return self.send("no video", "text/plain", 404)
            token = secrets.token_hex(8)
            sessions[token] = {"video": videos[m[1]], "run": None, "asked": 0, "seen": time.time(), "closed": False}
            return self.send({"token": token, "url": f"/s/{token}/index.m3u8"})
        if m := re.fullmatch(r"/api/heartbeat/([0-9a-f]+)", self.path):
            if m[1] in sessions:
                sessions[m[1]]["seen"] = time.time()
            return self.send({"ok": m[1] in sessions})
        if self.path == "/api/clear":   # test aid: stop all runs and empty the cache
            with lock:
                for s in sessions.values():
                    s["closed"] = True
                sessions.clear()
                stop_all()
            for v in videos.values():
                for f in v["dir"].glob("*.ts"):
                    f.unlink()
            return self.send({"ok": True})
        self.send("not found", "text/plain", 404)


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8123)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--hlsjs", required=True)
    ap.add_argument("--preset", default="veryfast")
    ap.add_argument("--height", type=int, default=1080)
    ARGS = ap.parse_args()
    files = [f for a in ARGS.files for f in (sorted(a.rglob("*")) if a.is_dir() else [a])
             if f.suffix.lower() in EXTS]
    for i, f in enumerate(files):
        try:
            info = probe(f.resolve())
        except Exception as e:
            print("skipped", f, repr(e))
            continue
        d = ARGS.cache / f"video-{i}"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        videos[str(i)] = {"id": str(i), "info": info, "count": len(plan(info)) - 1, "dir": d}
    atexit.register(stop_all)
    signal.signal(signal.SIGTERM, lambda *a: exit(0))
    server = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    host = ARGS.host
    if host == "0.0.0.0":
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))   # sends nothing; picks the LAN address
            host = s.getsockname()[0]
    print(f"http://{host}:{ARGS.port}/  (native HLS: http://{host}:{ARGS.port}/?native=1)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
