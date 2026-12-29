# music-sync

Keeps a local MP3 library in step with your Spotify library. It reads your liked
songs, playlists and saved albums, shows what's new, and downloads what you don't
have yet, from Soulseek and, if you switch it on, YouTube. Other downloaders can be added.

Only download music you have the right to. What's legal depends on the song's
licence and your country.

## Install

**1. Start it.** You need [Docker](https://docs.docker.com/get-docker/). In a terminal:

```bash
mkdir music-sync
cd music-sync
curl -O https://raw.githubusercontent.com/xlucasdemelo/music-sync/main/compose.yaml
docker compose up -d
```

**2. Open http://127.0.0.1:8765** on the same computer.

**3. Connect Spotify.** You need Premium, because Spotify asks for it to create an app:

- On https://developer.spotify.com/dashboard, press **Create app** and choose **Web API**.
- Under **Redirect URIs** add exactly `http://127.0.0.1:8765/callback`.
- Copy the app's **Client ID** into music-sync's **Settings**, save, and sign in.

**4. Choose where songs come from**, also under **Settings**: a Soulseek account (any new
username and password creates one), YouTube, or both.

Now press **Check Spotify**, untick what you don't want, and press **Download**. Your music
is in the `music` folder next to `compose.yaml`. Come back whenever you like and do the same
again to get what's new.

### Good to know

- **Another music folder:** change `./music` in `compose.yaml`, then run `docker compose up -d`.
- **Stop:** `docker compose down`. Your settings are kept; adding `-v` deletes them, but never your music.
- **Update:** `docker compose pull`, then `docker compose up -d`.
- **"Can't write to /music":** set `PUID` and `PGID` in `compose.yaml` to the numbers `id` shows.
- **On a home server:** open the page through `ssh -L 8765:127.0.0.1:8765 your-server`. It has
  no password, so don't open the port to your network.

### Without Docker

You need Python 3.11+, and for YouTube also `ffmpeg` and Deno or Node.js 22+.

```bash
git clone https://github.com/xlucasdemelo/music-sync
cd music-sync
python3 -m venv .venv && .venv/bin/pip install .
.venv/bin/music-sync web
```

The steps are the same, and you also choose your music folder under **Settings**. It can also be done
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

YouTube changes often. If it stops working, update music-sync (without Docker:
`.venv/bin/pip install -U 'yt-dlp[default]'`).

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
To try your own Docker image: `docker build -t ghcr.io/xlucasdemelo/music-sync .`, then `docker compose up -d`.

## Licence

GPL-3.0-or-later, see [LICENSE](LICENSE).
