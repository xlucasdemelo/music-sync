"""Everything the app remembers, in one SQLite file. All queries live here."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from music_sync.models import Snapshot, Track

SCHEMA_VERSION = 2
SCHEMA = """
CREATE TABLE songs (
    uri TEXT PRIMARY KEY, isrc TEXT, title TEXT NOT NULL, artists TEXT NOT NULL, album TEXT NOT NULL,
    album_artist TEXT NOT NULL, track_number INTEGER, disc_number INTEGER, release_date TEXT,
    duration_ms INTEGER, cover TEXT);
CREATE INDEX songs_isrc ON songs(isrc);
CREATE TABLE collections (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, owned INTEGER NOT NULL,
    selected INTEGER NOT NULL DEFAULT 1, snapshot_id TEXT, position INTEGER NOT NULL,
    image TEXT);
CREATE TABLE collection_songs (
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, uri TEXT NOT NULL REFERENCES songs(uri),
    PRIMARY KEY (collection_id, position));
CREATE INDEX collection_songs_uri ON collection_songs(uri);
CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
    has_art INTEGER);
CREATE TABLE song_files (
    uri TEXT PRIMARY KEY REFERENCES songs(uri),
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE);
CREATE INDEX song_files_file ON song_files(file_id);
CREATE TABLE attempts (
    uri TEXT NOT NULL REFERENCES songs(uri), downloader TEXT NOT NULL, status TEXT NOT NULL,
    tries INTEGER NOT NULL, last_try TEXT NOT NULL, PRIMARY KEY (uri, downloader));
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, state TEXT NOT NULL, counts TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL, finished_at TEXT);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
SONG_COLUMNS = ("uri, isrc, title, artists, album, album_artist, track_number, disc_number, "
                "release_date, duration_ms, cover")
UPGRADES = {
    # covers are new, so the next check has to read unchanged playlists and albums too
    1: """ALTER TABLE songs ADD COLUMN cover TEXT; ALTER TABLE files ADD COLUMN has_art INTEGER;
          INSERT OR REPLACE INTO settings VALUES ('full_check', '1');""",
}


@dataclass(frozen=True)
class CheckResult:
    added_songs: int
    removed_songs: int
    new_collections: list[str]
    removed_collections: list[str]
    warnings: list[str]


@dataclass(frozen=True)
class CollectionStatus:
    id: str
    kind: str
    name: str
    selected: bool
    total: int    # different songs
    have: int
    new: int      # no file, and not yet tried by every enabled downloader
    missing: int  # no file, every enabled downloader tried
    image: str | None = None


@dataclass(frozen=True)
class MissingSong:
    track: Track
    attempts: dict[str, str]  # downloader id -> "failed" | "not_found"


class AccountMismatch(Exception):
    """A different Spotify account than the one this library belongs to."""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _track(row: sqlite3.Row) -> Track:
    return Track(uri=row["uri"], isrc=row["isrc"], title=row["title"],
                 artists=tuple(json.loads(row["artists"])), album=row["album"],
                 album_artist=row["album_artist"], track_number=row["track_number"],
                 disc_number=row["disc_number"], release_date=row["release_date"],
                 duration_ms=row["duration_ms"], cover=row["cover"])


def _song_values(t: Track) -> tuple:
    return (t.uri, t.isrc, t.title, json.dumps(t.artists, ensure_ascii=False), t.album, t.album_artist,
            t.track_number, t.disc_number, t.release_date, t.duration_ms, t.cover)


class Database:
    def __init__(self, path: Path):
        # create it private from the start: it holds the Soulseek password
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        os.chmod(path, 0o600)
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode = WAL")
        self.con.execute("PRAGMA foreign_keys = ON")
        version = self.con.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self.con.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
            version = SCHEMA_VERSION
        while version in UPGRADES and version < SCHEMA_VERSION:
            self.con.executescript(f"BEGIN; {UPGRADES[version]} PRAGMA user_version = {version + 1}; COMMIT;")
            version += 1
        if version != SCHEMA_VERSION:
            raise RuntimeError(f"{path} was made by a different version of music-sync")

    # ---- settings --------------------------------------------------------

    def get_setting(self, key: str) -> str | None:
        row = self.con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def _set(self, key: str, value: str) -> None:
        self.con.execute("INSERT INTO settings VALUES (?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    def set_setting(self, key: str, value: str) -> None:
        with self.con:
            self._set(key, value)

    def downloader_ids(self) -> list[str]:
        """The ones to use, in order. Soulseek is left out if another one can do without it."""
        ids = self._switched_on()
        if len(ids) > 1 and not (self.get_setting("soulseek_username") and self.get_setting("soulseek_password")):
            ids = [i for i in ids if i != "soulseek"]
        return ids

    def _switched_on(self) -> list[str]:
        return json.loads(self.get_setting("downloaders") or '["soulseek"]')

    def use_downloader(self, downloader: str, on: bool) -> None:
        """A newly added one comes last: it gets what the others couldn't find."""
        ids = [i for i in self._switched_on() if i != downloader or on]
        self.set_setting("downloaders", json.dumps(ids if downloader in ids or not on else [*ids, downloader]))

    # ---- what's on Spotify -----------------------------------------------

    def _songs_in_collections(self) -> set[str]:
        return {r["uri"] for r in self.con.execute("SELECT DISTINCT uri FROM collection_songs")}

    def apply_snapshot(self, snap: Snapshot) -> CheckResult:
        """Make the stored collections match Spotify. All or nothing. Never touches files."""
        owner = self.get_setting("spotify_profile")
        if owner not in (None, snap.profile_id):
            raise AccountMismatch(f"This library belongs to the Spotify account {owner}, but you're signed in "
                                  f"as {snap.profile_id}. Nothing was changed.")
        with self.con:
            songs_before = self._songs_in_collections()
            old = {r["id"]: r["name"] for r in self.con.execute("SELECT id, name FROM collections")}
            self.con.executemany(
                f"INSERT INTO songs ({SONG_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(uri) DO UPDATE SET isrc=excluded.isrc, title=excluded.title, "
                "artists=excluded.artists, album=excluded.album, album_artist=excluded.album_artist, "
                "track_number=excluded.track_number, disc_number=excluded.disc_number, "
                "release_date=excluded.release_date, duration_ms=excluded.duration_ms, "
                "cover=COALESCE(excluded.cover, cover)",
                [_song_values(t) for t in snap.songs.values()])
            ids = {c.id for c in snap.collections}
            for pos, c in enumerate(snap.collections):
                self.con.execute(
                    "INSERT INTO collections (id, kind, name, owned, snapshot_id, position, image) "
                    "VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, "
                    "name=excluded.name, owned=excluded.owned, snapshot_id=excluded.snapshot_id, "
                    "position=excluded.position, image=excluded.image",
                    (c.id, c.kind, c.name, c.owned, c.snapshot_id, pos, c.image))
                if c.uris is not None:
                    self.con.execute("DELETE FROM collection_songs WHERE collection_id = ?", (c.id,))
                    self.con.executemany("INSERT INTO collection_songs VALUES (?,?,?)",
                                         [(c.id, i, u) for i, u in enumerate(c.uris)])
            gone = [cid for cid in old if cid not in ids]
            self.con.executemany("DELETE FROM collections WHERE id = ?", [(cid,) for cid in gone])
            self._set("spotify_profile", snap.profile_id)
            self._set("last_check", _now())
            self._set("full_check", "0")
            if snap.followed is not None:
                self._set("followed_artists", json.dumps(snap.followed, ensure_ascii=False))
            songs_after = self._songs_in_collections()
        return CheckResult(
            added_songs=len(songs_after - songs_before), removed_songs=len(songs_before - songs_after),
            new_collections=[c.name for c in snap.collections if c.id not in old],
            removed_collections=[old[cid] for cid in gone], warnings=list(snap.warnings))

    def followed(self) -> list[str]:
        return json.loads(self.get_setting("followed_artists") or "[]")

    def snapshot_ids(self) -> dict[str, str]:
        return {r["id"]: r["snapshot_id"] for r in self.con.execute(
            "SELECT id, snapshot_id FROM collections WHERE snapshot_id IS NOT NULL")}

    def album_ids(self) -> set[str]:
        return {r["id"] for r in self.con.execute("SELECT id FROM collections WHERE kind = 'album'")}

    def set_selected(self, collection_id: str, selected: bool) -> None:
        with self.con:
            cur = self.con.execute("UPDATE collections SET selected = ? WHERE id = ?",
                                   (selected, collection_id))
        if cur.rowcount == 0:
            raise KeyError(collection_id)

    def collections(self) -> list[CollectionStatus]:
        """In download order. Counts include unticked collections, to show what ticking them adds."""
        enabled = set(self.downloader_ids())
        tried = self.tried()
        songs: dict[str, dict[str, bool]] = {}
        for r in self.con.execute("SELECT cs.collection_id AS cid, cs.uri, f.file_id FROM collection_songs cs "
                                  "LEFT JOIN song_files f ON f.uri = cs.uri"):
            songs.setdefault(r["cid"], {})[r["uri"]] = r["file_id"] is not None
        out = []
        for c in self.con.execute("SELECT * FROM collections ORDER BY position"):
            mine = songs.get(c["id"], {})
            without = [u for u, has in mine.items() if not has]
            missing = sum(1 for u in without if enabled <= tried.get(u, {}).keys())
            out.append(CollectionStatus(
                id=c["id"], kind=c["kind"], name=c["name"], selected=bool(c["selected"]), total=len(mine),
                have=len(mine) - len(without), new=len(without) - missing, missing=missing,
                image=c["image"]))
        return out

    def collection_songs(self, collection_id: str) -> list[tuple[Track, str | None]]:
        return [(_track(r), r["path"]) for r in self.con.execute(
            "SELECT s.*, f.path FROM collection_songs cs JOIN songs s ON s.uri = cs.uri "
            "LEFT JOIN song_files sf ON sf.uri = s.uri LEFT JOIN files f ON f.id = sf.file_id "
            "WHERE cs.collection_id = ? ORDER BY cs.position", (collection_id,))]

    # ---- what to download ------------------------------------------------

    def tried(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for r in self.con.execute("SELECT uri, downloader, status FROM attempts"):
            out.setdefault(r["uri"], {})[r["downloader"]] = r["status"]
        return out

    def _wanted(self) -> list[Track]:
        """Songs of ticked collections that have no file, each once, in download order."""
        rows = self.con.execute(
            "SELECT s.* FROM collection_songs cs JOIN collections c ON c.id = cs.collection_id "
            "JOIN songs s ON s.uri = cs.uri WHERE c.selected = 1 "
            "AND NOT EXISTS (SELECT 1 FROM song_files f WHERE f.uri = s.uri) "
            "ORDER BY c.position, cs.position")
        return list({r["uri"]: _track(r) for r in rows}.values())

    def needed(self, downloader_ids: Sequence[str], retry: bool = False) -> list[Track]:
        tried = self.tried()
        return [t for t in self._wanted()
                if retry or not set(downloader_ids) <= tried.get(t.uri, {}).keys()]

    def missing(self, downloader_ids: Sequence[str]) -> list[MissingSong]:
        tried = self.tried()
        return [MissingSong(t, tried.get(t.uri, {})) for t in self._wanted()
                if set(downloader_ids) <= tried.get(t.uri, {}).keys()]

    def attempted_by(self, downloader: str) -> set[str]:
        return {r["uri"] for r in self.con.execute(
            "SELECT uri FROM attempts WHERE downloader = ?", (downloader,))}

    def sources(self) -> dict[str, list[dict]]:
        """Why each song is wanted: the ticked liked songs, playlists and albums it's in."""
        out: dict[str, list[dict]] = {}
        for r in self.con.execute(
                "SELECT DISTINCT cs.uri, c.name, c.kind, c.owned, c.position FROM collection_songs cs "
                "JOIN collections c ON c.id = cs.collection_id WHERE c.selected = 1 ORDER BY c.position"):
            out.setdefault(r["uri"], []).append({"name": r["name"], "kind": r["kind"], "owned": bool(r["owned"])})
        return out

    # ---- files -----------------------------------------------------------

    def path_of(self, uri: str) -> str | None:
        row = self.con.execute("SELECT f.path FROM song_files sf JOIN files f ON f.id = sf.file_id "
                               "WHERE sf.uri = ?", (uri,)).fetchone()
        return row["path"] if row else None

    def path_taken(self, rel: str) -> bool:
        return self.con.execute("SELECT 1 FROM files WHERE path = ?", (rel,)).fetchone() is not None

    def all_paths(self) -> list[str]:
        return [r["path"] for r in self.con.execute("SELECT path FROM files ORDER BY path")]

    def _link(self) -> int:
        """Give every song without a file the file of another song with the same ISRC."""
        cur = self.con.execute(
            "INSERT INTO song_files (uri, file_id) "
            "SELECT s.uri, MIN(sf.file_id) FROM songs s "
            "JOIN songs o ON o.isrc = s.isrc AND o.uri <> s.uri JOIN song_files sf ON sf.uri = o.uri "
            "WHERE s.isrc IS NOT NULL AND s.isrc <> '' "
            "AND NOT EXISTS (SELECT 1 FROM song_files x WHERE x.uri = s.uri) GROUP BY s.uri")
        self.con.execute("DELETE FROM attempts WHERE uri IN (SELECT uri FROM song_files)")
        return cur.rowcount

    def add_file(self, uri: str, rel: str, source: dict) -> int:
        """Record a new file for a song and for other songs that are the same recording."""
        with self.con:
            file_id = self.con.execute("INSERT INTO files (path, source) VALUES (?, ?)",
                                       (rel, json.dumps(source, ensure_ascii=False))).lastrowid
            self.con.execute("INSERT INTO song_files VALUES (?, ?)", (uri, file_id))
            return 1 + self._link()

    def move_song(self, uri: str, rel: str, source: dict) -> None:
        """Point one song at a new file of its own. The old file stays known."""
        with self.con:
            file_id = self.con.execute("INSERT INTO files (path, source) VALUES (?, ?)",
                                       (rel, json.dumps(source, ensure_ascii=False))).lastrowid
            self.con.execute("UPDATE song_files SET file_id = ? WHERE uri = ?", (file_id, uri))

    def files_with_songs(self) -> list[tuple[Track, str, bool | None]]:
        """(song, path, whether the file has a picture inside; None = not looked yet)"""
        return [(_track(r), r["path"], None if r["has_art"] is None else bool(r["has_art"]))
                for r in self.con.execute("SELECT s.*, f.path, f.has_art FROM song_files sf "
                                          "JOIN songs s ON s.uri = sf.uri JOIN files f ON f.id = sf.file_id ORDER BY f.id")]

    def set_has_art(self, found: dict[str, bool]) -> None:
        with self.con:
            self.con.executemany("UPDATE files SET has_art = ? WHERE path = ?", [(a, p) for p, a in found.items()])

    def link_known_recordings(self) -> int:
        with self.con:
            return self._link()

    def forget_file(self, rel: str) -> int:
        with self.con:
            n = self.con.execute("SELECT COUNT(*) FROM song_files sf JOIN files f ON f.id = sf.file_id "
                                 "WHERE f.path = ?", (rel,)).fetchone()[0]
            self.con.execute("DELETE FROM files WHERE path = ?", (rel,))
        return n

    def record_attempt(self, uri: str, downloader: str, status: str) -> None:
        with self.con:
            self.con.execute(
                "INSERT INTO attempts VALUES (?, ?, ?, 1, ?) ON CONFLICT(uri, downloader) DO UPDATE SET "
                "status = excluded.status, tries = tries + 1, last_try = excluded.last_try",
                (uri, downloader, status, _now()))

    def import_entries(self, entries: dict[str, dict]) -> None:
        """Entries of an old .library.json. Whatever the database already knows wins."""
        with self.con:
            for uri, e in entries.items():
                artist = e.get("artist") or ""
                self.con.execute(
                    f"INSERT OR IGNORE INTO songs ({SONG_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    _song_values(Track(uri, e.get("isrc"), e.get("title") or "Unknown", (artist,),
                                       e.get("album") or "Unknown Album", artist, None, None, None, None)))
                if self.path_of(uri):
                    continue
                if e.get("status") == "done":
                    self.con.execute("INSERT OR IGNORE INTO files (path, source) VALUES (?, ?)",
                                     (e["path"], json.dumps(e.get("source") or {}, ensure_ascii=False)))
                    self.con.execute("INSERT INTO song_files SELECT ?, id FROM files WHERE path = ?",
                                     (uri, e["path"]))
                    self.con.execute("DELETE FROM attempts WHERE uri = ?", (uri,))
                elif e.get("status") in ("failed", "not_found"):
                    self.con.execute("INSERT OR IGNORE INTO attempts VALUES (?, 'soulseek', ?, ?, ?)",
                                     (uri, e["status"], e.get("attempts") or 1, e.get("last_try") or _now()))

    def coverage(self) -> tuple[int, int]:
        """(songs you have, songs in all) of everything in your Spotify library."""
        return tuple(self.con.execute(
            "SELECT COUNT(sf.uri), COUNT(*) FROM (SELECT DISTINCT uri FROM collection_songs) s "
            "LEFT JOIN song_files sf ON sf.uri = s.uri").fetchone())

    def not_on_spotify(self) -> list[tuple[Track, str]]:
        """Songs with a file that are in no liked songs, playlist or album any more. A file
        shared with a song that still is on Spotify doesn't count."""
        if self.get_setting("last_check") is None:
            return []  # nothing to compare with yet
        return [(_track(r), r["path"]) for r in self.con.execute(
            "SELECT s.*, f.path FROM song_files sf JOIN songs s ON s.uri = sf.uri JOIN files f ON f.id = sf.file_id "
            "WHERE NOT EXISTS (SELECT 1 FROM song_files o JOIN collection_songs cs ON cs.uri = o.uri "
            "WHERE o.file_id = sf.file_id) GROUP BY f.id ORDER BY s.album_artist, s.album, s.track_number")]

    # ---- jobs and totals -------------------------------------------------

    def start_job(self) -> int:
        with self.con:
            return self.con.execute("INSERT INTO jobs (state, started_at) VALUES ('running', ?)",
                                    (_now(),)).lastrowid

    def finish_job(self, job_id: int, state: str, counts: dict[str, int]) -> None:
        with self.con:
            self.con.execute("UPDATE jobs SET state = ?, counts = ?, finished_at = ? WHERE id = ?",
                             (state, json.dumps(counts), _now(), job_id))

    def counts(self) -> dict[str, int]:
        one = lambda sql: self.con.execute(sql).fetchone()[0]
        latest: dict[str, str] = {}
        for r in self.con.execute("SELECT uri, status FROM attempts WHERE uri NOT IN "
                                  "(SELECT uri FROM song_files) ORDER BY last_try"):
            latest[r["uri"]] = r["status"]
        status = list(latest.values())
        return {"songs": one("SELECT COUNT(*) FROM songs"), "with_file": one("SELECT COUNT(*) FROM song_files"),
                "files": one("SELECT COUNT(*) FROM files"), "failed": status.count("failed"),
                "not_found": status.count("not_found")}
