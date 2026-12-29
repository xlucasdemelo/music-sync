import errno
import os

import pytest
from conftest import T, snap, uris
from mutagen.id3 import ID3

from music_sync import library as lib_mod
from music_sync.library import Library, LibraryUnavailable


@pytest.fixture
def lib(tmp_path, db):
    root = tmp_path / "lib"
    root.mkdir()
    library = Library(root, db)
    library.set_up()
    db.apply_snapshot(snap(liked=["a", "b"], songs=[T("a", "Change"), T("b", "Change")]))
    return library


@pytest.fixture
def incoming(lib, mp3_copy):
    """incoming(seconds) -> a downloaded file waiting to be accepted."""
    def _file(seconds=10, name="x.mp3"):
        return mp3_copy(seconds, lib.incoming("fake") / name)
    return _file


REL = "Artist/Album/Artist - Change.mp3"


def test_accept_files_tags_and_links(lib, db, incoming):
    f = incoming()
    assert lib.accept(T("a", "Change"), f, {"user": "u"}) is True
    assert db.path_of("a") == REL
    assert str(ID3(lib.root / REL)["TXXX:spotify_uri"]) == "a"
    assert not f.exists()


def test_accept_rejects_wrong_length_and_removes_file(lib, db, incoming):
    f = incoming(3)
    assert lib.accept(T("a", "Change", dur=20_000), f, {}) is False
    assert not f.exists() and db.path_of("a") is None


def test_accept_same_name_different_recording_gets_2(lib, db, incoming):
    lib.accept(T("a", "Change"), incoming(), {})
    lib.accept(T("b", "Change"), incoming(), {})
    assert db.path_of("b") == "Artist/Album/Artist - Change (2).mp3"
    assert (lib.root / REL).exists() and (lib.root / db.path_of("b")).exists()


def test_accept_never_overwrites_a_file_the_app_does_not_know(lib, db, incoming):
    (lib.root / REL).parent.mkdir(parents=True)
    (lib.root / REL).write_text("mine")
    lib.accept(T("a", "Change"), incoming(), {})
    assert (lib.root / REL).read_text() == "mine" and db.path_of("a").endswith("(2).mp3")


def test_accept_song_already_present_does_not_add_a_file(lib, db, incoming):
    lib.accept(T("a", "Change"), incoming(), {})
    again = incoming()
    assert lib.accept(T("a", "Change"), again, {}) is True
    assert db.all_paths() == [REL] and not again.exists()


def test_accept_without_marker_raises_and_records_nothing(lib, db, incoming):
    f = incoming()
    (lib.root / ".music-sync").unlink()
    with pytest.raises(LibraryUnavailable):
        lib.accept(T("a", "Change"), f, {})
    assert db.path_of("a") is None and not (lib.root / "Artist").exists()


def test_accept_disk_full_raises_library_unavailable(lib, db, incoming, monkeypatch):
    def full(*a):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(lib_mod.os, "replace", full)
    with pytest.raises(LibraryUnavailable):
        lib.accept(T("a", "Change"), incoming(), {})
    assert db.path_of("a") is None


def test_check_refuses_when_nearly_full(lib, monkeypatch):
    monkeypatch.setattr(lib_mod.shutil, "disk_usage", lambda p: (100, 100, 1000))
    with pytest.raises(LibraryUnavailable, match="space"):
        lib.check()


def test_reconcile_requeues_deleted_song(lib, db, incoming):
    lib.accept(T("a", "Change"), incoming(), {})
    assert lib.reconcile() == 0
    (lib.root / REL).unlink()
    assert lib.reconcile() == 1
    assert uris(db.needed(["soulseek"])) == ["a", "b"]


def test_reconcile_without_marker_forgets_nothing(lib, db, incoming):
    lib.accept(T("a", "Change"), incoming(), {})
    (lib.root / ".music-sync").unlink()
    (lib.root / REL).unlink()
    with pytest.raises(LibraryUnavailable):
        lib.reconcile()
    assert db.all_paths() == [REL]


def test_clear_incoming_removes_nested(lib):
    folder = lib.incoming("fake") / "user" / "folder"
    folder.mkdir(parents=True)
    (folder / "part.mp3").write_bytes(b"x")
    lib.clear_incoming()
    assert not (lib.root / ".incoming").exists()


def test_set_up_refuses_missing_folder(tmp_path, db):
    with pytest.raises(LibraryUnavailable, match="does not exist"):
        Library(tmp_path / "nope", db).set_up()


def test_set_up_refuses_unmounted_media_path(tmp_path, db, monkeypatch):
    # the empty mount-point folder exists on the system disk while the drive is unplugged
    root = tmp_path / "media" / "me" / "uuid" / "music"
    root.mkdir(parents=True)
    monkeypatch.setattr(lib_mod, "MEDIA_ROOTS", (str(tmp_path / "media"),))
    monkeypatch.setattr(os.path, "ismount", lambda p: os.path.abspath(p) == "/")
    with pytest.raises(LibraryUnavailable, match="not mounted"):
        Library(root, db).set_up()
    assert list(root.iterdir()) == []


def test_set_up_accepts_mounted_media_path(tmp_path, db, monkeypatch):
    drive = tmp_path / "media" / "me" / "uuid"
    (drive / "music").mkdir(parents=True)
    monkeypatch.setattr(lib_mod, "MEDIA_ROOTS", (str(tmp_path / "media"),))
    monkeypatch.setattr(os.path, "ismount", lambda p: os.path.abspath(p) in ("/", str(drive)))
    Library(drive / "music", db).set_up()
    Library(drive / "music", db).check()
