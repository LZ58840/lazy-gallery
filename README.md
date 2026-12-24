# Lazy Gallery

Shows the photos and videos in your folders as a gallery in the web browser, with tags, albums and
slideshows. It never changes your media files.

> **Do not make Lazy Gallery reachable from the internet.** It has no login. Every device that
> reaches it can see all media, change tags and albums, and add any folder that the server account
> can read. Do not forward a router port to it. To use it away from home, use a VPN such as Tailscale.

## Install and run

You need Linux on an x86-64 processor (Intel or AMD), [Nix](https://nixos.org/download/) and [heph](https://hephbuild.github.io/), in the
version that `.hephconfig` names. heph supplies all other tools. Run this command in the folder of this
file. The first start takes some minutes, because heph gets the tools.

```sh
heph run //:serve -- --home ~/.local/share/lazy-gallery
```

Open `http://<name or address of the machine>:8420` on any device in your network. Go to *Folders* and
add the folders with your photos and videos. They appear in the library while the scan runs. Files and
folders in them whose names start with a dot, and the recycle bin of Windows, are left out. Ctrl-C stops
the server.

Over plain `http` the page cannot keep the screen on, so the screen can turn off in a slideshow of photos:
set a longer auto-lock time on the device.

## The app home

The option `--home` names the *app home*, the folder for the database, thumbnails, converted videos
and backups. There is no default. The server creates the folder and the database. The app home must be
on a local disk. Run only one server for each app home.

To put converted videos on a bigger disk, stop the server and replace the folder `cache` in the app
home with a link to a new or empty folder there. You can do the same with `thumbs` and `backups`. Two app
homes must not share such a folder. The server refuses to start if a folder belongs to another app home.

To move the app home, stop the server, move the folder and start with the new `--home`. If a folder in
it is a link, the server then names a file and the line that you must change in it.

## Settings

To change a setting, copy `config.example.toml` to `config.toml` in the app home. It explains every setting. Restart the
server after a change. The options `--host` and `--port` replace `bind` and `port`.

The server refuses a client that is not in the home network or a VPN, and a host name that it does
not know. The error message names the setting that allows it: `allowed_clients` or `allowed_hosts`.

A reverse proxy on the same machine hides the real client address, because the server ignores
forwarded-address headers. The proxy must then refuse foreign clients itself.

## Backup and restore

The server copies the database to `backups` in the app home. It does this soon after a change, at most
once in an hour, and when it stops. There is one copy for each day, with the last state of that day. The
server keeps the newest 7 copies. It makes no copy while the library is empty.

A copy holds the tags, albums and source folders. It does not hold your media files. The copies are on
the same disk as the database, so also copy them to another disk, or make `backups` a link to a folder
on another disk.

To restore a copy, stop the server first. `ls ~/.local/share/lazy-gallery/backups` shows the days. Set
`home` and `day`, and run all of these commands together:

<!-- restore -->
```sh
(
set -eu
home=~/.local/share/lazy-gallery
day=2026-01-31

test -f "$home/backups/gallery-$day.db"
old="$home/before-restore-$(date +%Y%m%d-%H%M%S)"
mkdir "$old"
for name in gallery.db gallery.db-wal gallery.db-shm; do
  if [ -e "$home/$name" ]; then mv "$home/$name" "$old/"; fi
done
rm -rf "$home"/thumbs/[0-9]*
cp "$home/backups/gallery-$day.db" "$home/gallery.db"
)
```

Always move `gallery.db-wal` away together with `gallery.db`. SQLite can otherwise damage the restored
database. The commands delete the thumbnails, and the next start deletes the converted videos, because
they can belong to other items now. The server makes them again. Links to other disks stay as they are.

If you lost the whole app home, make a new folder for it, and in it the links to other disks again, if you had
any. Start the server once with this folder as `--home`, and stop it. Then put your copy into `backups`, if it
is not there, and run the commands above.

Clear the browser cache if a wrong thumbnail appears. When everything works, delete the `before-restore`
folder.

## Development

Orca runs the setup steps in `orca.yaml` for a new worktree. In any other checkout, run them once with
the command at the top of that file.

| Need | Command |
|---|---|
| Development server with reload | `heph run //:dev` |
| Built page and real server | `heph run //:serve` |
| Update the database; add sample media | `heph run //:migrate`; `heph run //:seed_dev` |
| All checks | `heph run check //...`, `heph run build-format-check //...` and `heph validate` |
| Checks without a browser | `heph run -e 'label(check) && !label(e2e)'` |
| One test file | `heph run //server:pytest -- server/tests/test_jobs.py` |
| Fix the format | `heph run fix //...` |

To test the HLS player of the browser itself, for example on an iPad, add `native=1` to the address of a
video, as in `/item/5?native=1`. The page then does not use hls.js.

The commands above use the app home and the ports in `.env`. They refuse to use the real library in
`~/.local/share/lazy-gallery`. Only `//:serve` with `--home` opens it. `//:dev` and `//:serve` use the
same port, so run one at a time. `//:dev` listens only on this machine.
