"""Puts sample media in a folder and makes it a source folder. A second run changes nothing.

Usage: seed_dev.py <app home> <media folder> <folder with sample files>...
"""

import shutil
import sys
from pathlib import Path

from lazy_gallery.db import Database


def main() -> None:
    home, media, *samples = (Path(argument).resolve() for argument in sys.argv[1:])
    for sample in samples:
        for source in sample.rglob("*"):
            target = media / sample.name / source.relative_to(sample)
            if source.is_file() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = Database(home / "gallery.db")
    with db.write() as connection:
        connection.execute(
            """INSERT INTO folders(name, name_key, path, state)
               SELECT 'Sample media', 'sample media', :path, 'ok'
               WHERE NOT EXISTS (SELECT 1 FROM folders WHERE active = 1 AND path = :path)""",
            {"path": str(media)},
        )
    db.close()
    print(f"Sample media is in {media}. A running server finds it at the next scan.")


if __name__ == "__main__":
    main()
