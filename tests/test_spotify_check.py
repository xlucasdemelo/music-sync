import pytest
from conftest import playlist_item, snap, sp_track, uris
from spotipy.exceptions import SpotifyException

from music_sync.db import AccountMismatch
from music_sync.spotify import SpotifyError, check


class FakeSpotify:
    """Serves the parts of the Spotify API the check uses, in pages, and notes each request."""

    def __init__(self, me="me", liked=(), playlists=(), albums=()):
        self.me, self.liked = me, list(liked)
        self.playlists = list(playlists)  # (id, name, owner, snapshot, [tracks]); an int as tracks = that error
        self.albums = list(albums)        # (id, name, [tracks])
        self.requests: list[str] = []
        self.pages: dict[str, list] = {}

    def _paged(self, key, items, size):
        self.pages[key] = items
        return self._page(key, 0, size)

    def _page(self, key, start, size):
        items = self.pages[key]
        more = start + size < len(items)
        return {"items": items[start:start + size], "total": len(items),
                "next": (key, start + size, size) if more else None}

    def next(self, page):
        if page["next"] == "artists":
            return self.rest
        self.requests.append("next")
        return self._page(*page["next"]) if page["next"] else None

    def current_user(self):
        return {"id": self.me}

    def current_user_saved_tracks(self, limit):
        self.requests.append("liked")
        return self._paged("liked", [{"track": t} for t in self.liked], limit)

    def current_user_playlists(self, limit):
        return self._paged("playlists", [None] + [
            {"id": i, "name": n, "owner": {"id": o}, "snapshot_id": s} for i, n, o, s, _ in self.playlists], limit)

    def playlist_items(self, pid, limit, additional_types):
        self.requests.append(f"items {pid}")
        tracks = next(t for i, _, _, _, t in self.playlists if i == pid)
        if isinstance(tracks, int):
            raise SpotifyException(tracks, -1, "nope")
        return self._paged(pid, [playlist_item(t) for t in tracks], limit)

    def current_user_saved_albums(self, limit):
        out = []
        for i, name, tracks in self.albums:
            simple = [{k: v for k, v in t.items() if k not in ("album", "external_ids")} for t in tracks]
            out.append({"album": {"id": i, "name": name, "release_date": "1999", "artists": [{"name": "AA"}],
                                  "tracks": self._paged(f"album {i}", simple, 50)}})
        return self._paged("albums", out, limit)

    followed = ()

    def current_user_followed_artists(self, limit):
        if isinstance(self.followed, int):
            raise SpotifyException(self.followed, -1, "nope")
        names = [{"name": n} for n in self.followed]
        self.rest = {"artists": {"items": names[1:], "next": None}}
        return {"artists": {"items": names[:1], "next": "artists" if names[1:] else None}}

    def tracks(self, ids):
        self.requests.append(f"lookup {len(ids)}")
        every = {t["id"]: t for _, _, ts in self.albums for t in ts}
        return {"tracks": [every[i] for i in ids]}


def S(*ids, **kw):
    return [sp_track(i, **kw) for i in ids]


def run(sp, db):
    return check(sp, db, lambda message: None)


def stored(db, cid):
    return [t.uri.removeprefix("spotify:track:") for t, _ in db.collection_songs(cid)]


def test_first_check_stores_everything_in_order(db):
    sp = FakeSpotify(liked=S("a"), playlists=[("f", "Followed", "other", "s", S("c")),
                                              ("o", "Mine", "me", "s", S("b", "a"))],
                     albums=[("x", "Alb", S("d"))])
    result = run(sp, db)
    assert [c.id for c in db.collections()] == ["liked", "playlist:o", "playlist:f", "album:x"]
    assert uris(db.needed(["soulseek"])) == [f"spotify:track:{i}" for i in "abcd"]
    assert result.added_songs == 4 and result.warnings == []


def test_long_liked_songs_are_read_to_the_end(db):
    run(FakeSpotify(liked=S(*[f"n{i}" for i in range(120)])), db)
    assert len(stored(db, "liked")) == 120


def test_unchanged_playlist_items_are_not_requested(db):
    sp = FakeSpotify(playlists=[("p", "P", "me", "v1", S("a"))])
    run(sp, db)
    sp.requests.clear()
    run(sp, db)
    assert "items p" not in sp.requests and stored(db, "playlist:p") == ["a"]


def test_changed_playlist_is_refetched_and_songs_replaced(db):
    run(FakeSpotify(playlists=[("p", "P", "me", "v1", S("a", "b"))]), db)
    result = run(FakeSpotify(playlists=[("p", "P", "me", "v2", S("b", "c"))]), db)
    assert stored(db, "playlist:p") == ["b", "c"]
    assert (result.added_songs, result.removed_songs) == (1, 1)


def test_unreadable_playlist_keeps_songs_and_warns(db):
    run(FakeSpotify(playlists=[("p", "Mix", "me", "v1", S("a"))]), db)
    broken = FakeSpotify(playlists=[("p", "Mix", "me", "v2", 404)])
    result = run(broken, db)
    assert stored(db, "playlist:p") == ["a"]
    assert len(result.warnings) == 1 and "Mix" in result.warnings[0]
    run(FakeSpotify(playlists=[("p", "Mix", "me", "v2", S("z"))]), db)  # tried again
    assert stored(db, "playlist:p") == ["z"]


def test_unreadable_new_playlist_is_listed_empty_and_tried_again(db):
    run(FakeSpotify(playlists=[("p", "Mix", "x", "v1", 403)]), db)
    assert stored(db, "playlist:p") == []
    run(FakeSpotify(playlists=[("p", "Mix", "x", "v1", S("a"))]), db)
    assert stored(db, "playlist:p") == ["a"]


def test_server_error_halfway_changes_nothing(db):
    run(FakeSpotify(liked=S("a"), playlists=[("p", "P", "me", "v1", S("b"))]), db)
    before = [tuple(r) for r in db.con.execute("SELECT * FROM collection_songs")]
    with pytest.raises(SpotifyError):
        run(FakeSpotify(liked=S("z"), playlists=[("p", "P", "me", "v2", S("y")), ("q", "Q", "me", "v", 500)]), db)
    assert [tuple(r) for r in db.con.execute("SELECT * FROM collection_songs")] == before


def test_lost_network_is_a_clear_error(db):
    import requests
    sp = FakeSpotify()

    def boom():
        raise requests.ConnectionError("dns")
    sp.current_user = boom
    with pytest.raises(SpotifyError, match="reach Spotify"):
        run(sp, db)


def test_new_album_over_50_tracks_gets_every_track_with_isrc(db):
    tracks = [sp_track(f"t{i}", isrc=f"I{i}", album="Other name") for i in range(60)]
    sp = FakeSpotify(albums=[("x", "Alb", tracks)])
    run(sp, db)
    songs = [t for t, _ in db.collection_songs("album:x")]
    assert [t.isrc for t in songs] == [f"I{i}" for i in range(60)]
    assert {(t.album, t.album_artist) for t in songs} == {("Alb", "AA")}  # the saved album decides
    assert [r for r in sp.requests if r.startswith("lookup")] == ["lookup 50", "lookup 10"]


def test_known_album_is_not_requested_again(db):
    sp = FakeSpotify(albums=[("x", "Alb", S("a", isrc="I"))])
    run(sp, db)
    sp.requests.clear()
    run(sp, db)
    assert sp.requests == ["liked"] and stored(db, "album:x") == ["a"]


def test_unliked_song_leaves_liked_but_keeps_its_file(db):
    run(FakeSpotify(liked=S("a", "b")), db)
    db.add_file("spotify:track:a", "a.mp3", {})
    run(FakeSpotify(liked=S("b")), db)
    assert stored(db, "liked") == ["b"] and db.path_of("spotify:track:a") == "a.mp3"


def test_other_spotify_account_is_refused(db):
    run(FakeSpotify(liked=S("a")), db)
    with pytest.raises(AccountMismatch):
        run(FakeSpotify(me="someone else", liked=S("b")), db)
    assert stored(db, "liked") == ["a"]


def test_apply_snapshot_refuses_another_account(db):
    db.apply_snapshot(snap(liked=["a"]))
    with pytest.raises(AccountMismatch):
        db.apply_snapshot(snap(profile="other", liked=[]))
    assert [t.uri for t, _ in db.collection_songs("liked")] == ["a"]


def test_cover_pictures_are_stored(db):
    from music_sync.spotify import _image
    pics = [{"url": "big", "width": 640}, {"url": "mid", "width": 300}, {"url": "tiny", "width": 64}]
    assert _image({"images": pics}) == "mid"
    assert _image({"images": [{"url": "x", "width": None}]}) == "x"
    assert _image({"images": None}) is None


def test_followed_artists_are_stored_and_kept_if_unreadable(db):
    sp = FakeSpotify()
    sp.followed = ["A", "B"]
    run(sp, db)
    assert db.followed() == ["A", "B"]
    sp.followed = 403
    run(sp, db)
    assert db.followed() == ["A", "B"]


def test_full_check_reads_unchanged_playlists_and_albums_once(db):
    song_with_cover = sp_track("a")
    sp = FakeSpotify(playlists=[("p", "P", "me", "v1", [song_with_cover])], albums=[("x", "Alb", S("b"))])
    run(sp, db)
    song_with_cover["album"]["images"] = [{"url": "small", "width": 64}, {"url": "large", "width": 640}]
    db.set_setting("full_check", "1")
    run(sp, db)
    assert db.collection_songs("playlist:p")[0][0].cover == "large"
    sp.requests.clear()
    run(sp, db)
    assert sp.requests == ["liked"]
