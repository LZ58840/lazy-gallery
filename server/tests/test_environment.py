"""Checks the tools and packages that heph supplies. Uses no app code."""

import io
import os
import sqlite3
import subprocess
import sys

import pillow_heif
from PIL import Image


def test_python():
    assert sys.version_info[:2] == (3, 14)


def test_sqlite():
    # Older versions have a corruption bug in write-ahead-log mode.
    assert sqlite3.sqlite_version_info >= (3, 51, 3)


def test_ffmpeg_encoders():
    listing = subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, check=True
    ).stdout
    encoders = {line.split()[1] for line in listing.splitlines() if len(line.split()) > 1}
    assert {"libx264", "aac"} <= encoders


def test_ffprobe_runs():
    subprocess.run(["ffprobe", "-version"], capture_output=True, check=True)


def test_heic_decoding():
    file = io.BytesIO()
    pillow_heif.from_pillow(Image.new("RGB", (64, 48), (200, 30, 30))).save(file, quality=90)
    pillow_heif.register_heif_opener()
    with Image.open(file) as image:
        assert image.format == "HEIF"
        assert image.size == (64, 48)
        red, green, blue = image.convert("RGB").getpixel((32, 24))
    assert red > 150
    assert green < 80
    assert blue < 80


def test_runtime_packages_work_without_development_packages():
    code = "import fastapi, uvicorn, pydantic_core, PIL.Image, pillow_heif; print(PIL.__file__)"
    site = os.environ["LG_SITE"]
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": site},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.startswith(site)
