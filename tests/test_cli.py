import csv
import fcntl
import json
import stat

import pytest
from conftest import sp_track
from test_job import FakeDownloader
from test_spotify_check import FakeSpotify

from music_sync import cli
from music_sync.downloaders.base import DownloaderError


@pytest.fixture
def app(tmp_path, monkeypatch, capsys, mp3_cache):
    """app("command", ...) -> (exit code, everything printed). Spotify and Soulseek are fakes."""
    monkeypatch.setenv("MUSIC_SYNC_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "hunter2")
    (tmp_path / "music").mkdir()

    def _run(*argv):
        code = cli.main([str(a) for a in argv])
        out = capsys.readouterr()
        return code, out.out + out.err
    _run.library = tmp_path / "music"
    _run.data = tmp_path / "data"
    _run.spotify = FakeSpotify(liked=[sp_track("a", duration_ms=10_000), sp_track("b", duration_ms=10_000)],
                               playlists=[("p", "Mix", "me", "v1", [sp_track("c", duration_ms=10_000)])])
    _run.downloader = FakeDownloader(mp3_cache, id="soulseek")
    monkeypatch.setattr(cli, "make_client", lambda client_id, token: _run.spotify)
    monkeypatch.setattr(cli, "enabled", lambda db: [_run.downloader])
    return _run


def setup(app):
    code, out = app("setup", "--library", app.library, "--client-id", "cid", "--soulseek-user", "me")
    assert code == 0, out
    return out


def test_setup_import_check_list_download_flow(app):
    setup(app)
    old = app.library / "Old" / "a.mp3"
    old.parent.mkdir()
    old.write_bytes(b"x")
    (app.library / ".library.json").write_text(json.dumps({"tracks": {"spotify:track:a": {
        "status": "done", "path": "Old/a.mp3", "isrc": None, "artist": "A", "title": "T", "album": "B"}}}))
    code, out = app("import")
    assert code == 0 and "1" in out
    code, out = app("check")
    assert code == 0 and "3 songs added" in out
    code, out = app("list")
    assert "[x]" in out and "playlist:p" in out and "Mix" in out
    code, out = app("download")
    assert code == 0 and "2 downloaded" in out and "+ Artist - Song b" in out
    assert app.downloader.batches == [["spotify:track:b", "spotify:track:c"]]
    assert old.read_bytes() == b"x"
    assert (app.library / "Playlists" / "Mix.m3u8").exists()
    code, out = app("status")
    assert code == 0 and "3" in out


def test_unselect_then_download_skips_it(app):
    setup(app)
    app("check")
    assert app("unselect", "playlist:p")[0] == 0
    assert "[ ]" in app("list")[1]
    app("download")
    assert app.downloader.batches == [["spotify:track:a", "spotify:track:b"]]


def test_unselect_unknown_id_is_a_clear_error(app):
    setup(app)
    code, out = app("unselect", "playlist:nope")
    assert code == 1 and "playlist:nope" in out


def test_second_copy_refuses(app):
    setup(app)
    with open(app.data / "lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        code, out = app("download")
    assert code == 1 and "music-sync is already running." in out


def test_missing_csv_columns(app, tmp_path):
    setup(app)
    app("check")
    app.downloader.plan = {"spotify:track:a": "not_found"}
    code, out = app("download")
    assert "1 missing" in out
    app("missing", "--csv", tmp_path / "m.csv")
    rows = list(csv.DictReader(open(tmp_path / "m.csv", encoding="utf-8")))
    assert rows == [{"status": "not_found", "artist": "Artist", "title": "Song a", "album": "Album",
                     "spotify_uri": "spotify:track:a"}]


def test_download_before_check_says_what_to_do(app):
    setup(app)
    code, out = app("download")
    assert code == 1 and "music-sync check" in out


@pytest.mark.parametrize("command", ["check", "download", "import"])
def test_commands_before_setup_say_what_to_do(app, command):
    code, out = app(command)
    assert code == 1 and "music-sync setup" in out


def test_failed_soulseek_login_is_one_clear_line(app):
    setup(app)
    app("check")
    app.downloader.plan = {f"spotify:track:{i}": "silent" for i in "abc"}
    app.downloader.crash = DownloaderError("Soulseek says the password is wrong for that username.")
    code, out = app("download")
    assert code == 1 and "password is wrong" in out and "Traceback" not in out


def test_other_account_is_refused(app):
    setup(app)
    app("check")
    app.spotify = FakeSpotify(me="stranger")
    code, out = app("check")
    assert code == 1 and "stranger" in out


def test_setup_refuses_a_folder_without_the_known_files(app, tmp_path):
    setup(app)
    app("check")
    app("download")
    (tmp_path / "empty").mkdir()
    code, out = app("setup", "--library", tmp_path / "empty")
    assert code == 1 and "none of your" in out
    assert not (tmp_path / "empty" / ".music-sync").exists()
    app.library.rename(tmp_path / "moved")
    assert app("setup", "--library", tmp_path / "moved")[0] == 0
    app("download")
    assert len(app.downloader.batches) == 1  # nothing downloaded again


def test_password_never_in_output_or_log(app):
    out = setup(app) + app("check")[1] + app("status")[1] + app("download")[1]
    assert "hunter2" not in out
    assert "hunter2" not in (app.data / "music-sync.log").read_text()


def test_data_dir_is_private(app):
    setup(app)
    assert stat.S_IMODE(app.data.stat().st_mode) == 0o700


def test_first_check_does_not_list_every_playlist(app):
    setup(app)
    app.spotify = FakeSpotify(playlists=[(f"p{i}", f"Mix{i}", "me", "v", []) for i in range(30)])
    out = app("check")[1]
    assert "New: Liked Songs, Mix0" in out and "and 21 more" in out and "Mix29" not in out.split("New:")[1]


def test_check_updates_playlist_files(app):
    setup(app)
    app("check")
    app("download")
    app.spotify.playlists[0] = ("p", "Mix", "me", "v2", [])
    app("check")
    assert "# 0 of 0 songs" in (app.library / "Playlists" / "Mix.m3u8").read_text()
