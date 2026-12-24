"""Create one family of test media: make_fixtures.py --family NAME --out DIR.

Two runs give equal bytes: fixed noise seeds, bit-exact flags and one encoder thread.
Modification times are fixed too, but heph does not keep them in its cache. A test that
depends on a modification time must set it on its own copy with os.utime.
"""

import argparse
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, UnidentifiedImageError
from pillow_heif import register_heif_opener

MTIME = 1_600_000_000  # 2020-09-13 12:26:40 UTC
SEED = 1
VIDEO_SUFFIXES = {".avi", ".flv", ".mkv", ".mov", ".mp4", ".mpg", ".ts"}

EXIF_IFD = 0x8769
DATE_TIME_ORIGINAL = 0x9003
ORIENTATION = 0x0112

# -bf 2 and -g 15 are what DVD and broadcast encoders use.
MPEG2 = "-c:v mpeg2video -b:v 8M -maxrate 12M -bufsize 4M -bf 2 -g 15 -pix_fmt yuv420p"
MPEG4 = "-c:v mpeg4 -b:v 4M -pix_fmt yuv420p"
H264 = "-c:v libx264 -preset veryfast -crf 23 -profile:v high -level 3.1 -pix_fmt yuv420p"
HEVC = (
    "-c:v libx265 -preset ultrafast -crf 24 -pix_fmt yuv420p10le "
    "-x265-params pools=none:frame-threads=1:wpp=0:info=0:log-level=error"
)
AAC = "-c:a aac -b:a 128k"
MP2 = "-c:a mp2 -b:a 192k"
# The MP3 encoder starts before 0. Without this option, AVI video gets a gap after its first frame.
MP3 = "-c:a libmp3lame -b:a 128k -avoid_negative_ts disabled"

# The property that each file exists for, as describe() prints it.
EXPECTED = {
    "h264_aac.mp4": "h264 1280x720 30.0 fps 10 s, aac 10 s",
    "h264_aac.mkv": "h264 1280x720 30.0 fps 10 s, aac 10 s",
    "h264_aac.flv": "h264 1280x720 30.0 fps 10 s, aac 10 s",
    "mpeg2_1080p_10min.mpg": "mpeg2video 1920x1080 25.0 fps 600 s, mp2 600 s",
    "mpeg4_mp3.avi": "mpeg4 1280x720 30.0 fps 10 s, mp3 10 s",
    "film_rate.mpg": "mpeg2video 1280x720 23.98 fps 10 s, mp2 10 s",
    "vfr.mkv": "h264 1280x720 variable fps 10 s, aac 10 s",
    "long_audio.mkv": "h264 1280x720 30.0 fps 6 s, aac 10 s",
    "silent.avi": "mpeg4 1280x720 30.0 fps 10 s",
    "odd_size.avi": "mpeg4 641x361 30.0 fps 10 s, mp3 10 s",
    "rotated.mov": "h264 1280x720 rotation 90 30.0 fps 10 s, aac 10 s",
    "hevc_4k.mkv": "hevc 3840x2160 30.0 fps 6 s, aac 6 s",
    "truncated.mp4": "unreadable",
    "playlist_as.mp4": "unreadable",
    "playlist_target.ts": "h264 640x360 30.0 fps 2 s, aac 2 s",
    "zero.jpg": "unreadable",
    "text_as.jpg": "unreadable",
    "exif_date.jpg": "JPEG 640x480 date 2021:06:15 12:30:45",
    "exif_rotated.jpg": "JPEG 480x640 orientation 6",
    "no_exif.jpg": "JPEG 640x480",
    "photo.png": "PNG 640x480",
    "photo.webp": "WEBP 640x480",
    "photo.gif": "GIF 640x480",
    "photo.heic": "HEIF 640x480",
    "photo.tiff": "TIFF 640x480",
}


def ffmpeg(*args: str | Path) -> None:
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args]
    subprocess.run(command, check=True)


def encode(
    path: Path,
    codecs: str,
    *,
    size: str = "1280x720",
    rate: str = "30",
    seconds: int = 10,
    audio_seconds: int | None = None,
    extra_filter: str = "",
) -> None:
    """Encode a noisy test pattern with a beep each second; audio_seconds=0 means no audio."""
    # Without noise the picture encodes much faster than real video and hides a slow start.
    video = f"testsrc2=size={size}:rate={rate}:duration={seconds},noise=alls=8:allf=t:all_seed={SEED}"
    inputs = ["-f", "lavfi", "-i", video + extra_filter]
    if audio_seconds is None:
        audio_seconds = seconds
    if audio_seconds:
        audio = f"sine=frequency=220:beep_factor=4:sample_rate=48000:duration={audio_seconds}"
        inputs += ["-f", "lavfi", "-i", audio, "-ac", "2"]
    bitexact = "-threads 1 -fflags +bitexact -flags:v +bitexact -flags:a +bitexact"
    ffmpeg(*inputs, *codecs.split(), *bitexact.split(), path)


def copy_streams(source: Path, target: Path, *input_options: str) -> None:
    ffmpeg(*input_options, "-i", source, "-c", "copy", "-fflags", "+bitexact", target)


def describe_video(path: Path) -> str:
    streams = "stream=index,codec_name,codec_type,width,height:stream_side_data=rotation"
    entries = f"{streams}:packet=stream_index,pts_time"
    command = ["ffprobe", "-v", "error", "-show_entries", entries, "-of", "json", path]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        return "unreadable"
    data = json.loads(result.stdout)
    parts = []
    for stream in data["streams"]:
        packets = [p for p in data["packets"] if p["stream_index"] == stream["index"]]
        # MPEG-PS has no display time for a few frames, which leaves a few long gaps.
        times = sorted(float(p["pts_time"]) for p in packets if "pts_time" in p)
        span = times[-1] - times[0]
        text = stream["codec_name"]
        if stream["codec_type"] == "video":
            text += f" {stream['width']}x{stream['height']}"
            for side_data in stream.get("side_data_list", []):
                if rotation := side_data.get("rotation"):
                    text += f" rotation {rotation}"
            gaps = [b - a for a, b in itertools.pairwise(times)]
            limit = 1.5 * min(gaps)
            long_gaps = sum(gap > limit for gap in gaps)
            variable = long_gaps > len(gaps) / 100
            text += " variable fps" if variable else f" {round((len(packets) - 1) / span, 2)} fps"
        parts.append(f"{text} {round(span)} s")
    return ", ".join(parts)


def describe_photo(path: Path) -> str:
    try:
        with Image.open(path) as image:
            image.load()
            exif = image.getexif()
            text = f"{image.format} {image.width}x{image.height}"
    except UnidentifiedImageError:
        return "unreadable"
    if date := exif.get_ifd(EXIF_IFD).get(DATE_TIME_ORIGINAL):
        text += f" date {date}"
    if orientation := exif.get(ORIENTATION):
        text += f" orientation {orientation}"
    return text


def check(path: Path) -> None:
    describe = describe_video if path.suffix in VIDEO_SUFFIXES else describe_photo
    if (found := describe(path)) != EXPECTED[path.name]:
        sys.exit(f"{path.name}: expected {EXPECTED[path.name]!r}, found {found!r}")


def direct(out: Path) -> None:
    encode(out / "h264_aac.mp4", f"{H264} {AAC} -movflags +faststart")


def remux(out: Path) -> None:
    encode(out / "h264_aac.mkv", f"{H264} {AAC}")
    copy_streams(out / "h264_aac.mkv", out / "h264_aac.flv")


def mpeg2_long(out: Path) -> None:
    encode(out / "mpeg2_1080p_10min.mpg", f"{MPEG2} {MP2}", size="1920x1080", rate="25", seconds=600)


def mpeg4(out: Path) -> None:
    encode(out / "mpeg4_mp3.avi", f"{MPEG4} {MP3}")


def edge_timing(out: Path) -> None:
    encode(out / "film_rate.mpg", f"{MPEG2} {MP2}", rate="24000/1001")
    # 30 fps and 10 fps take turns, 2 seconds each.
    vfr = r",select=lt(mod(t\,4)\,2)+not(mod(n\,3))"
    encode(out / "vfr.mkv", f"{H264} {AAC} -fps_mode vfr", extra_filter=vfr)
    encode(out / "long_audio.mkv", f"{H264} {AAC}", seconds=6, audio_seconds=10)
    encode(out / "silent.avi", MPEG4, audio_seconds=0)


def edge_frame(out: Path) -> None:
    # testsrc2 rounds odd sizes down, so cut one row and one column off.
    encode(out / "odd_size.avi", f"{MPEG4} {MP3}", size="642x362", extra_filter=",crop=641:361:0:0:exact=1")
    with tempfile.TemporaryDirectory() as tmp:
        upright = Path(tmp) / "upright.mov"
        encode(upright, f"{H264} {AAC}")
        copy_streams(upright, out / "rotated.mov", "-display_rotation", "90")


def hevc_4k(out: Path) -> None:
    encode(out / "hevc_4k.mkv", f"{HEVC} {AAC}", size="3840x2160", seconds=6)


def hostile(out: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        whole = Path(tmp) / "whole.mp4"
        encode(whole, f"{H264} {AAC}", size="640x360", seconds=2)
        data = whole.read_bytes()
    # The index of this MP4 is at its end, so the cut removes it.
    (out / "truncated.mp4").write_bytes(data[: len(data) // 2])
    (out / "zero.jpg").write_bytes(b"")
    (out / "text_as.jpg").write_text("This is text, not a JPEG image.\n")
    # The target is a real clip: a server that follows the playlist gets a playable video.
    encode(out / "playlist_target.ts", f"{H264} {AAC}", size="640x360", seconds=2)
    (out / "playlist_as.mp4").write_text(
        "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\nplaylist_target.ts\n#EXT-X-ENDLIST\n"
    )


def picture(seed: int = SEED) -> Image.Image:
    """Return a noisy 640x480 picture whose text shows which way is up."""
    noise = Image.frombytes("RGB", (640, 480), random.Random(seed).randbytes(640 * 480 * 3))
    colors = Image.merge(
        "RGB", [Image.linear_gradient("L").rotate(90 * i).resize((640, 480)) for i in range(3)]
    )
    image = Image.blend(colors, noise, 0.1)
    ImageDraw.Draw(image).text((40, 40), f"TOP LEFT {seed}", fill="white", font_size=48)
    return image


def photos(out: Path) -> None:
    image = picture()
    dated = Image.Exif()
    dated.get_ifd(EXIF_IFD)[DATE_TIME_ORIGINAL] = "2021:06:15 12:30:45"
    turned = Image.Exif()
    turned[ORIENTATION] = 6  # turn 90 degrees clockwise to show it
    image.save(out / "exif_date.jpg", exif=dated)
    image.save(out / "no_exif.jpg")
    image.transpose(Image.Transpose.ROTATE_90).save(out / "exif_rotated.jpg", exif=turned)
    image.save(out / "photo.png")
    image.save(out / "photo.webp")
    image.save(out / "photo.gif")
    image.save(out / "photo.heic")
    image.save(out / "photo.tiff")


def copies(out: Path) -> None:
    for folder in ("a", "b", "c"):
        (out / folder).mkdir(exist_ok=True)
    original = out / "a" / "photo.jpg"
    image = picture()
    image.save(original)
    shutil.copyfile(original, out / "b" / "photo.jpg")
    shutil.copyfile(original, out / "c" / "renamed_later.jpg")

    ImageDraw.Draw(image).rectangle((400, 300, 600, 440), fill="red")
    image.save(out / "b" / "photo_edited.jpg")

    # Bytes after the end marker of a JPEG are ignored, so padding makes the sizes equal.
    pair = [out / "a" / "same_size_1.jpg", out / "a" / "same_size_2.jpg"]
    for seed, path in enumerate(pair, start=2):
        picture(seed).save(path)
    size = max(path.stat().st_size for path in pair)
    for path in pair:
        path.write_bytes(path.read_bytes().ljust(size, b"\0"))


FAMILIES = {
    family.__name__: family
    for family in (
        direct,
        remux,
        mpeg2_long,
        mpeg4,
        edge_timing,
        edge_frame,
        hevc_4k,
        hostile,
        photos,
        copies,
    )
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--family", required=True, choices=FAMILIES)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    register_heif_opener()
    args.out.mkdir(parents=True, exist_ok=True)
    FAMILIES[args.family](args.out)
    for path in args.out.rglob("*"):
        if path.is_file():
            if args.family != "copies":
                check(path)
            later = 3600 if path.stem.endswith("_later") else 0
            os.utime(path, (MTIME + later, MTIME + later))


if __name__ == "__main__":
    main()
