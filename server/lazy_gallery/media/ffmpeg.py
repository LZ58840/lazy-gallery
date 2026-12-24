"""Runs ffmpeg and ffprobe safely. The only module that starts them.

    source = ffmpeg_input(root, rel_path)             # from library/source.py, just before the start
    output = run(["ffmpeg", *QUIET, *safe_input(source), ..., "pipe:1"], job.cancelled, timeout=60)

    convert(remux_command(source, video, audio), folder, job.cancelled, stall_seconds=60, tick=tick)

run() is for a small result in memory. convert() writes files into a folder and calls tick() meanwhile.
The command for HLS, and the reason for each part of it, come from the M0 spike: every run uses the time
of the source file, so segments of different runs fit together. Timeline has the segment borders.

Commands are argument lists, never a shell. safe_input() must stand before every source file: a file
can only be a real media container, not a playlist that points to other files or addresses.
"""

import contextlib
import errno
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from ..jobs import Cancelled

QUIET = ["-nostdin", "-hide_banner", "-loglevel", "error"]
# Containers only. Formats that can name other files, such as hls, concat, dash and image2, are not here.
FORMATS = "mov,matroska,avi,flv,mpeg,mpegts,asf,ogg"
BACKGROUND_NICE = 10
TICK_SECONDS = 0.05
# Formats without an index, so a seek can land after the last keyframe.
NO_INDEX = ("mpeg", "mpegts")
SEGMENT_SECONDS = 4
SOUND_RATE = 48000
AAC_FRAME = 1024  # samples
# Becomes the program in argv[2:], which the kernel kills when the thread that started it ends. That also
# happens if the server is killed. PR_SET_PDEATHSIG is 1 and SIGKILL is 9. Not a preexec_fn, which can lock
# up in a process with threads.
TIED = """import ctypes, os, sys
ctypes.CDLL(None).prctl(1, 9)
if os.getppid() == int(sys.argv[1]):
    os.execvp(sys.argv[2], sys.argv[2:])"""


class MediaError(Exception):
    """The content of the file cannot be used. The message is for the user."""


class ProgramStopped(MediaError):
    """The program took too long, or a signal ended it, for example for lack of memory. Try again later."""


def safe_input(source: str) -> list[str]:
    """The arguments for one source file. Options for the input, such as -ss, come before them."""
    return ["-protocol_whitelist", "file", "-format_whitelist", FORMATS, "-i", source]


def run(command: list[str], cancelled: threading.Event, timeout: float, *, background: bool = True) -> bytes:
    """Returns what the program writes to its standard output.

    Raises Cancelled, MediaError if the program fails, or ProgramStopped if it takes too long or a signal
    ends it. The program never outlives this call. Playback uses background=False.
    """
    with _started(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        if background:
            _lower_priority(process.pid)
        output, errors = _communicate(process, command[0], cancelled, time.monotonic() + timeout)
    if process.returncode:
        kind = ProgramStopped if process.returncode < 0 else MediaError
        raise kind(_reason(errors) or f"{command[0]} failed with code {process.returncode}.")
    return output


def convert(
    command: list[str],
    folder: Path,
    cancelled: threading.Event,
    stall_seconds: float,
    tick: Callable[[float], bool],
) -> bool:
    """Runs a conversion in a folder of its own, at normal priority. The output names are relative to it.

    Calls tick(seconds of the output) often, and once more after the end. If it returns True, the rest is
    not needed: ffmpeg is stopped, and the result is True. Raises Cancelled, or MediaError if ffmpeg
    fails, or if neither its progress nor its files change for stall_seconds. ffmpeg never outlives this.
    """
    report, log = folder / "progress.txt", folder / "log.txt"
    command = [command[0], "-progress", report.name, "-stats_period", "0.5", *command[1:]]
    before, changed_at = None, time.monotonic()
    with (
        log.open("wb") as errors,
        _started(command, stdout=subprocess.DEVNULL, stderr=errors, cwd=folder) as process,
    ):
        while True:
            code = process.poll()  # before tick(), so that tick() sees every file after the end
            seconds = _progress(report)
            if tick(seconds):
                return True
            if code is not None:
                break
            state = seconds, _files(folder, without=report.name)
            if state != before:
                before, changed_at = state, time.monotonic()
            elif time.monotonic() - changed_at > stall_seconds:
                raise MediaError("The conversion made no progress and was stopped.")
            if cancelled.wait(TICK_SECONDS):
                raise Cancelled
    if code:
        raise MediaError(_reason(log.read_bytes()) or f"ffmpeg failed with code {code}.")
    return False


@contextlib.contextmanager
def _started(command: list[str], **options) -> Iterator[subprocess.Popen]:
    """Starts a program in a process group of its own. At the end, no process of the group is left.

    The thread must stay inside, because on Linux the program ends with it, see TIED.
    """
    if shutil.which(command[0]) is None:
        raise FileNotFoundError(errno.ENOENT, "The program is not installed", command[0])
    if sys.platform == "linux":
        command = [sys.executable, "-I", "-S", "-c", TIED, str(os.getpid()), *command]
    # Ctrl-C goes to the server only, which then stops its jobs in order.
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, process_group=0, **options) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)


def _progress(report: Path) -> float:
    """The newest time in a report of ffmpeg, in seconds. 0 if there is none yet."""
    try:
        with report.open("rb") as file:
            file.seek(max(0, report.stat().st_size - 2000))
            times = re.findall(rb"out_time_us=(\d+)", file.read())
    except FileNotFoundError:
        return 0
    return int(times[-1]) / 1_000_000 if times else 0


def _files(folder: Path, without: str) -> list[tuple[str, int, int]]:
    """Size and time of each file. At the end of a remux, ffmpeg writes into the file without a report."""
    found = []
    with os.scandir(folder) as entries:
        for entry in entries:
            with contextlib.suppress(FileNotFoundError):  # renamed meanwhile
                status = entry.stat()
                if entry.name != without:
                    found.append((entry.name, status.st_size, status.st_mtime_ns))
    return sorted(found)


def _lower_priority(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):  # it can have ended already
        os.setpriority(os.PRIO_PROCESS, pid, BACKGROUND_NICE)


def _communicate(
    process: subprocess.Popen, name: str, cancelled: threading.Event, deadline: float
) -> tuple[bytes, bytes]:
    while True:
        try:
            return process.communicate(timeout=0.2)
        except subprocess.TimeoutExpired:
            if cancelled.is_set():
                raise Cancelled from None
            if time.monotonic() > deadline:
                raise ProgramStopped(f"{name} took too long.") from None


def _reason(errors: bytes) -> str:
    """The last message, without the path of the file."""
    lines = errors.decode(errors="replace").strip().splitlines()
    return lines[-1].rpartition(": ")[2] if lines else ""


# Conversions. video and audio are streams of ffprobe, see main_streams() in library/metadata.py.


def last_time(source: str, stream: int, cancelled: threading.Event) -> float:
    """Reads the whole file, and returns the display time of the last packet of a stream."""
    command = ["ffprobe", "-hide_banner", "-loglevel", "error", "-select_streams", str(stream)]
    entries = ["-show_entries", "packet=pts_time", "-of", "csv=p=0"]
    output = run([*command, *entries, *safe_input(source)], cancelled, timeout=600, background=False)
    times = [float(time) for time in re.findall(rb"^-?[\d.]+", output, re.MULTILINE)]
    if not times:
        raise MediaError("The length of the video is not known.")
    return max(times)


def remux_command(source: str, video: dict, audio: dict | None) -> list[str]:
    """Copies the streams to video.mp4, with the index at the front."""
    # AVI has no display times. HEVC needs the tag hvc1 for Apple devices.
    command = ["ffmpeg", *QUIET, "-fflags", "+genpts", *safe_input(source), "-map", f"0:{video['index']}"]
    if audio:
        command += ["-map", f"0:{audio['index']}"]
    command += ["-c", "copy", "-map_chapters", "-1"]
    if video.get("codec_name") == "hevc":
        command += ["-tag:v", "hvc1"]
    return [*command, "-movflags", "+faststart", "-f", "mp4", "video.mp4"]


@dataclass(frozen=True, slots=True)
class Timeline:
    """The output frames of a video, cut into segments. It depends only on the source file."""

    rate: Fraction
    borders: tuple[int, ...]  # the first frame of each segment, then the number of frames

    @classmethod
    def of(cls, video: dict, duration: Fraction) -> Timeline:
        # r_frame_rate is a guess. Above 60 it is noise, or a rate that is too high for the output.
        rate, average = _fraction(video.get("r_frame_rate")), _fraction(video.get("avg_frame_rate"))
        if not 1 <= rate <= 60:
            rate = Fraction(60 if average > 30 else 30)
        frames = max(1, math.floor(duration * rate + Fraction(1, 100)))
        # A rest of less than a second joins the segment before it.
        count = max(1, math.floor((frames / rate - 1) / SEGMENT_SECONDS) + 1)
        return cls(rate, (*(math.ceil(n * SEGMENT_SECONDS * rate) for n in range(count)), frames))

    @property
    def count(self) -> int:
        return len(self.borders) - 1

    def start(self, number: int) -> Fraction:
        return self.borders[number] / self.rate

    def segment_at(self, seconds: float) -> int:
        return max(n for n in range(self.count) if n == 0 or self.start(n) <= seconds)

    def playlist(self) -> str:
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{SEGMENT_SECONDS + 1}"]
        lines += ["#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-INDEPENDENT-SEGMENTS"]
        for number in range(self.count):
            length = float(self.start(number + 1) - self.start(number))
            lines += [f"#EXTINF:{length:.6f},", f"{number}.ts"]
        return "\n".join([*lines, "#EXT-X-ENDLIST", ""])


def _fraction(text: str | None) -> Fraction:
    top, _, bottom = (text or "0").partition("/")
    return Fraction(int(top), int(bottom or 1)) if bottom != "0" else Fraction(0)


def hls_command(
    source: str,
    video: dict,
    audio: dict | None,
    timeline: Timeline,
    first: int,
    *,
    preroll: float,
    video_end: float,
    encoder: str,
) -> list[str]:
    """Writes the segments <first>.ts, <first + 1>.ts and so on, until the end of the video.

    preroll is hls_preroll(). video_end is the end of the pictures, in seconds from the start of the file.
    """
    rate = timeline.rate
    start, end = timeline.start(first), float(timeline.start(timeline.count))
    seek = max(0, min(float(start), video_end) - preroll)
    # At most 1920x1080, or 1080x1920 for upright video. Even sizes.
    scale = "min(1,min(if(gte(iw,ih),1920,1080)/iw,if(gte(iw,ih),1080,1920)/ih))"
    filters = [
        # One frame for each frame. It needs the frames around it, and the preroll has them.
        *(["bwdif=mode=send_frame:deint=interlaced"] if _is_interlaced(video) else []),
        # A constant rate on the time of the source, then the last picture without end, because sound can
        # be longer. The second fps starts at the first frame of the segment, also if its picture is older.
        f"fps={rate}",
        "tpad=stop=-1:stop_mode=clone",
        f"fps=fps={rate}:start_time={float(start):.6f}",
        f"scale=w='trunc(iw*{scale}/2)*2':h='trunc(ih*{scale}/2)*2'",
        "format=yuv420p",
        f"trim=end={end:.6f}",
    ]
    # -copyts and -start_at_zero keep the time of the source. -noaccurate_seek keeps the frames before the
    # start, which the filters need.
    command = ["ffmpeg", *QUIET, "-copyts", "-start_at_zero", "-noaccurate_seek", "-ss", f"{seek:.6f}"]
    command += [*safe_input(source), "-map", f"0:{video['index']}", "-vf", ",".join(filters)]
    command += ["-c:v", encoder, "-profile:v", "high", "-maxrate", "8M", "-bufsize", "16M"]
    if encoder == "libx264":
        command += ["-preset", "veryfast", "-crf", "21", "-sc_threshold", "0"]
    else:
        command += ["-b:v", "6M"]  # -crf and these presets belong to x264
    # The only keyframes are the forced ones, at the segment borders. In the expression, t starts at 0.
    # Without B-frames, sound and picture are cut at the same place.
    border = f"gte(t+{float(start):.6f},{SEGMENT_SECONDS}*(n_forced+{first})-0.0005)"
    command += ["-bf", "0", "-g", "600", "-forced-idr", "1"]
    command += ["-force_key_frames", f"expr:{border}*lt(n_forced+{first},{timeline.count})"]
    if audio:
        # The sound starts two AAC frames early, on one grid for all runs, because the encoder needs time
        # to settle. The bitstream filter drops them again. first_pts counts in the input rate, so the
        # first filter converts the rate.
        early = max(0, (math.ceil(start * SOUND_RATE / AAC_FRAME) - 2) * AAC_FRAME)
        sound = f"aresample={SOUND_RATE},aresample=async=1:first_pts={early},apad,atrim=end={end:.6f}"
        command += ["-map", f"0:{audio['index']}", "-af", sound, "-c:a", "aac", "-b:a", "160k", "-ac", "2"]
        command += ["-bsf:a", f"noise=drop='lt(pts,{math.ceil(start * SOUND_RATE)})'"]
    command += ["-map_metadata", "-1", "-map_chapters", "-1"]
    command += ["-max_interleave_delta", "0", "-muxdelay", "0", "-muxpreload", "0"]
    # -hls_time is a minimum below 4 s, because two borders can be a little closer. temp_file gives a
    # segment its name only when it is complete.
    command += ["-f", "hls", "-hls_time", "2", "-hls_list_size", "0", "-hls_segment_type", "mpegts"]
    command += ["-hls_flags", "temp_file", "-start_number", str(first), "-hls_segment_filename", "%d.ts"]
    return [*command, "run.m3u8"]


def hls_preroll(format_name: str) -> float:
    """Seconds to read before the start of a run."""
    return 3 if format_name in NO_INDEX else 0.1


def _is_interlaced(video: dict) -> bool:
    return video.get("field_order") in ("tt", "bb", "tb", "bt")
