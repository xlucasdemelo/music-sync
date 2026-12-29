"""Make Navidrome look like your Spotify library: covers, favourites and, if wanted,
whole saved albums. Only ever adds; never deletes or removes a favourite."""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from mutagen import MutagenError
from mutagen.id3 import ID3

from music_sync.db import Database
from music_sync.files import safe_name, target_relpath, write_tags
from music_sync.library import Library
from music_sync.models import Track

log = logging.getLogger(__name__)

Say = Callable[[str], None]  # progress messages; may raise to stop the work
STAR_PARAM = {"song": "id", "album": "albumId", "artist": "artistId"}
SCAN_TIMEOUT_S = 1800
PAGE = 1000


class NavidromeError(Exception):
    """Navidrome can't be used. The message is meant for the user."""


class Navidrome:
    def __init__(self, url: str, user: str, password: str):
        self.url, self.http = url.rstrip("/"), requests.Session()
        self.auth = {"u": user, "p": password, "v": "1.16.1", "c": "music-sync", "f": "json"}
        answer = self._request("post", "/auth/login", json={"username": user, "password": password})
        self.token = answer.get("token")
        if not self.token:
            raise NavidromeError(f"{self.url} doesn't look like Navidrome.")

    def _request(self, method: str, path: str, **kwargs):
        # error texts from requests can hold the address and its parameters, so they aren't shown
        try:
            r = getattr(self.http, method)(self.url + path, timeout=60, **kwargs)
            if r.status_code in (401, 403):
                raise NavidromeError("Navidrome says the username or password is wrong.")
            r.raise_for_status()
            return r.json()
        except requests.HTTPError as e:
            raise NavidromeError(f"Navidrome answered with an error on {path}.") from e
        except ValueError as e:  # not JSON
            raise NavidromeError(f"{self.url} doesn't look like Navidrome.") from e
        except requests.RequestException as e:
            raise NavidromeError(f"Couldn't reach Navidrome at {self.url}. Is it running?") from e

    def _call(self, name: str, **params) -> dict:
        body = self._request("post", f"/rest/{name}", data={**self.auth, **params}).get("subsonic-response") or {}
        if body.get("status") != "ok":
            raise NavidromeError(f"Navidrome couldn't do {name}: {(body.get('error') or {}).get('message', 'no reason given')}")
        return body

    def all(self, kind: str) -> list[dict]:
        out: list[dict] = []
        while True:
            page = self._request("get", f"/api/{kind}", headers={"X-ND-Authorization": f"Bearer {self.token}"},
                                 params={"_start": len(out), "_end": len(out) + PAGE, "_sort": "id", "_order": "ASC"})
            out += page
            if len(page) < PAGE:
                return out

    def _wait_for_scan(self, say: Say) -> None:
        deadline = time.monotonic() + SCAN_TIMEOUT_S
        while self._call("getScanStatus")["scanStatus"]["scanning"]:
            if time.monotonic() > deadline:
                raise NavidromeError("Navidrome is still scanning after 30 minutes. Try again later.")
            say("")
            time.sleep(1)

    def scan(self, say: Say) -> None:
        self._wait_for_scan(say)
        self._call("startScan")
        self._wait_for_scan(say)

    def starred_ids(self) -> set[str]:
        found = self._call("getStarred2")["starred2"]
        return {x["id"] for kind in STAR_PARAM for x in found.get(kind, [])}

    def star(self, kind: str, item_id: str) -> None:
        self._call("star", **{STAR_PARAM[kind]: item_id})


# --------------------------------------------------------------------------- #
# The library's side
# --------------------------------------------------------------------------- #

def album_folder(t: Track) -> str:
    return f"{safe_name(t.album_artist)}/{safe_name(t.album)}"


def complete_albums(db: Database, library: Library, say: Say) -> int:
    """Copy songs of saved albums that sit in another album's folder into their own
    album. The original file isn't touched."""
    library.check()
    copied = 0
    for c in db.collections():
        if c.kind != "album":
            continue
        for t, src in db.collection_songs(c.id):
            if not src or str(Path(src).parent) == album_folder(t) or not (library.root / src).is_file():
                continue
            say("")
            library.check()
            rel = target_relpath(t, lambda r: (library.root / r).exists() or db.path_taken(r))
            dest = library.root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".tmp")
            try:
                shutil.copyfile(library.root / src, tmp)
                write_tags(tmp, t)
                os.replace(tmp, dest)
            finally:
                tmp.unlink(missing_ok=True)
            db.move_song(t.uri, rel, {"copied_from": src})
            copied += 1
    return copied


def _has_art(path: Path) -> bool:
    try:
        return bool(ID3(str(path)).getall("APIC"))
    except (MutagenError, OSError):
        return False


def fetch_picture(url: str) -> bytes:
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    if not r.headers.get("content-type", "").startswith("image/"):
        raise ValueError("not a picture")
    return r.content


def save_covers(db: Database, library: Library, fetch: Callable[[str], bytes], say: Say) -> tuple[int, int]:
    """Add cover.jpg to album folders that have no cover file and a song without a
    picture inside. Returns (saved, failed)."""
    folders: dict[str, dict] = {}
    for t, rel, art in db.files_with_songs():
        f = folders.setdefault(str(Path(rel).parent), {"files": {}, "url": None})
        f["files"][rel] = art
        if album_folder(t) == str(Path(rel).parent):  # otherwise it's another album's cover
            f["url"] = f["url"] or t.cover
    library.check()
    folders = {k: f for k, f in folders.items()
               if f["url"] and (library.root / k).is_dir() and not any((library.root / k).glob("cover.*"))}

    unknown = [rel for f in folders.values() for rel, art in f["files"].items() if art is None]
    if len(unknown) > 500:
        say(f"Looking for covers in {len(unknown):,} songs. This takes a while only the first time")
    known: dict[str, bool] = {}
    saved = failed = 0

    def add_cover(item) -> bool:
        folder, f = item
        tmp = library.root / folder / ".cover.tmp"
        try:
            tmp.write_bytes(fetch(f["url"]))
            os.replace(tmp, library.root / folder / "cover.jpg")
            return True
        except Exception as e:
            log.info("No cover for %s: %s", folder, type(e).__name__)
            return False
        finally:
            tmp.unlink(missing_ok=True)

    with ThreadPoolExecutor(4) as pool:
        for i in range(0, len(unknown), 100):  # in parts, so it can be stopped
            say("")
            part = unknown[i:i + 100]
            found = dict(zip(part, pool.map(lambda rel: _has_art(library.root / rel), part)))
            library.check()  # an unplugged drive must not look like songs without a picture
            db.set_has_art(found)
            known.update(found)
        wanted = [(k, f) for k, f in folders.items()
                  if not all(known.get(rel, art) for rel, art in f["files"].items())]
        if wanted:
            say(f"Downloading {len(wanted):,} covers")
        for i in range(0, len(wanted), 40):
            say("")
            results = list(pool.map(add_cover, wanted[i:i + 40]))
            saved += sum(results)
            failed += len(results) - sum(results)
    return saved, failed


def add_favourites(db: Database, nd, say: Say, again: bool = False) -> int:
    """Favourite liked songs, saved albums and followed artists, oldest first. A favourite
    you removed in Navidrome isn't added back, unless `again`."""
    by_path = {s["path"]: s for s in nd.all("song")}
    by_name = {a["name"].casefold(): a["id"] for a in nd.all("artist")}
    songs, albums = [], []
    for c in db.collections():
        found = [by_path[p] for _, p in db.collection_songs(c.id) if p in by_path] if c.kind != "playlist" else []
        if c.kind == "liked":
            songs = [("song", s["id"]) for s in found]
        elif c.kind == "album" and found:
            ids = [s["albumId"] for s in found]
            albums.append(("album", max(ids, key=ids.count)))
    artists = [("artist", by_name[n.casefold()]) for n in db.followed() if n.casefold() in by_name]
    # Spotify lists the newest first; adding the oldest first keeps that order in Navidrome
    wanted = list(dict.fromkeys(songs[::-1] + albums[::-1] + artists))

    before = set() if again else set(json.loads(db.get_setting("navidrome_added") or "[]"))
    starred = nd.starred_ids()
    new = [(kind, i) for kind, i in wanted if i not in starred and i not in before]
    if new:
        say(f"Adding {len(new):,} favourites")
    handled = before | {i for _, i in wanted if i in starred}
    added = 0
    try:
        for kind, item_id in new:
            say("")
            nd.star(kind, item_id)  # one at a time, so the order is kept
            handled.add(item_id)
            added += 1
    finally:
        db.set_setting("navidrome_added", json.dumps(sorted(handled)))
    return added


def connect(db: Database) -> Navidrome:
    url, user, password = (db.get_setting(f"navidrome_{k}") for k in ("url", "username", "password"))
    if not (url and user and password):
        raise NavidromeError("Navidrome isn't set up yet. Fill in its address and login under Settings.")
    return Navidrome(url, user, password)


def update(db: Database, library: Library, say: Say, again: bool = False) -> str:
    """Everything, in order. Returns a summary."""
    nd = connect(db)  # first: a wrong password shouldn't surface after minutes of work
    library.check()
    parts = []
    if db.get_setting("navidrome_complete_albums") == "1":
        say("Completing saved albums")
        if n := complete_albums(db, library, say):
            parts.append(f"{n:,} songs copied into saved albums")
    saved, failed = save_covers(db, library, fetch_picture, say)
    if saved:
        parts.append(f"{saved:,} covers added")
    if failed:
        parts.append(f"{failed:,} covers couldn't be downloaded")
    say("Waiting for Navidrome to scan your music")
    nd.scan(say)
    if n := add_favourites(db, nd, say, again):
        parts.append(f"{n:,} favourites added")
    return f"Navidrome: {', '.join(parts) or 'already up to date'}."
