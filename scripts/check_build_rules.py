"""Checks rules for BUILD files that heph does not check. Usage: check_build_rules.py <workspace root>

BUILD files are close enough to Python to run here with stand-ins for the heph functions.
This also sees the targets that a table or a helper function makes.
"""

import re
import sys
from pathlib import Path
from unittest.mock import MagicMock

FORBIDDEN = re.compile(r"/usr(?!/bin/flock\b)\b|/home\b|~|\bpass_env\b|\bruntime_pass_env\b|//@heph/bin:")
NO_HISTORY_DRIVERS = {"nix", "group", "scratch"}


def load_file(path: Path, root: Path, targets: list[dict]) -> dict:
    """Runs a BUILD or .star file. Adds its targets to the list and returns its names."""
    names = {
        "target": lambda **fields: targets.append(fields),
        "heph": MagicMock(),
        "file": lambda path, abs=False: f"file:{path}",
        "glob": lambda pattern, exclude=None, abs=False: f"glob:{pattern}",
    }

    def load(label: str, *symbols: str) -> None:
        star = root / label.removeprefix("//").replace(":", "/")
        loaded = load_file(star, root, targets)
        names.update({symbol: loaded[symbol] for symbol in symbols})

    names["load"] = load
    exec(compile(path.read_text(), path, "exec"), names)
    return names


def flat(value) -> list[str]:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [item for part in value for item in flat(part)]
    return [value] if value else []


def problems(root: Path) -> list[str]:
    found = []
    cache = load_file(root / "defs/cache.star", root, [])
    builds = sorted(root.rglob("BUILD"))
    for path in [*builds, *sorted(root.glob("defs/*.star"))]:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if match := FORBIDDEN.search(line):
                found.append(f"{path.relative_to(root)}:{number}: {match[0]} is not allowed")
    for path in builds:
        targets: list[dict] = []
        load_file(path, root, targets)
        package = path.parent.relative_to(root).as_posix().removeprefix(".")
        for fields in targets:
            address = f"//{package}:{fields['name']}"
            gate = "gate" in flat(fields.get("labels"))
            if "/usr/bin/flock" in str(fields.get("run")) and not gate:
                found.append(f"{address}: only a timing gate can use /usr/bin/flock")
            cached = fields.get("driver") not in NO_HISTORY_DRIVERS and not fields.get("entrypoint")
            if cached and fields.get("cache") not in (cache["SMALL"], cache["BIG"], False):
                found.append(f"{address}: cache must be SMALL, BIG or False")
            deps = flat(fields.get("deps"))
            if package == "":
                deps = [dep.replace(":", "//:", 1) if dep.startswith(":") else dep for dep in deps]
            if "//tools:node" in flat(fields.get("tools")) and "//:sandbox_parents" not in deps:
                found.append(f"{address}: a target that runs Node must depend on //:sandbox_parents")
    return found


if __name__ == "__main__":
    if bad := problems(Path(sys.argv[1])):
        sys.exit("\n".join(bad))
