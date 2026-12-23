"""Settings from config.toml in the app home. See config.example.toml for their meaning."""

import ipaddress
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


class ConfigError(Exception):
    """The message is for the user."""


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
