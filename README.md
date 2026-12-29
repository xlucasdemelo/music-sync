# music-sync

Keeps a local MP3 library in step with your Spotify library. It reads your liked
songs, playlists and saved albums, shows what's new, and downloads what you don't
have yet. Soulseek is the first downloader; others can be added.

```bash
music-sync web    # opens http://127.0.0.1:8765
```

Only download music you have the right to. What's legal depends on the song's
licence and your country.

## Setup

You need Python 3.11+, a Spotify Premium account and a Soulseek account (a new
username and password creates one at the first login).

1. On https://developer.spotify.com/dashboard create an app with **Web API**. Under
   **Redirect URIs** add exactly `http://127.0.0.1:8765/callback`. Copy the Client ID.
2. Install and set up:

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/music-sync setup --library ~/Music/library --client-id YOUR_ID --soulseek-user YOUR_NAME
.venv/bin/music-sync login
```

## Use

`music-sync web` does everything from the browser, including the setup above. Only this
computer can open it. The same things work from the terminal:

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

## Navidrome

Optional. Under Settings in the web page, enter Navidrome's address and login. After each
download (or with `music-sync navidrome`), liked songs, saved albums and followed artists
become favourites and missing covers are added. It never removes anything. This replaces
soulseek-dl's `spotify_view.py`.

## Coming from soulseek-dl

Run `setup` with your existing folder, then `music-sync import`, then `check`.
Nothing is downloaded again. After switching, don't run the old `library_sync.py`
on the same folder: it won't know about new songs, and both use `.incoming/`.

## Development

`.venv/bin/pip install -e '.[dev]'`, then `.venv/bin/pytest`. To add a downloader,
follow `music_sync/downloaders/base.py` and list it in `music_sync/downloaders/__init__.py`.
