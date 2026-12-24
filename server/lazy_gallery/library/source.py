"""The only module that lists or opens source files, or gives ffmpeg a path. It never writes to them.

    resolve_folder(path, home)            checks a source folder, and returns its path without symlinks
    list_folder(root, "2024/trip")        the entries of one folder, without symlinks and hidden entries
    with open_source(root, rel_path) as file: ...     a checked, open file for reading
    ffmpeg_input(root, rel_path)          a checked "file:/..." argument. Call it just before ffmpeg starts.

root is folders.path, which had no symlinks when it was added, and rel_path is files.rel_path. If root is
behind a symlink now, everything in it is outside. open_source() and ffmpeg_input() raise an OSError if
the file is gone, cannot be read, is not a regular file, or is outside the source folder.
To check that a file has not changed, compare file_state(file) with size and mtime_ns of the files row.
"""

import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from ..config import own_folders

# Extension: content type. Only these files are indexed. SVG is not here, because it can hold scripts.
PHOTO_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jpe": "image/jpeg",
    ".jfif": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
VIDEO_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".flv": "video/x-flv",
    ".f4v": "video/mp4",
    ".wmv": "video/x-ms-wmv",
    ".asf": "video/x-ms-asf",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
    ".vob": "video/mpeg",
    ".ts": "video/mp2t",
    ".mts": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".3gp": "video/3gpp",
    ".3g2": "video/3gpp2",
    ".ogv": "video/ogg",
}


class OutsideSource(OSError):
    """The path is not a regular file inside its source folder."""


class BadFolder(Exception):
    """The folder cannot be a source folder. The message is for the user."""


def overlaps(a: str | Path, b: str | Path) -> bool:
    """True if two resolved paths are equal, or one lies inside the other."""
    return Path(a).is_relative_to(b) or Path(b).is_relative_to(a)


def resolve_folder(path: str, home: Path) -> str:
    """Checks one folder on the disk. Other source folders are not checked here."""
    try:
        path.encode()
        if not os.path.isabs(path):
            raise BadFolder("The path must be absolute, for example /home/me/Photos.")
        resolved = os.path.realpath(path, strict=True)
        with os.scandir(resolved) as entries:
            next(entries, None)
        if not os.access(resolved, os.R_OK | os.X_OK):
            raise PermissionError
    except FileNotFoundError:
        raise BadFolder("This folder does not exist.") from None
    except NotADirectoryError:
        raise BadFolder("This is not a folder.") from None
    except PermissionError:
        raise BadFolder("The server is not allowed to read this folder.") from None
    except ValueError:  # a character that no path can have
        raise BadFolder("The path is not valid.") from None
    except OSError as error:
        raise BadFolder(f"This folder cannot be read: {error.strerror}.") from None
    if any(overlaps(resolved, os.path.realpath(own)) for own in own_folders(home)):
        raise BadFolder("This folder contains, or is inside, the folder with the app data.")
    return resolved


def subfolders(path: str) -> list[str]:
    """The names of the folders in one folder of the server, for the folder browser."""
    names = []
    with os.scandir(path) as entries:
        for entry in entries:
            try:
                entry.name.encode()
                if entry.is_dir():
                    names.append(entry.name)
            except OSError, UnicodeEncodeError:
                pass
    return sorted(names, key=lambda name: (name.casefold(), name))


def _extension(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def media_type(name: str) -> str | None:
    """Returns "photo", "video", or None for a file that is not indexed."""
    extension = _extension(name)
    return "photo" if extension in PHOTO_TYPES else "video" if extension in VIDEO_TYPES else None


def content_type(name: str) -> str:
    """The value for the Content-Type header."""
    extension = _extension(name)
    return PHOTO_TYPES.get(extension) or VIDEO_TYPES.get(extension) or "application/octet-stream"


@dataclass(frozen=True, slots=True)
class SourceFile:
    rel_path: str
    size: int
    mtime_ns: int
    media_type: str
    seen_ns: int  # the clock when size and mtime_ns were read


@dataclass(slots=True)
class Listing:
    empty: bool = True  # no entry of any kind
    files: list[SourceFile] = field(default_factory=list)  # photos and videos
    folders: list[str] = field(default_factory=list)  # relative paths
    unreadable: list[str] = field(default_factory=list)  # relative paths
    bad_names: list[str] = field(default_factory=list)  # not valid UTF-8; made printable here


def list_folder(root: str | Path, rel_path: str = "") -> Listing:
    """Lists one folder. Symlinks, hidden entries and the recycle bin of Windows are left out.

    The folder itself can be hidden. Raises an OSError if it cannot be read.
    """
    folder = os.path.join(root, rel_path)
    _check_inside(root, os.path.realpath(folder, strict=True))
    listing = Listing()
    with os.scandir(folder) as entries:
        for entry in entries:
            listing.empty = False
            # Also the trash of Linux and macOS, and the "._" files that macOS adds.
            if entry.name.startswith(".") or entry.name.upper() == "$RECYCLE.BIN":
                continue
            path = f"{rel_path}/{entry.name}" if rel_path else entry.name
            try:
                path.encode()
            except UnicodeEncodeError:
                listing.bad_names.append(os.fsencode(path).decode(errors="backslashreplace"))
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    listing.folders.append(path)
                elif (kind := media_type(entry.name)) and entry.is_file(follow_symlinks=False):
                    found = entry.stat(follow_symlinks=False)
                    if not -(2**63) <= found.st_mtime_ns < 2**63:  # more than the database can hold
                        listing.unreadable.append(path)
                        continue
                    listing.files.append(
                        SourceFile(path, found.st_size, found.st_mtime_ns, kind, time.time_ns())
                    )
            except FileNotFoundError:
                pass  # deleted since the listing started
            except OSError:
                listing.unreadable.append(path)
    # The order on the disk is arbitrary. New items get their ids in this order.
    listing.files.sort(key=lambda file: file.rel_path)
    listing.folders.sort()
    return listing


def open_source(root: str | Path, rel_path: str) -> BinaryIO:
    """Opens a source file for reading. Use this handle, and do not open the path again."""
    return _open_checked(root, rel_path)[0]


def ffmpeg_input(root: str | Path, rel_path: str) -> str:
    """The argument for -i. It is an absolute path after "file:", so it cannot look like an option."""
    file, resolved = _open_checked(root, rel_path)
    file.close()
    return f"file:{resolved}"


def file_state(file: BinaryIO) -> tuple[int, int]:
    """Size and modification time in nanoseconds of an open file."""
    found = os.fstat(file.fileno())
    return found.st_size, found.st_mtime_ns


def changed_at(root: str | Path, rel_path: str) -> float:
    """When the content or the permissions of a file were changed last. 0 if that cannot be found."""
    try:
        return os.stat(os.path.join(root, rel_path), follow_symlinks=False).st_ctime
    except OSError:
        return 0


def _open_checked(root: str | Path, rel_path: str) -> tuple[BinaryIO, str]:
    path = os.path.join(root, rel_path)
    # Without O_NONBLOCK, a named pipe would block here. Windows has no such flag, and needs O_BINARY.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    file = os.fdopen(os.open(path, flags), "rb")
    try:
        opened = os.fstat(file.fileno())
        if not stat.S_ISREG(opened.st_mode):
            raise OutsideSource(f"not a regular file: {path}")
        resolved = os.path.realpath(path, strict=True)
        _check_inside(root, resolved)
        if not os.path.samestat(opened, os.stat(resolved)):
            raise OutsideSource(f"the file was replaced while it was opened: {path}")
    except BaseException:
        file.close()
        raise
    return file, resolved


def _check_inside(root: str | Path, resolved: str) -> None:
    if not Path(resolved).is_relative_to(root):
        raise OutsideSource(f"outside the source folder: {resolved}")
