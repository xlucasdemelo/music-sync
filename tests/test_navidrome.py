import sqlite3

import pytest
import requests
from conftest import T, snap
from mutagen.id3 import APIC, ID3, TIT2

from music_sync import navidrome as nav
from music_sync.db import Database
from music_sync.library import Library, LibraryUnavailable
from music_sync.models import Collection


def put(root, rel, art=False):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    tags = ID3()
    tags.add(TIT2(encoding=3, text="old"))
    if art:
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=b"x"))
    tags.save(str(p))


@pytest.fixture
def lib(tmp_path, db):
    (tmp_path / "lib").mkdir()
    library = Library(tmp_path / "lib", db)
    library.set_up()
    return library


def quiet(message):
    pass


# ---- completing saved albums --------------------------------------------------

def test_complete_albums_copies_stray_once_and_keeps_original(db, lib):
    db.apply_snapshot(snap(songs=[T("a", album="Al"), T("m", album="Al")], **{"album:x": ["a", "m"]}))
    put(lib.root, "Artist/Other/a.mp3")
    before = (lib.root / "Artist/Other/a.mp3").read_bytes()
    db.add_file("a", "Artist/Other/a.mp3", {})
    assert nav.complete_albums(db, lib, quiet) == 1
    rel = "Artist/Al/Artist - Song a.mp3"
    assert db.path_of("a") == rel and str(ID3(lib.root / rel)["TALB"]) == "Al"
    assert (lib.root / "Artist/Other/a.mp3").read_bytes() == before
    assert nav.complete_albums(db, lib, quiet) == 0


def test_complete_albums_leaves_the_other_song_on_the_shared_file(db, lib):
    songs = [T("a", isrc="X", album="Single"), T("b", isrc="X", album="Al")]
    db.apply_snapshot(snap(songs=songs, liked=["a"], **{"album:x": ["b"]}))
    put(lib.root, "Artist/Single/s.mp3")
    db.add_file("a", "Artist/Single/s.mp3", {})
    assert nav.complete_albums(db, lib, quiet) == 1
    assert db.path_of("a") == "Artist/Single/s.mp3" and db.path_of("b").startswith("Artist/Al/")


def test_complete_albums_needs_the_drive(db, lib):
    (lib.root / ".music-sync").unlink()
    with pytest.raises(LibraryUnavailable):
        nav.complete_albums(db, lib, quiet)


# ---- covers -------------------------------------------------------------------

def test_covers_only_where_art_is_missing(db, lib):
    songs = [T(u, album=u.upper(), cover=f"url-{u}") for u in "abcz"]
    db.apply_snapshot(snap(songs=songs, liked=list("abcz")))
    put(lib.root, "Artist/A/a.mp3")
    put(lib.root, "Artist/B/b.mp3", art=True)
    put(lib.root, "Artist/C/c.mp3")
    (lib.root / "Artist/C/cover.png").write_bytes(b"mine")
    put(lib.root, "Artist/Elsewhere/z.mp3")  # z's own album is Z: its cover would be wrong here
    for u, folder in (("a", "A"), ("b", "B"), ("c", "C"), ("z", "Elsewhere")):
        db.add_file(u, f"Artist/{folder}/{u}.mp3", {})
    assert nav.save_covers(db, lib, lambda url: url.encode(), quiet) == (1, 0)
    assert (lib.root / "Artist/A/cover.jpg").read_bytes() == b"url-a"
    assert sorted(p.parent.name for p in lib.root.rglob("cover.*")) == ["A", "C"]


def test_failed_cover_leaves_nothing_behind(db, lib):
    db.apply_snapshot(snap(songs=[T("a", album="A", cover="u")], liked=["a"]))
    put(lib.root, "Artist/A/a.mp3")
    db.add_file("a", "Artist/A/a.mp3", {})

    def offline(url):
        raise requests.ConnectionError("offline")
    assert nav.save_covers(db, lib, offline, quiet) == (0, 1)
    assert [p.name for p in (lib.root / "Artist/A").iterdir()] == ["a.mp3"]


# ---- favourites ---------------------------------------------------------------

class FakeNavidrome:
    def __init__(self, songs=(), artists=(), starred=()):
        self.songs, self.artists, self.starred = list(songs), list(artists), set(starred)
        self.calls = []

    def scan(self, report):
        self.calls.append("scan")

    def all(self, kind):
        return {"song": self.songs, "artist": self.artists}[kind]

    def starred_ids(self):
        return set(self.starred)

    def star(self, kind, item_id):
        self.calls.append((kind, item_id))
        self.starred.add(item_id)


def spotify_like(db):
    s = snap(liked=["b", "a", "gone"], **{"album:x": ["a"], "album:y": ["gone"]})  # Spotify lists newest first
    s.followed = ["SHINOVA", "Nobody"]
    db.apply_snapshot(s)
    db.add_file("a", "a.mp3", {})
    db.add_file("b", "b.mp3", {})
    return FakeNavidrome(songs=[{"id": "1", "path": "a.mp3", "albumId": "al"}, {"id": "2", "path": "b.mp3", "albumId": "al2"}],
                         artists=[{"id": "s", "name": "Shinova"}])


def test_favourites_oldest_first(db):
    nd = spotify_like(db)
    assert nav.add_favourites(db, nd, quiet) == 4
    assert nd.calls == [("song", "1"), ("song", "2"), ("album", "al"), ("artist", "s")]


def test_removed_favourite_stays_removed_unless_asked(db):
    nd = spotify_like(db)
    nav.add_favourites(db, nd, quiet)
    nd.starred.discard("1")
    assert nav.add_favourites(db, nd, quiet) == 0
    assert nav.add_favourites(db, nd, quiet, again=True) == 1 and "1" in nd.starred


def test_update_does_everything_in_order(db, lib, monkeypatch):
    nd = spotify_like(db)
    db.set_setting("navidrome_url", "http://nd")
    db.set_setting("navidrome_username", "u")
    db.set_setting("navidrome_password", "p")
    monkeypatch.setattr(nav, "Navidrome", lambda *a: nd)
    monkeypatch.setattr(nav, "complete_albums", lambda *a: pytest.fail("this is off by default"))
    assert "4 favourites" in nav.update(db, lib, quiet)
    assert nd.calls[0] == "scan"


def test_update_without_settings(db, lib):
    with pytest.raises(nav.NavidromeError, match="Settings"):
        nav.update(db, lib, quiet)


# ---- the connection -----------------------------------------------------------

class Answer:
    def __init__(self, status=200, body=None):
        self.status_code, self.body = status, body or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.body


@pytest.mark.parametrize("answer, text", [
    (Answer(401), "username or password"), (requests.ConnectionError("refused hunter2"), "reach Navidrome"),
    (Answer(200, {"nothing": 1}), "Navidrome")])
def test_connection_problems_are_clear(monkeypatch, answer, text):
    def post(self, *a, **k):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(requests.Session, "post", post)
    with pytest.raises(nav.NavidromeError, match=text) as e:
        nav.Navidrome("http://localhost:4533/", "u", "hunter2")
    assert "hunter2" not in str(e.value)


# ---- older databases ----------------------------------------------------------

def test_database_from_before_covers_is_upgraded(tmp_path):
    p = tmp_path / "x.db"
    db = Database(p)
    db.apply_snapshot(snap(liked=["a"]))
    db.con.close()
    old = sqlite3.connect(p)
    old.executescript("ALTER TABLE songs DROP COLUMN cover; ALTER TABLE files DROP COLUMN has_art; PRAGMA user_version = 1;")
    old.close()
    db = Database(p)
    assert [t.uri for t, _ in db.collection_songs("liked")] == ["a"]
    assert db.get_setting("full_check") == "1"  # the next check reads everything once, for the covers


def test_unchanged_song_keeps_its_cover(db):
    db.apply_snapshot(snap(songs=[T("a", cover="c")], liked=["a"]))
    db.apply_snapshot(snap(liked=["a"]))
    assert db.collection_songs("liked")[0][0].cover == "c"
