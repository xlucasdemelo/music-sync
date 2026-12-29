"""Spotify: login, rate limits, and reading what's in your library right now."""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

import requests
import spotipy
from spotipy.cache_handler import CacheFileHandler
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOauthError, SpotifyPKCE

from music_sync.db import CheckResult, Database
from music_sync.models import Collection, Snapshot, Track, track_from_api

log = logging.getLogger(__name__)

REDIRECT_URI = "http://127.0.0.1:8765/callback"
SCOPES = " ".join([
    "user-read-private", "playlist-read-private", "playlist-read-collaborative", "user-library-read",
    # not used yet; asked for now so later features don't need a new login
    "user-follow-read", "user-top-read", "user-read-recently-played",
])
MAX_429_RETRIES = 3
MAX_RETRY_AFTER_S = 120  # don't sit waiting longer than this for one request
LOOKUP_CHUNK = 50


class SpotifyError(Exception):
    """Something went wrong with Spotify. The message is meant for the user."""


# --------------------------------------------------------------------------- #
# Login and rate limits
# --------------------------------------------------------------------------- #

class PoliteSpotify(spotipy.Spotify):
    """Handles "too many requests" the way Spotify asks: wait as long as told, a
    few times at most, and stop at once when the quota is used up."""

    def _get(self, url, args=None, payload=None, **kwargs):
        for attempt in range(MAX_429_RETRIES + 1):
            try:
                return super()._get(url, args=args, payload=payload, **kwargs)
            except SpotifyException as e:
                if e.http_status != 429:
                    raise
                if (e.reason or "").upper() == "QUOTA_EXCEEDED":
                    raise SpotifyError("Your Spotify app's request quota is used up. Try again later.") from e
                try:
                    wait = int((e.headers or {}).get("Retry-After", 5))
                except (TypeError, ValueError):
                    wait = 5
                if attempt == MAX_429_RETRIES or wait > MAX_RETRY_AFTER_S:
                    raise
                log.info("Spotify asked us to slow down; waiting %s s", wait)
                time.sleep(wait)


def explain_error(e: SpotifyException) -> str:
    status = e.http_status
    if status == 401:
        return "The Spotify login expired or was revoked. Run `music-sync login` again."
    if status == 403:
        return ("Spotify refused access. Likely causes: the account that owns the Spotify app doesn't have "
                "Premium; your account isn't on the app's User Management list; or a permission is missing "
                "(run `music-sync login` again).")
    if status == 404:
        return "Spotify says this doesn't exist (playlists made by Spotify itself can't be read)."
    if status == 429:
        return "Spotify is limiting requests. Try again later."
    if status and status >= 500:
        return f"Spotify had a server problem ({status}). Try again later."
    return f"Spotify error {status}: {e.msg}"


class PrivateTokenFile(CacheFileHandler):
    """The saved login, readable only by the user."""

    def save_token_to_cache(self, token_info):
        fd = os.open(self.cache_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.chmod(self.cache_path, 0o600)
            json.dump(token_info, f)


def make_client(client_id: str, token_path: Path) -> PoliteSpotify:
    return PoliteSpotify(
        auth_manager=SpotifyPKCE(client_id=client_id, redirect_uri=REDIRECT_URI, scope=SCOPES,
                                 cache_handler=PrivateTokenFile(cache_path=str(token_path)), open_browser=True),
        requests_timeout=30, retries=3, status_retries=3, backoff_factor=0.5,
        status_forcelist=(500, 502, 503, 504))  # 429 is handled by PoliteSpotify


# --------------------------------------------------------------------------- #
# Checking for changes
# --------------------------------------------------------------------------- #

def _pages(sp, page: dict | None) -> list[dict]:
    items: list[dict] = []
    while page:
        items.extend(i for i in page.get("items") or [] if i)
        page = sp.next(page) if page.get("next") else None
    return items


def _image(obj: dict) -> str | None:
    """The smallest cover that still looks sharp in a list."""
    images = [i for i in obj.get("images") or [] if i and i.get("url")]
    big_enough = [i for i in images if (i.get("width") or 0) >= 150]
    pick = min(big_enough, key=lambda i: i["width"]) if big_enough else (images[0] if images else None)
    return pick["url"] if pick else None


def _album_tracks(sp, album: dict) -> list[Track]:
    """Every track of a saved album. The album's own track list has no ISRCs, so look those up."""
    info = {k: v for k, v in album.items() if k != "tracks"}
    simple = [t for t in _pages(sp, album.get("tracks")) if t.get("id")]
    full: dict[str, dict] = {}
    for i in range(0, len(simple), LOOKUP_CHUNK):
        found = sp.tracks([t["id"] for t in simple[i:i + LOOKUP_CHUNK]]) or {}
        full.update((t["id"], t) for t in found.get("tracks") or [] if t and t.get("id"))
    tracks = (track_from_api(full.get(t["id"], t), album=info) for t in simple)
    return [t for t in tracks if t]


def fetch_snapshot(sp, known_playlists: dict[str, str], known_albums: set[str],
                   report: Callable[[str], None]) -> Snapshot:
    """Read liked songs, playlists and saved albums. Playlists whose version is in
    `known_playlists`, and albums in `known_albums`, aren't read again."""
    snap = Snapshot(profile_id=sp.current_user()["id"], collections=[], songs={})

    def keep(tracks) -> tuple[str, ...]:
        found = [t for t in tracks if t]
        for t in found:
            snap.songs.setdefault(t.uri, t)
        return tuple(t.uri for t in found)

    report("Reading liked songs")
    liked = _pages(sp, sp.current_user_saved_tracks(limit=50))
    snap.collections.append(Collection("liked", "liked", "Liked Songs", True, None,
                                       keep(track_from_api(i.get("track")) for i in liked)))

    playlists = _pages(sp, sp.current_user_playlists(limit=50))
    is_mine = lambda p: (p.get("owner") or {}).get("id") == snap.profile_id
    playlists.sort(key=lambda p: not is_mine(p))  # own ones first; otherwise Spotify's order
    for p in playlists:
        cid, name, version = f"playlist:{p['id']}", p.get("name") or "Untitled", p.get("snapshot_id")
        if version and known_playlists.get(cid) == version:
            uris = None
        else:
            report(f"Reading playlist {name}")
            try:
                items = _pages(sp, sp.playlist_items(p["id"], limit=100, additional_types=("track", "episode")))
                uris = keep(track_from_api(i.get("item") or i.get("track")) for i in items)
            except SpotifyException as e:
                if e.http_status not in (403, 404):
                    raise
                snap.warnings.append(f"Couldn't read the playlist “{name}”; its songs were left as they were.")
                uris, version = None, known_playlists.get(cid)  # the old version: tried again next time
        snap.collections.append(Collection(cid, "playlist", name, is_mine(p), version, uris, _image(p)))

    report("Reading saved albums")
    for entry in _pages(sp, sp.current_user_saved_albums(limit=50)):
        album = entry.get("album") or {}
        if not album.get("id"):
            continue
        cid, name = f"album:{album['id']}", album.get("name") or "Unknown Album"
        if cid in known_albums:
            uris = None
        else:
            report(f"Reading album {name}")
            uris = keep(_album_tracks(sp, album))
        snap.collections.append(Collection(cid, "album", name, True, None, uris, _image(album)))

    report("Reading followed artists")
    try:
        page, names = sp.current_user_followed_artists(limit=50)["artists"], []
        while page:
            names += [a["name"] for a in page.get("items") or [] if a and a.get("name")]
            page = sp.next(page)["artists"] if page.get("next") else None
        snap.followed = names
    except SpotifyException as e:
        if e.http_status not in (403, 404):
            raise
        log.info("Followed artists can't be read (%s)", e.http_status)
    return snap


def check(sp, db: Database, report: Callable[[str], None]) -> CheckResult:
    """Bring the database up to date with Spotify. Saves everything or nothing."""
    try:
        everything = db.get_setting("full_check") == "1"
        snap = fetch_snapshot(sp, {} if everything else db.snapshot_ids(),
                              set() if everything else db.album_ids(), report)
    except SpotifyException as e:
        raise SpotifyError(explain_error(e)) from e
    except SpotifyOauthError as e:
        raise SpotifyError("The Spotify login didn't work. Run `music-sync login` again.") from e
    except requests.RequestException as e:
        raise SpotifyError("Couldn't reach Spotify. Check your internet connection.") from e
    result = db.apply_snapshot(snap)
    db.link_known_recordings()  # new entries for recordings you already have need no download
    return result
