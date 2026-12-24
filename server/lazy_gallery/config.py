"""Settings from config.toml in the app home. See config.example.toml for their meaning."""

import ipaddress
import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

MARKER = ".lazy-gallery"
MARKER_TEXT = b"Lazy Gallery made this folder and deletes old files in it. The next line is its app home.\n"


class ConfigError(Exception):
    """The message is for the user."""


def own_folders(home: Path) -> tuple[Path, ...]:
    """The folders of the app. Each one can be a link, for example to a bigger disk."""
    return home, home / "backups", home / "thumbs", home / "cache"


def claim_folder(folder: Path) -> None:
    """Makes sure that a folder belongs to this app home. Call it before a write or a delete in the folder.

    The marker file shows it, and its second line names the home. Only a new or an empty folder gets the
    marker, because the folder can be a link to a disk with the files of somebody else, or of another home.
    """
    home = folder.parent.resolve()
    marker = folder / MARKER
    owner = ""
    filled = False
    try:
        if marker.is_file():
            owner = os.fsdecode(marker.read_bytes()).partition("\n")[2].strip("\r\n")
        else:
            folder.mkdir(exist_ok=True)
            filled = any(folder.iterdir())
        ours = bool(owner) and Path(owner).resolve() == home
        # A folder in the home moves with it, so an old path in its marker is not a mistake. A link can
        # lead to the folder of another home, also of one inside this home.
        if not ours and not filled and (not owner or not folder.is_symlink()):
            marker.write_bytes(MARKER_TEXT + os.fsencode(f"{home}\n"))
            ours = True
    except OSError as error:
        raise ConfigError(f"The folder {folder} cannot be used: {error.strerror}.") from error
    if filled:
        raise ConfigError(
            f"The folder {folder} has files that Lazy Gallery did not make, so nothing was changed in it. "
            "Move the files away, or link to a new or empty folder."
        )
    if not ours:
        raise ConfigError(
            f"The folder {folder.resolve()} belongs to the app home {owner}, so nothing was changed in it. "
            f"Two app homes cannot share a folder: make {folder} a link to a new or empty folder. "
            f"If you moved the app home from {owner} to {home}, open the file {marker.resolve()} "
            f"in a text editor, replace its second line with {home} and start the server again."
        )


@dataclass(frozen=True)
class Config:
    home: Path
    port: int = 8420
    bind: tuple[str, ...] = ("0.0.0.0", "::")
    allowed_hosts: tuple[str, ...] = ()
    allowed_clients: tuple[str, ...] = ()
    scan_interval_minutes: int = 60
    cache_limit_gb: int = 50
    cache_grace_gb: int = 20
    slideshow_seconds: int = 5
    encoder: str = "libx264"
    stall_seconds: int = 60

    @property
    def database(self) -> Path:
        return self.home / "gallery.db"

    @property
    def backups(self) -> Path:
        return self.home / "backups"

    @property
    def thumbs(self) -> Path:
        return self.home / "thumbs"

    @property
    def cache(self) -> Path:
        return self.home / "cache"


MINIMUM = {
    "port": 0,
    "scan_interval_minutes": 1,
    "cache_limit_gb": 1,
    "cache_grace_gb": 0,
    "slideshow_seconds": 1,
    "stall_seconds": 1,
}


def load_config(home: Path) -> Config:
    """Reads config.toml. A missing file or setting means the default."""
    file = home / "config.toml"
    try:
        settings = tomllib.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        settings = {}
    except ValueError as error:  # also covers text that is not UTF-8
        raise ConfigError(f"{file}: {error}") from error
    types = {field.name: type(field.default) for field in fields(Config) if field.name != "home"}
    values = {}
    for name, value in settings.items():
        if name not in types:
            raise ConfigError(f"{file}: unknown setting {name}")
        if types[name] is tuple:
            if type(value) is not list or not all(isinstance(entry, str) for entry in value):
                raise ConfigError(f"{file}: {name} must be a list of texts")
            value = tuple(value)
        elif type(value) is not types[name]:
            expected = "a whole number" if types[name] is int else "a text"
            raise ConfigError(f"{file}: {name} must be {expected}")
        elif name in MINIMUM and value < MINIMUM[name]:
            raise ConfigError(f"{file}: {name} must be at least {MINIMUM[name]}")
        values[name] = value
    if values.get("port", 0) > 65535:
        raise ConfigError(f"{file}: port must be at most 65535")
    for name, parse in (("bind", ipaddress.ip_address), ("allowed_clients", ipaddress.ip_network)):
        for entry in values.get(name, ()):
            try:
                parse(entry)
            except ValueError as error:
                raise ConfigError(f"{file}: {name}: {error}") from error
    if values.get("bind") == ():
        raise ConfigError(f"{file}: bind must name at least one address")
    for entry in values.get("allowed_hosts", ()):
        if not entry or any(character in entry for character in ":/* "):
            raise ConfigError(f"{file}: allowed_hosts: {entry!r} must be a name, without port or address")
    return Config(home=home, **values)
