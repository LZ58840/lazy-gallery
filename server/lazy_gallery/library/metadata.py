"""The probe job: date, dimensions, duration and playback facts, from EXIF or ffprobe.

items.probe_json is NULL until an item is probed. For a video it is the ffprobe output of probe_video();
main_streams() finds the streams that count. For a photo it is {"format": ...}.
"""

import contextlib
import datetime
import io
import json
import sqlite3
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

import pillow_heif
from PIL import ExifTags, Image

from ..db import Database
from ..jobs import Cancelled, Job
from ..media.ffmpeg import MediaError, run, safe_input
from .item_files import ItemFile, run_item_job
from .source import content_type, ffmpeg_input

MAX_PIXELS = 200_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS  # Pillow itself refuses only twice as much
# The decoders of HEIC and WebP read the whole file, before the number of pixels is known.
MAX_PHOTO_BYTES = 500 * 10**6
# One photo above one of these needs so much memory that only one is open at a time.
LARGE_PIXELS = 50_000_000
LARGE_BYTES = 50 * 10**6
_large_photo = threading.RLock()  # a photo can be large in both ways
pillow_heif.register_heif_opener()

# Only what the app indexes. Pillow has more formats, and one of them starts another program.
PHOTO_FORMATS = ("JPEG", "PNG", "WEBP", "GIF", "HEIF", "TIFF")

PROBE_SECONDS = 60
ENTRIES = (
    "format=format_name,duration,start_time,bit_rate"
    ":format_tags=creation_time,com.apple.quicktime.creationdate"
    ":stream=index,codec_type,codec_name,codec_tag_string,profile,level,width,height,sample_aspect_ratio,"
    "pix_fmt,field_order,color_transfer,r_frame_rate,avg_frame_rate,duration,start_time,sample_rate,channels"
    ":stream_disposition=default,attached_pic:stream_side_data=rotation:stream_tags=creation_time"
)


@dataclass(frozen=True, slots=True)
class Metadata:
    width: int
    height: int
    duration_ms: int | None
    taken_at: str | None  # local time; None if the file does not say it
    probe: dict


def probe_item(db: Database, job: Job) -> None:
    """The handler for "probe". Other jobs of an item can call it for an item that has no probe data yet."""

    def make(file: ItemFile, handle: BinaryIO) -> Metadata:
        if file.media_type == "photo":
            return photo_metadata(handle)
        return video_metadata(probe_video(ffmpeg_input(file.root, file.rel_path), job.cancelled))

    def save(connection: sqlite3.Connection, file: ItemFile, found: Metadata) -> None:
        _save(connection, file, found)
        db.content_changed()

    run_item_job(db, job, make, save)


def _save(connection: sqlite3.Connection, file: ItemFile, found: Metadata) -> None:
    taken_at, taken_from = found.taken_at, "metadata"
    if taken_at is None:
        primary = connection.execute(
            "SELECT mtime_ns FROM files WHERE item_id = ? AND present = 1 ORDER BY id LIMIT 1",
            (file.item_id,),
        ).fetchone()
        taken_at, taken_from = local_time(primary["mtime_ns"]), "mtime"
    # Before the first probe, the error of a video is from an earlier probe, for example when the disk
    # had a fault. Every other error can be from the thumbnail, so it stays.
    connection.execute(
        """UPDATE items SET width = ?, height = ?, duration_ms = ?, taken_at = ?, taken_from = ?,
             probe_json = ?, error = iif(media_type = 'video' AND probe_json IS NULL, NULL, error)
           WHERE id = ?""",
        (
            found.width,
            found.height,
            found.duration_ms,
            taken_at,
            taken_from,
            json.dumps(found.probe),
            file.item_id,
        ),
    )


def local_time(mtime_ns: int) -> str:
    try:
        return datetime.datetime.fromtimestamp(mtime_ns // 10**9).isoformat()
    except ValueError, OverflowError, OSError:  # a damaged file system can have any number here
        return "1970-01-01T00:00:00"


# Photos


@contextlib.contextmanager
def open_photo(handle: BinaryIO) -> Iterator[Image.Image]:
    """Opens a photo within the size limit. Turns every error about its content into a MediaError."""
    size = handle.seek(0, io.SEEK_END)
    handle.seek(0)
    if size > MAX_PHOTO_BYTES:
        raise MediaError("The photo file is larger than 500 MB.")
    try:
        with contextlib.ExitStack() as held:
            if size > LARGE_BYTES:
                held.enter_context(_large_photo)
            image = held.enter_context(Image.open(handle, formats=PHOTO_FORMATS))
            pixels = image.width * image.height
            if pixels > MAX_PIXELS:
                raise MediaError("The photo has more than 200 megapixels.")
            if pixels > LARGE_PIXELS:
                held.enter_context(_large_photo)
            yield image
    except MediaError, Cancelled, MemoryError:
        raise
    except Image.DecompressionBombError as error:
        raise MediaError("The photo has more than 200 megapixels.") from error
    except Exception as error:
        # The decoders raise many kinds of errors. One with a number is from the disk, not from the content.
        if isinstance(error, OSError) and error.errno is not None:
            raise
        raise MediaError("The photo is damaged or is not a photo.") from error


def photo_metadata(handle: BinaryIO) -> Metadata:
    with open_photo(handle) as image:
        exif = image.getexif()
        width, height = image.size
        # For HEIC and TIFF, Pillow already gives the size after the rotation.
        if image.format not in ("HEIF", "TIFF") and exif.get(ExifTags.Base.Orientation) in (5, 6, 7, 8):
            width, height = height, width
        details = exif.get_ifd(ExifTags.IFD.Exif)
        dates = (details.get(ExifTags.Base.DateTimeOriginal), details.get(ExifTags.Base.DateTimeDigitized))
        taken_at = next((found for text in dates if (found := _exif_time(text))), None)
        return Metadata(width, height, None, taken_at, {"format": image.format})


def _exif_time(text: object) -> str | None:
    try:
        return datetime.datetime.strptime(str(text).strip("\0 "), "%Y:%m:%d %H:%M:%S").isoformat()
    except ValueError:  # also 0000:00:00 00:00:00, from a camera without a set clock
        return None


# Videos


def probe_video(source: str, cancelled: threading.Event) -> dict:
    command = ["ffprobe", "-hide_banner", "-loglevel", "error", "-of", "json", "-show_entries", ENTRIES]
    return json.loads(run([*command, *safe_input(source)], cancelled, PROBE_SECONDS))


def main_streams(probe: dict) -> tuple[dict | None, dict | None]:
    """The video and the audio stream that a browser plays: the default one, or else the first one.

    A cover picture is not a video. A conversion must use the same streams, by their "index".
    """

    def choose(kind: str) -> dict | None:
        found = [
            stream
            for stream in probe.get("streams", [])
            if stream.get("codec_type") == kind and not stream.get("disposition", {}).get("attached_pic")
        ]
        return next((stream for stream in found if stream.get("disposition", {}).get("default")), None) or (
            found[0] if found else None
        )

    return choose("video"), choose("audio")


def video_metadata(probe: dict) -> Metadata:
    video, _ = main_streams(probe)
    if not video or not video.get("width") or not video.get("height"):
        raise MediaError("The file has no video.")
    width, height = video["width"], video["height"]
    rotation = next((data["rotation"] for data in video.get("side_data_list", []) if "rotation" in data), 0)
    if round(rotation) % 180 == 90:
        width, height = height, width
    seconds = probe.get("format", {}).get("duration") or video.get("duration")
    duration_ms = round(float(seconds) * 1000) if seconds else None
    return Metadata(width, height, duration_ms or None, _video_time(probe, video), probe)


def _video_time(probe: dict, video: dict) -> str | None:
    tags = probe.get("format", {}).get("tags", {})
    # Apple writes the local time of the place, with its zone. It is a wall clock time, like EXIF.
    with contextlib.suppress(KeyError, ValueError):
        apple = datetime.datetime.fromisoformat(tags["com.apple.quicktime.creationdate"])
        return apple.replace(tzinfo=None, microsecond=0).isoformat()
    created = tags.get("creation_time") or video.get("tags", {}).get("creation_time")
    try:
        time = datetime.datetime.fromisoformat(created or "")
        if time.replace(tzinfo=None) in (datetime.datetime(1904, 1, 1), datetime.datetime(1970, 1, 1)):
            return None  # zero, from a camera without a set clock
        return time.astimezone().replace(tzinfo=None, microsecond=0).isoformat()
    except ValueError, OverflowError, OSError:
        return None


# MIME types with codecs, for canPlayType in the browser. None means: not known to play anywhere.

H264_PROFILES = {
    "Constrained Baseline": "42E0",
    "Baseline": "4200",
    "Main": "4D40",
    "High": "6400",
    "High 10": "6E00",
    "High 4:2:2": "7A00",
    "High 4:4:4 Predictive": "F400",
}
AAC_PROFILES = {"Main": 1, "LC": 2, "SSR": 3, "LTP": 4, "HE-AAC": 5, "HE-AACv2": 29}
AUDIO_CODECS = {
    "mp3": "mp4a.6B",
    "opus": "opus",
    "vorbis": "vorbis",
    "flac": "flac",
    "ac3": "ac-3",
    "eac3": "ec-3",
    "alac": "alac",
}
WEBM_CODECS = {"vp8", "vp9", "av1", "opus", "vorbis"}
MP4_CODECS = {"h264", "hevc", "av1", "vp9", "aac", "mp3", "opus", "flac", "ac3", "eac3", "alac"}


def served_type(name: str) -> str:
    """The content type of an original file. Browsers refuse MP4 under its QuickTime and 3GPP names."""
    found = content_type(name)
    return "video/mp4" if found in ("video/quicktime", "video/3gpp", "video/3gpp2") else found


def original_type(name: str, probe: dict) -> str | None:
    """The MIME type of the file as it is, or None if a browser cannot play it."""
    container = served_type(name)
    formats = probe.get("format", {}).get("format_name", "").split(",")
    names = _codec_names(probe)
    if container == "video/mp4":
        allowed = "mp4" in formats and names <= MP4_CODECS
    elif container == "video/webm":
        allowed = "webm" in formats and names <= WEBM_CODECS
    else:
        allowed = container == "video/x-matroska" and "matroska" in formats
    return _with_codecs(container, probe, keep_tag=container == "video/mp4") if allowed else None


def remux_type(probe: dict) -> str | None:
    """The MIME type after the streams are copied to MP4, or None if they cannot be copied.

    HEVC must get the tag hvc1, because Apple devices do not play hev1.
    """
    return _with_codecs("video/mp4", probe, keep_tag=False) if _codec_names(probe) <= MP4_CODECS else None


def _codec_names(probe: dict) -> set[str]:
    return {stream.get("codec_name", "") for stream in main_streams(probe) if stream}


def _with_codecs(container: str, probe: dict, *, keep_tag: bool) -> str | None:
    video, audio = main_streams(probe)
    codecs = [_video_codec(video, keep_tag=keep_tag) if video else None]
    if audio:
        codecs.append(_audio_codec(audio))
    return f'{container}; codecs="{", ".join(codecs)}"' if all(codecs) else None


def _video_codec(stream: dict, *, keep_tag: bool) -> str | None:
    profile, level = stream.get("profile"), stream.get("level", -99)
    match stream.get("codec_name"):
        case "h264" if profile in H264_PROFILES and level > 0:
            return f"avc1.{H264_PROFILES[profile]}{level:02X}"
        case "hevc" if profile in ("Main", "Main 10") and level > 0:
            tag = "hev1" if keep_tag and stream.get("codec_tag_string") == "hev1" else "hvc1"
            # ffprobe does not tell the tier, so this names the usual one, L.
            return f"{tag}.{'1.6' if profile == 'Main' else '2.4'}.L{level}.B0"
        case "av1" if profile == "Main" and level >= 0:
            return f"av01.0.{level:02}M.{10 if '10' in stream.get('pix_fmt', '') else 8:02}"
        case "vp9" if profile == "Profile 0":
            # Matroska files do not tell the level. Browsers accept the short name for WebM only.
            return f"vp09.00.{level:02}.08" if level > 0 else "vp9"
        case "vp8":
            return "vp8"
    return None


def _audio_codec(stream: dict) -> str | None:
    if stream.get("codec_name") == "aac":
        object_type = AAC_PROFILES.get(stream.get("profile", ""))
        return f"mp4a.40.{object_type}" if object_type else None
    return AUDIO_CODECS.get(stream.get("codec_name", ""))
