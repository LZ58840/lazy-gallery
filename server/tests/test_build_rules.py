import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts/check_build_rules.py"
CACHE = 'SMALL = {"enabled": True, "history": 50}\nBIG = {"enabled": True, "history": 10}\n'


def check(root: Path, build: str) -> subprocess.CompletedProcess:
    (root / "defs").mkdir()
    (root / "defs/cache.star").write_text(CACHE)
    (root / "web").mkdir()
    (root / "web/BUILD").write_text('load("//defs/cache.star", "SMALL")\n' + build)
    return subprocess.run(
        [sys.executable, SCRIPT, root], capture_output=True, text=True, env=os.environ, check=False
    )


@pytest.mark.parametrize(
    "build",
    [
        'target(name = "a", run = "true", cache = SMALL)',
        'target(name = "a", run = "true", cache = False)',
        'target(name = "a", driver = "nix")',
        'target(name = "a", entrypoint = True)',
        'target(name = "a", tools = ["//tools:node"], deps = ["//:sandbox_parents"], cache = SMALL)',
        'target(name = "a", labels = ["gate"], run = "/usr/bin/flock 9", cache = False)',
    ],
)
def test_allowed(tmp_path, build):
    result = check(tmp_path, build)
    assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.parametrize(
    ("build", "message"),
    [
        ('target(name = "a", run = "true")', "//web:a: cache must be"),
        ('target(name = "a", cache = {"enabled": True, "history": 2})', "//web:a: cache must be"),
        ('[target(name = n, run = "true") for n in ["a", "b"]]', "//web:b: cache must be"),
        ('target(name = "a", tools = ["//tools:node"], cache = SMALL)', "must depend on //:sandbox_parents"),
        ('target(name = "a", run = "/usr/bin/flock 9", cache = False)', "only a timing gate"),
        ('target(name = "a", run = "/usr/bin/env", cache = SMALL)', "web/BUILD:2: /usr is not allowed"),
        ('target(name = "a", run = "cat /home/x", cache = SMALL)', "/home is not allowed"),
        ('target(name = "a", run = "cat ~/x", cache = SMALL)', "~ is not allowed"),
        ('target(name = "a", pass_env = ["X"], cache = SMALL)', "pass_env is not allowed"),
        ('target(name = "a", tools = ["//@heph/bin:ls"], cache = SMALL)', "//@heph/bin: is not allowed"),
    ],
)
def test_refused(tmp_path, build, message):
    result = check(tmp_path, build)
    assert result.returncode == 1
    assert message in result.stderr
