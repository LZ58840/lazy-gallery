"""Runs ffmpeg and ffprobe safely. The only module that starts them.

    source = ffmpeg_input(root, rel_path)             # from library/source.py, just before the start
    output = run(["ffmpeg", *QUIET, *safe_input(source), ..., "pipe:1"], job.cancelled, timeout=60)

Commands are argument lists, never a shell. safe_input() must stand before every source file: a file
can only be a real media container, not a playlist that points to other files or addresses.
"""

import contextlib
import os
import subprocess
import threading
import time

from ..jobs import Cancelled

QUIET = ["-nostdin", "-hide_banner", "-loglevel", "error"]
# Containers only. Formats that can name other files, such as hls, concat, dash and image2, are not here.
FORMATS = "mov,matroska,avi,flv,mpeg,mpegts,asf,ogg"
BACKGROUND_NICE = 10


class MediaError(Exception):
    """The content of the file cannot be used. The message is for the user."""


def safe_input(source: str) -> list[str]:
    """The arguments for one source file. Options for the input, such as -ss, come before them."""
    return ["-protocol_whitelist", "file", "-format_whitelist", FORMATS, "-i", source]


def run(command: list[str], cancelled: threading.Event, timeout: float, *, background: bool = True) -> bytes:
    """Returns what the program writes to its standard output.

    Raises Cancelled, or MediaError if the program fails or takes too long. The program never outlives
    this call. Playback uses background=False.
    """
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        process_group=0,  # Ctrl-C goes to the server, which then stops its jobs in order
    )
    with process:
        try:
            if background:
                _lower_priority(process.pid)
            output, errors = _communicate(process, cancelled, time.monotonic() + timeout)
        except BaseException:
            process.kill()
            raise
    if process.returncode:
        raise MediaError(_reason(errors) or f"{command[0]} failed with code {process.returncode}.")
    return output


def _lower_priority(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):  # it can have ended already
        os.setpriority(os.PRIO_PROCESS, pid, BACKGROUND_NICE)


def _communicate(
    process: subprocess.Popen, cancelled: threading.Event, deadline: float
) -> tuple[bytes, bytes]:
    while True:
        try:
            return process.communicate(timeout=0.2)
        except subprocess.TimeoutExpired:
            if cancelled.is_set():
                raise Cancelled from None
            if time.monotonic() > deadline:
                raise MediaError(f"{process.args[0]} took too long.") from None


def _reason(errors: bytes) -> str:
    """The last message, without the path of the file."""
    lines = errors.decode(errors="replace").strip().splitlines()
    return lines[-1].rpartition(": ")[2] if lines else ""
