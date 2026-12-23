# Lazy Gallery

Shows the photos and videos in your folders as a gallery in the web browser, with tags, albums and
slideshows. It never changes your media files.

> **Do not make Lazy Gallery reachable from the internet.** It has no login. Every device that
> reaches it can see all media, change tags and albums, and add any folder that the server account
> can read. Do not forward a router port to it. To use it away from home, use a VPN such as Tailscale.

## Install and run

You need Linux, [Nix](https://nixos.org/download/) and [heph](https://hephbuild.github.io/), in the
version that `.hephconfig` names. heph supplies all other tools.

```sh
heph run //:serve -- --home ~/.local/share/lazy-gallery
```

The option `--home` names the *app home*, the folder for the database, thumbnails, converted videos
and backups. It must be on a local disk. There is no default. Run only one server for each app home.
The server creates or updates the database when it starts. To keep converted videos on a bigger disk,
replace the folder `cache` in the app home with a link to a new or empty folder there.

Open `http://<name or address of the machine>:8420` on any device in your network. Ctrl-C stops the
server.

## Settings

Copy `config.example.toml` to `config.toml` in the app home. It explains every setting. Restart the
server after a change. The options `--host` and `--port` replace `bind` and `port`.

The server refuses a client that is not in the home network or a VPN, and a host name that it does
not know. The error message names the setting that allows it: `allowed_clients` or `allowed_hosts`.

A reverse proxy on the same machine hides the real client address, because the server ignores
forwarded-address headers. The proxy must then refuse foreign clients itself.

## Backup and restore

Each day the server copies the database to `backups/` in the app home and keeps the newest 7 copies.
A copy holds the tags, albums and source folders. It does not hold your media files. The copies are
on the same disk as the database, so also copy them to another disk.

To restore a copy, stop the server first. Set the two values and run these commands:

<!-- restore -->
```sh
home=~/.local/share/lazy-gallery
day=2026-01-31

test -f "$home/backups/gallery-$day.db"
old="$home/before-restore-$(date +%Y%m%d-%H%M%S)"
mkdir "$old"
for name in gallery.db gallery.db-wal gallery.db-shm thumbs cache; do
  if [ -e "$home/$name" ]; then mv "$home/$name" "$old/"; fi
done
cp "$home/backups/gallery-$day.db" "$home/gallery.db"
```

Always move `gallery.db-wal` away together with `gallery.db`. SQLite can otherwise damage the restored
database. The server makes thumbnails and converted videos again. Clear the browser cache if a wrong
thumbnail appears. When everything works, delete the `before-restore` folder.

## Development

Orca runs the setup steps in `orca.yaml` for a new worktree. In any other checkout, run them once with
the command at the top of that file.

| Need | Command |
|---|---|
| Development server with reload | `heph run //:dev` |
| Built page and real server | `heph run //:serve` |
| Update the database; add sample media | `heph run //:migrate`; `heph run //:seed_dev` |
| All checks | `heph run check //...` and `heph validate` |
| Checks without a browser | `heph run -e 'label(check) && !label(e2e)'` |
| One test file | `heph run //server:pytest -- server/tests/test_jobs.py` |
| Fix the format | `heph run fix //...` |

To test the HLS player of the browser itself, for example on an iPad, add `native=1` to the address of a
video, as in `/item/5?native=1`. The page then does not use hls.js.

These commands use the app home and the ports in `.env`. They refuse to use the real library in
`~/.local/share/lazy-gallery`. Only `//:serve` with `--home` opens it. `//:dev` and `//:serve` use the
same port, so run one at a time. `//:dev` listens only on this machine.
