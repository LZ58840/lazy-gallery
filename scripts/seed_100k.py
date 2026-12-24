"""Makes an app home with 100,000 items, for the measurements of section 7.4, C20.

Usage: seed_100k.py <empty folder>

The source folders do not exist, so the first scan marks them unavailable and keeps all items.
Each thumbnail is a link to one of 50 images, at the path that media/thumbs.py expects.
bench_query.py checks that the server finds them.
"""

import datetime
import json
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from lazy_gallery.config import claim_folder
from lazy_gallery.db import Database

ITEMS = 100_000
TAGS = 200
ASSIGNMENTS = 500_000
ALBUMS = 50
PICTURES = 50
SMALL_FOLDER_ITEMS = 30
COPIES_OF_FIRST_ITEM = 5000
FOLDERS = ("Photos", "Videos", "Phone", "Small")
SUBFOLDERS = 2000
RARE_TAG = "rare"
NOW = "2026-01-01T00:00:00Z"


def fill(connection, rng: random.Random) -> None:
    connection.executemany(
        "INSERT INTO folders(id, name, name_key, path, state) VALUES (?, ?, ?, ?, 'ok')",
        [
            (number, name, name.casefold(), f"/nonexistent/lazy-gallery/{name}")
            for number, name in enumerate(FOLDERS, 1)
        ],
    )
    first_day = datetime.datetime(2005, 1, 1)
    items, files = [], []
    for item in range(1, ITEMS + 1):
        video = rng.random() < 0.15
        name = f"{'MOV' if video else 'IMG'}_{rng.randrange(10**6):06}.{'mp4' if video else 'jpg'}"
        taken = first_day + datetime.timedelta(seconds=rng.randrange(20 * 365 * 86400))
        probe = {"streams": [{"index": 0, "codec_type": "video", "codec_name": "h264"}]} if video else {}
        items.append(
            (
                item,
                rng.randbytes(32),
                "video" if video else "photo",
                name,
                name.casefold(),
                taken.isoformat(),
                4000,
                3000,
                rng.randrange(1000, 600_000) if video else None,
                json.dumps(probe),
                # 1% is missing. The first item stays, because it has many files.
                NOW if item % 100 == 0 else None,
                NOW,
            )
        )
        chance = rng.random()
        copies = 1 if chance < 0.85 else rng.randint(2, 5) if chance < 0.99 else 20
        for copy in range(COPIES_OF_FIRST_ITEM if item == 1 else copies):
            folder = rng.choices((1, 2, 3), (80, 12, 8))[0]
            if copy == 0 and 1 < item <= SMALL_FOLDER_ITEMS + 1:
                folder = 4
            subfolder = rng.randrange(SUBFOLDERS)
            path = f"{2005 + subfolder // 100}/{subfolder % 100:02}/{item}_{copy}_{name}"
            files.append((item, folder, path, 3_000_000, 10**18, int(item % 100 != 0)))
    connection.executemany(
        """INSERT INTO items(id, content_hash, media_type, name, name_sort, taken_at, taken_from,
             width, height, duration_ms, probe_json, missing_since, created_at)
           VALUES (?, ?, ?, ?, ?, ?, 'metadata', ?, ?, ?, ?, ?, ?)""",
        items,
    )
    # A scan adds files in the order of the folders, not of the items.
    files.sort(key=lambda file: file[1:3])
    connection.executemany(
        "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns, present) VALUES (?, ?, ?, ?, ?, ?)",
        files,
    )

    names = [f"tag {number}" for number in range(1, TAGS)] + [RARE_TAG]
    connection.executemany(
        "INSERT INTO tags(id, name, name_key) VALUES (?1, ?2, ?2)", list(enumerate(names, 1))
    )
    rare = {(item, TAGS) for item in range(5001, 15001, 1000)}
    pairs: dict[tuple[int, int], None] = dict.fromkeys(sorted(rare))
    weights = [1 / number for number in range(1, TAGS)]
    while len(pairs) < ASSIGNMENTS:
        tags = rng.choices(range(1, TAGS), weights, k=1000)
        pairs.update(dict.fromkeys((rng.randint(1, ITEMS), tag) for tag in tags))
    connection.executemany(
        "INSERT INTO item_tags(item_id, tag_id, created_at) VALUES (?, ?, ?)",
        [(*pair, NOW) for pair in sorted(list(pairs)[:ASSIGNMENTS])],
    )

    for album in range(1, ALBUMS + 1):
        saved = "type=video&tag=tag%202&sort=name" if album == ALBUMS else None
        connection.execute(
            "INSERT INTO albums(id, name, kind, query, created_at) VALUES (?, ?, ?, ?, ?)",
            (album, f"Album {album}", "query" if saved else "manual", saved, NOW),
        )
        if not saved:
            members = rng.sample(range(1, ITEMS + 1), 50 if album == 1 else 1000)
            connection.executemany(
                "INSERT INTO album_items(album_id, item_id, added_at) VALUES (?, ?, ?)",
                [(album, item, NOW) for item in sorted(members)],
            )


def make_thumbs(home: Path, rng: random.Random) -> None:
    pictures = home / "thumbs" / "pictures"
    claim_folder(home / "thumbs")
    pictures.mkdir()
    for number in range(PICTURES):
        image = Image.new("RGB", (400, 300) if number % 2 else (300, 400), "gray")
        color = tuple(rng.randrange(256) for _ in range(3))
        ImageDraw.Draw(image).ellipse((40, 40, 260, 260), fill=color)
        image.save(pictures / f"{number}.webp", quality=80)
    for item in range(1, ITEMS + 1):
        link = home / "thumbs" / str(item // 1000) / f"{item}-1.webp"
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(f"../pictures/{item % PICTURES}.webp")


def main() -> None:
    home = Path(sys.argv[1])
    home.mkdir(parents=True, exist_ok=True)
    rng = random.Random(1)
    db = Database(home / "gallery.db")
    with db.write() as connection:
        fill(connection, rng)
    db.close()
    make_thumbs(home, rng)


if __name__ == "__main__":
    main()
