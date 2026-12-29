# music-sync

Keeps a local MP3 library in step with your Spotify library. It reads your liked
songs, playlists and saved albums, shows what's new, and downloads what you don't
have yet, from Soulseek and, if you switch it on, YouTube. Other downloaders can be added.

```bash
music-sync web    # opens http://127.0.0.1:8765
```

Only download music you have the right to. What's legal depends on the song's
licence and your country.

## Install

You need a Spotify Premium account, a Soulseek account (a new username and password
creates one at the first login), and either Docker or Python 3.11+.

### With Docker

```bash
cp .env.example .env    # then set MUSIC_DIR in it to your music folder
docker compose up -d
```

Open http://127.0.0.1:8765 **on the same computer** and follow the checklist there:

1. **Music folder:** `/music` is filled in already; that's your `MUSIC_DIR`.
2. **Spotify:** on https://developer.spotify.com/dashboard create an app with **Web API**.
   Under **Redirect URIs** add exactly `http://127.0.0.1:8765/callback`. Paste the app's
   Client ID into music-sync, save, and sign in.
3. **Soulseek:** enter your username and password.

Then press **Check Spotify**, untick what you don't want, and press **Download**. The page
says how much space the new songs need.

- `docker compose down` stops it. Your settings are kept in a Docker volume; adding `-v`
  deletes them, but never your music.
- To update: get the new code, then `docker compose up -d --build`.
- "Can't write to /music": set `PUID` and `PGID` in `.env` to the numbers `id` shows.
- On a home server, open the page through an SSH tunnel:
  `ssh -L 8765:127.0.0.1:8765 your-server`. The page has no password, so don't open the
  port to your network.
- Songs are found more often if your router forwards ports 60000 and 60001 to this computer.

### With Python

```bash
python3 -m venv .venv && .venv/bin/pip install .
.venv/bin/music-sync web
```

The checklist is the same, with your real folder instead of `/music`. It can also be done
from the terminal with `music-sync setup` and `music-sync login`.

## Use

The web page does everything, and only this computer can open it. The same things work from
the terminal (with Docker, stop the page first and put `docker compose run --rm` in front):

```bash
music-sync check                  # what changed on Spotify
music-sync list                   # playlists and albums, with their ids
music-sync unselect playlist:ID   # don't download this one (select undoes it)
music-sync download --limit 10    # try 10 songs first
music-sync download               # everything that's new; Ctrl+C stops it cleanly
music-sync download --retry       # also try missing songs again
music-sync missing --csv FILE     # what couldn't be found
music-sync status
```

- Songs are stored once as `Album Artist/Album/Artist - Title.mp3`, with playlist
  files in `Playlists/`. Your own playlist files there are never touched.
- Removing something on Spotify never deletes a music file.
- The `.music-sync` file marks your music folder. Without it (for example when the
  drive isn't plugged in) nothing is downloaded.
- Settings, logins and the log are in `~/.local/share/music-sync` (or
  `$MUSIC_SYNC_DATA`), readable only by you.

## YouTube

Optional, and off at first. Under Settings, switch it on to try songs Soulseek couldn't find.
Only videos with the right artist, title and length are used, so live versions and covers are
skipped. The sound is a bit less good than a 320 kbps MP3. Downloading goes against YouTube's
terms; whether to use it is your decision.

Without Docker it needs `ffmpeg` and either [Deno](https://deno.com) or Node.js 22+. YouTube
changes often: if it stops working, update with `.venv/bin/pip install -U 'yt-dlp[default]'`
(with Docker: `docker compose build --pull --no-cache`).

## Navidrome

Optional. Under Settings in the web page, enter Navidrome's address and login. After each
download (or with `music-sync navidrome`), liked songs, saved albums and followed artists
become favourites and missing covers are added. It never removes anything. This replaces
soulseek-dl's `spotify_view.py`.

If music-sync runs in Docker, `localhost` isn't your computer. Use
`http://host.docker.internal:4533` instead. If Navidrome also runs in Docker and only
listens on `127.0.0.1`, connect the two and use `http://navidrome:4533` (the container's name):

```bash
docker network connect music-sync_default navidrome
```

## Coming from soulseek-dl

Run `setup` with your existing folder, then `music-sync import`, then `check`.
Nothing is downloaded again. After switching, don't run the old `library_sync.py`
on the same folder: it won't know about new songs, and both use `.incoming/`.

## Development

`.venv/bin/pip install -e '.[dev]'`, then `.venv/bin/pytest`. To add a downloader,
follow `music_sync/downloaders/base.py` and list it in `music_sync/downloaders/__init__.py`.

## Licence

GPL-3.0-or-later, see [LICENSE](LICENSE).
