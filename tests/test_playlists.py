from conftest import T, snap

from music_sync.models import Collection
from music_sync.playlists import MARKER, OLD_MARKER, write_playlists


def fill(db, playlists, liked=(), songs=(), done=()):
    """playlists: (id, name, [uris])."""
    s = snap(songs=songs, liked=list(liked))
    s.collections[0] = Collection("liked", "liked", "Liked Songs", True, None, tuple(liked))
    known = {t.uri: t for t in songs}
    for pid, name, us in playlists:
        s.collections.append(Collection(f"playlist:{pid}", "playlist", name, True, None, tuple(us)))
        s.songs.update({u: known.get(u) or T(u) for u in us})
    db.apply_snapshot(s)
    for u in done:
        db.add_file(u, f"Artist/Album/Artist - {s.songs[u].title}.mp3", {})


def read(root, name):
    return (root / "Playlists" / name).read_text(encoding="utf-8").splitlines()


def test_writes_in_spotify_order_relative_paths(db, tmp_path):
    fill(db, [("p", "Mix", ["b", "a"])], songs=[T("a", "Alpha"), T("b", "Beta")], done=["a", "b"])
    write_playlists(tmp_path, db)
    assert read(tmp_path, "Mix.m3u8") == [
        "#EXTM3U", MARKER, "# 2 of 2 songs available",
        "#EXTINF:10,Artist - Beta", "../Artist/Album/Artist - Beta.mp3",
        "#EXTINF:10,Artist - Alpha", "../Artist/Album/Artist - Alpha.mp3"]


def test_omits_missing_and_counts(db, tmp_path):
    fill(db, [("p", "P", ["a", "b", "c"])], done=["a", "c"])
    result = write_playlists(tmp_path, db)
    lines = read(tmp_path, "P.m3u8")
    assert lines[2] == "# 2 of 3 songs available"
    assert sum(1 for line in lines if line.startswith("../")) == 2
    assert ("P", 2, 3) in result


def test_duplicate_and_odd_names(db, tmp_path):
    fill(db, [("1", "Mix", ["a"]), ("2", "Mix", ["a"]), ("3", "___", ["a"]), ("4", "AC/DC?", ["a"])], done=["a"])
    write_playlists(tmp_path, db)
    assert sorted(p.name for p in (tmp_path / "Playlists").iterdir()) == [
        "AC_DC_.m3u8", "Liked Songs.m3u8", "Mix (2).m3u8", "Mix.m3u8", "___.m3u8"]
    assert read(tmp_path, "AC_DC_.m3u8")[3] == "#PLAYLIST:AC/DC?"


def test_liked_songs_file(db, tmp_path):
    fill(db, [], liked=["a"], done=["a"])
    assert ("Liked Songs", 1, 1) in write_playlists(tmp_path, db)
    assert read(tmp_path, "Liked Songs.m3u8")[-1] == "../Artist/Album/Artist - Song a.mp3"


def test_leaves_user_files_alone_and_removes_old_generated_ones(db, tmp_path):
    fill(db, [("p", "Current", ["a"])], done=["a"])
    pl = tmp_path / "Playlists"
    pl.mkdir()
    (pl / "Mine.m3u8").write_text("#EXTM3U\n../x.mp3\n")
    (pl / "Old.m3u8").write_text(f"#EXTM3U\n{MARKER}\n# 0 of 1 songs available\n")
    write_playlists(tmp_path, db)
    assert (pl / "Mine.m3u8").exists() and (pl / "Current.m3u8").exists()
    assert not (pl / "Old.m3u8").exists()


def test_user_file_with_the_name_of_a_spotify_playlist_is_kept(db, tmp_path):
    fill(db, [("p", "Mix", ["a"])], done=["a"])
    (tmp_path / "Playlists").mkdir()
    (tmp_path / "Playlists" / "Mix.m3u8").write_text("#EXTM3U\n../mine.mp3\n")
    write_playlists(tmp_path, db)
    assert read(tmp_path, "Mix.m3u8") == ["#EXTM3U", "../mine.mp3"]
    assert read(tmp_path, "Mix (2).m3u8")[1] == MARKER


def test_no_check_yet_leaves_old_playlists_alone(db, tmp_path):
    (tmp_path / "Playlists").mkdir()
    old = tmp_path / "Playlists" / "Mix.m3u8"
    old.write_text(f"#EXTM3U\n{OLD_MARKER}\n# 1 of 1 songs available\n")
    assert write_playlists(tmp_path, db) == []
    assert old.exists()


def test_old_marker_files_are_replaced_after_a_check(db, tmp_path):
    fill(db, [("p", "Mix", ["a"])], done=["a"])
    (tmp_path / "Playlists").mkdir()
    for name in ("Mix", "Gone"):
        (tmp_path / "Playlists" / f"{name}.m3u8").write_text(f"#EXTM3U\n{OLD_MARKER}\n")
    write_playlists(tmp_path, db)
    assert read(tmp_path, "Mix.m3u8")[1] == MARKER
    assert not (tmp_path / "Playlists" / "Gone.m3u8").exists()


def test_unticked_playlist_is_written_only_if_it_has_songs(db, tmp_path):
    fill(db, [("p", "Has", ["a"]), ("q", "Empty", ["b"])], done=["a"])
    db.set_selected("playlist:p", False)
    db.set_selected("playlist:q", False)
    write_playlists(tmp_path, db)
    assert (tmp_path / "Playlists" / "Has.m3u8").exists()
    assert not (tmp_path / "Playlists" / "Empty.m3u8").exists()
