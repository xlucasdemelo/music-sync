import json

import pytest
from conftest import snap, uris

from music_sync.importer import import_library


def entry(status, path=None, isrc=None, **kw):
    e = {"isrc": isrc, "artist": "A", "title": "T", "album": "B", "attempts": 2,
         "last_try": "2026-12-24T01:00:00", "status": status, **kw}
    if path:
        e["path"] = path
    return e


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    (root / ".library.json").write_text(json.dumps({"version": 1, "tracks": {
        "a": entry("done", "x/a.mp3", "I1", source={"user": "u", "remote_path": "r", "bitrate": 320}),
        "b": entry("done", "x/a.mp3", "I1", alias_of="a"),
        "c": entry("done", "x/c.mp3", "I1"),  # same ISRC, its own copy: must keep its own path
        "d": entry("not_found"),
        "e": entry("failed"),
    }}))
    return root


EXPECTED = {"done": 3, "not_found": 1, "failed": 1, "files": 2}


def test_import_counts_and_shared_files(db, lib):
    assert import_library(db, lib) == EXPECTED
    assert db.path_of("b") == "x/a.mp3" and db.path_of("c") == "x/c.mp3"


def test_import_twice_changes_nothing(db, lib):
    import_library(db, lib)
    before = db.counts()
    assert import_library(db, lib) == EXPECTED
    assert db.counts() == before


def test_import_leaves_old_record_untouched(db, lib):
    before = (lib / ".library.json").read_bytes()
    import_library(db, lib)
    assert (lib / ".library.json").read_bytes() == before


def test_check_after_import_downloads_nothing_again(db, lib):
    import_library(db, lib)
    db.apply_snapshot(snap(liked=list("abcde")))
    assert db.needed(["soulseek"]) == []
    assert uris(db.needed(["soulseek"], retry=True)) == ["d", "e"]


def test_import_keeps_newer_state(db, lib):
    db.apply_snapshot(snap(liked=["d"]))
    db.add_file("d", "new/d.mp3", {})
    import_library(db, lib)
    assert db.path_of("d") == "new/d.mp3" and db.missing(["soulseek"]) == []


@pytest.mark.parametrize("content", [None, "{broken", "[]"])
def test_missing_or_broken_record_is_a_clear_error(db, tmp_path, content):
    if content is not None:
        (tmp_path / ".library.json").write_text(content)
    with pytest.raises(ValueError, match=".library.json"):
        import_library(db, tmp_path)
