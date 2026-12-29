import json
import sqlite3
import stat

import pytest
from conftest import T, snap, uris

from music_sync.db import Database
from music_sync.models import Collection


def test_needed_order_and_once(db):
    db.apply_snapshot(snap(liked=["a", "b"], **{"playlist:p": ["b", "c"]}))
    assert uris(db.needed(["soulseek"])) == ["a", "b", "c"]


def test_unticked_collection_not_needed_and_stays_unticked(db):
    db.apply_snapshot(snap(liked=["a"], **{"playlist:p": ["a", "c"]}))
    db.set_selected("playlist:p", False)
    db.apply_snapshot(snap(liked=["a"], **{"playlist:p": ["a", "c", "d"]}))
    assert uris(db.needed(["soulseek"])) == ["a"]


def test_set_selected_unknown_id(db):
    with pytest.raises(KeyError):
        db.set_selected("playlist:nope", True)


def test_attempted_song_needed_only_on_retry_or_new_downloader(db):
    db.apply_snapshot(snap(liked=["a"]))
    db.record_attempt("a", "soulseek", "not_found")
    assert db.needed(["soulseek"]) == []
    assert uris(db.needed(["soulseek"], retry=True)) == ["a"]
    assert uris(db.needed(["soulseek", "other"])) == ["a"]
    assert db.missing(["soulseek"])[0].attempts == {"soulseek": "not_found"}
    assert db.missing(["soulseek", "other"]) == []


def test_add_file_links_same_isrc_and_clears_attempts(db):
    db.apply_snapshot(snap(liked=["a", "b"], songs=[T("a", isrc="X"), T("b", isrc="X")]))
    db.record_attempt("b", "soulseek", "failed")
    assert db.add_file("a", "A/B/a.mp3", {"user": "u"}) == 2
    assert db.path_of("b") == "A/B/a.mp3"
    assert db.missing(["soulseek"]) == []
    assert db.counts()["failed"] == 0


def test_songs_without_isrc_are_never_linked(db):
    db.apply_snapshot(snap(liked=["a", "b"]))
    assert db.add_file("a", "a.mp3", {}) == 1
    assert db.link_known_recordings() == 0
    assert db.path_of("b") is None


def test_link_known_recordings(db):
    db.apply_snapshot(snap(liked=["a"], songs=[T("a", isrc="X")]))
    db.add_file("a", "a.mp3", {})
    db.apply_snapshot(snap(liked=["a", "b"], songs=[T("a", isrc="X"), T("b", isrc="X")]))
    assert db.path_of("b") is None
    assert db.link_known_recordings() == 1
    assert db.path_of("b") == "a.mp3"


def test_removed_collection_keeps_file(db):
    db.apply_snapshot(snap(liked=["a"], **{"playlist:p": ["a"]}))
    db.add_file("a", "a.mp3", {})
    result = db.apply_snapshot(snap(liked=[]))
    assert db.path_of("a") == "a.mp3" and db.needed(["soulseek"]) == []
    assert result.removed_collections == ["playlist:p"] and result.removed_songs == 1


def test_uris_none_keeps_stored_songs(db):
    db.apply_snapshot(snap(liked=[], **{"playlist:p": ["a"]}))
    db.apply_snapshot(snap(liked=[], **{"playlist:p": None}))
    assert [t.uri for t, _ in db.collection_songs("playlist:p")] == ["a"]


def test_playlist_keeps_duplicates_in_order(db):
    db.apply_snapshot(snap(**{"playlist:p": ["a", "b", "a"]}))
    assert [t.uri for t, _ in db.collection_songs("playlist:p")] == ["a", "b", "a"]
    assert db.collections()[0].total == 2  # different songs


def test_apply_snapshot_is_all_or_nothing(db):
    db.apply_snapshot(snap(liked=["a"]))
    bad = snap(liked=["b"], **{"playlist:p": ["ghost"]})
    del bad.songs["ghost"]
    with pytest.raises(sqlite3.IntegrityError):
        db.apply_snapshot(bad)
    assert [c.id for c in db.collections()] == ["liked"]
    assert [t.uri for t, _ in db.collection_songs("liked")] == ["a"]


def test_collection_status_counts(db):
    db.apply_snapshot(snap(liked=["a", "b", "c"]))
    db.add_file("a", "a.mp3", {})
    db.record_attempt("b", "soulseek", "failed")
    s = db.collections()[0]
    assert (s.total, s.have, s.new, s.missing, s.selected) == (3, 1, 1, 1, True)


def test_check_result_counts_changes(db):
    first = db.apply_snapshot(snap(liked=["a"]))
    assert first.added_songs == 1 and first.new_collections == ["liked"]
    second = db.apply_snapshot(snap(liked=["b", "c"]))
    assert (second.added_songs, second.removed_songs, second.new_collections) == (2, 1, [])


def test_snapshot_and_album_ids(db):
    s = snap(liked=[], **{"album:x": ["a"]})
    s.collections.append(Collection("playlist:p", "playlist", "P", True, "v1", ()))
    db.apply_snapshot(s)
    assert db.snapshot_ids() == {"playlist:p": "v1"}
    assert db.album_ids() == {"album:x"}


def test_forget_file_makes_song_needed_again(db):
    db.apply_snapshot(snap(liked=["a"]))
    db.add_file("a", "a.mp3", {})
    assert db.path_taken("a.mp3") and db.all_paths() == ["a.mp3"]
    assert db.forget_file("a.mp3") == 1
    assert uris(db.needed(["soulseek"])) == ["a"]
    assert not db.path_taken("a.mp3")


def test_track_survives_storage(db):
    t = T("a", isrc="X")
    db.apply_snapshot(snap(liked=["a"], songs=[t]))
    assert db.needed(["soulseek"]) == [t]


def test_coverage_counts_each_song_on_spotify_once(db):
    db.apply_snapshot(snap(liked=["a", "b"], **{"playlist:p": ["b", "c"]}))
    db.add_file("a", "a.mp3", {})
    db.apply_snapshot(snap(liked=["a", "b"], **{"playlist:p": ["b", "c"]}))
    assert db.coverage() == (1, 3)


def test_jobs_are_recorded(db):
    job = db.start_job()
    db.finish_job(job, "done", {"downloaded": 2})
    row = db.con.execute("SELECT state, counts FROM jobs WHERE id = ?", (job,)).fetchone()
    assert row["state"] == "done" and json.loads(row["counts"]) == {"downloaded": 2}


def test_database_file_is_private_and_reopens(tmp_path):
    p = tmp_path / "x.db"
    Database(p).set_setting("k", "v")
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert Database(p).get_setting("k") == "v"
    assert Database(p).get_setting("nope") is None


def test_not_on_spotify(db):
    db.apply_snapshot(snap(liked=["a", "b", "c", "d"], songs=[T("c", isrc="X"), T("d", isrc="X")]))
    for u in "abc":
        db.add_file(u, f"{u}.mp3", {})
    assert db.not_on_spotify() == []
    db.apply_snapshot(snap(liked=["b", "d"]))  # d shares c's file, so that file is still wanted
    assert [(t.uri, p) for t, p in db.not_on_spotify()] == [("a", "a.mp3")]


def test_sources_name_the_ticked_collections_a_song_is_in(db):
    db.apply_snapshot(snap(liked=["a"], **{"playlist:p": ["a", "b", "a"], "album:x": ["b"]}))
    db.set_selected("album:x", False)
    names = {u: [s["name"] for s in found] for u, found in db.sources().items()}
    assert names == {"a": ["liked", "playlist:p"], "b": ["playlist:p"]}
    assert db.sources()["b"] == [{"name": "playlist:p", "kind": "playlist", "owned": True}]
