"""Stops a development command that would use the real library. Reads LAZY_GALLERY_HOME.

The real library belongs to the account, so its place comes from the password file, not from HOME.
"""

import os
import pwd
import sys
from pathlib import Path


def problem(home: str | None, account_home: str) -> str | None:
    if not home:
        return "LAZY_GALLERY_HOME is not set. The setup steps in orca.yaml write it to .env."
    real = Path(account_home, ".local/share/lazy-gallery").resolve()
    if Path(home).resolve().is_relative_to(real):
        return f"LAZY_GALLERY_HOME names the real library, {real}. Development commands do not use it."
    return None


if __name__ == "__main__":
    sys.exit(problem(os.environ.get("LAZY_GALLERY_HOME"), pwd.getpwuid(os.getuid()).pw_dir))
