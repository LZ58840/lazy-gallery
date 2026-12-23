import os
import pwd
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts/check_dev_home.py"


@pytest.fixture
def account(tmp_path):
    (tmp_path / "account/.local/share/lazy-gallery").mkdir(parents=True)
    return tmp_path / "account"


def run(account, home):
    """Runs the script with a stand-in for the password file."""
    code = (
        "import pwd, runpy, types\n"
        f"pwd.getpwuid = lambda uid: types.SimpleNamespace(pw_dir={str(account)!r})\n"
        f"runpy.run_path({str(SCRIPT)!r}, run_name='__main__')\n"
    )
    environment = {name: value for name, value in os.environ.items() if name != "LAZY_GALLERY_HOME"}
    if home is not None:
        environment["LAZY_GALLERY_HOME"] = str(home)
    # HOME must have no effect.
    environment["HOME"] = "/nonexistent"
    return subprocess.run([sys.executable, "-c", code], env=environment, capture_output=True, text=True)


def test_dev_commands_refuse_real_library(account, tmp_path):
    real = account / ".local/share/lazy-gallery"
    link = tmp_path / "link"
    link.symlink_to(real)
    for home in (
        None,
        "",
        real,
        f"{real}/",
        real / "inside",
        link,
        link / "inside",
        f"{real}/../lazy-gallery",
    ):
        result = run(account, home)
        assert result.returncode == 1, home
        assert "LAZY_GALLERY_HOME" in result.stderr


def test_other_folders_are_allowed(account, tmp_path):
    for home in (tmp_path / "home", account / ".local/share/lazy-gallery-dev", account):
        result = run(account, home)
        assert (result.returncode, result.stderr) == (0, ""), home


def test_real_library_of_this_account():
    environment = {
        **os.environ,
        "LAZY_GALLERY_HOME": f"{pwd.getpwuid(os.getuid()).pw_dir}/.local/share/lazy-gallery",
    }
    assert subprocess.run([sys.executable, SCRIPT], env=environment, capture_output=True).returncode == 1
