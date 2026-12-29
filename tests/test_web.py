import asyncio
import json
import time

import pytest
from conftest import sp_track
from fastapi.testclient import TestClient
from test_job import FakeDownloader
from test_spotify_check import FakeSpotify

from music_sync.db import Database
from music_sync.web import server as srv

BASE = "http://127.0.0.1:8765"
OURS = {"X-Music-Sync": "1"}


@pytest.fixture
def web(tmp_path, monkeypatch, mp3_cache):
    (tmp_path / "data").mkdir()
    (tmp_path / "music").mkdir()
    db = Database(tmp_path / "data" / "music-sync.db")
    app = srv.create_app(db, tmp_path / "data")
    spotify = FakeSpotify(liked=[sp_track("a", duration_ms=10_000), sp_track("b", duration_ms=10_000)],
                          playlists=[("p", "Mix", "me", "v1", [sp_track("c", duration_ms=10_000)])])
    downloader = FakeDownloader(mp3_cache, id="soulseek")
    monkeypatch.setattr(srv, "signed_in_client", lambda *a: spotify)
    monkeypatch.setattr(srv, "enabled", lambda db: [downloader])
    with TestClient(app, base_url=BASE, headers=OURS) as c:
        c.db, c.downloader, c.spotify, c.music, c.data = db, downloader, spotify, tmp_path / "music", tmp_path / "data"
        yield c


def idle(web):
    for _ in range(500):
        a = web.get("/api/state").json()["activity"]
        if not a["running"]:
            return a
        time.sleep(0.01)
    raise AssertionError("still running")


def ready(web):
    assert web.post("/api/settings", json={"library_dir": str(web.music)}).status_code == 200
    assert web.post("/api/check").status_code == 200
    return idle(web)


def test_page_and_state_before_setup(web):
    assert "music-sync" in web.get("/").text
    s = web.get("/api/state").json()
    assert s["library"]["ok"] is False and s["ready"] == 0 and s["last_check"] is None


def test_check_then_choose_then_download(web):
    a = ready(web)
    assert a["kind"] == "check" and a["state"] == "done" and a["message"] == "Found 3 songs on Spotify."
    assert web.get("/api/state").json()["ready"] == 3
    assert web.post("/api/collections/playlist:p", json={"selected": False}).status_code == 200
    assert web.get("/api/state").json()["ready"] == 2
    assert web.post("/api/download", json={}).status_code == 200
    a = idle(web)
    assert (a["kind"], a["state"], a["total"], a["done"]) == ("download", "done", 2, 2)
    cols = {c["id"]: c for c in web.get("/api/collections").json()}
    assert cols["liked"]["have"] == 2 and cols["playlist:p"]["selected"] is False
    songs = web.get("/api/collections/liked").json()
    assert [(s["title"], s["have"]) for s in songs] == [("Song a", True), ("Song b", True)]


def test_second_check_reports_changes(web):
    ready(web)
    web.spotify.liked.pop()
    web.post("/api/check")
    assert idle(web)["message"] == "0 songs added and 1 removed on Spotify since the last check."


def test_imported_library_before_the_first_check(web):
    """Nothing counts as removed yet, and a folder that only lacks our marker can be connected."""
    web.db.import_entries({"spotify:track:a": {"status": "done", "path": "x.mp3", "artist": "A", "title": "T"}})
    web.db.set_setting("library_dir", str(web.music))
    s = web.get("/api/state").json()
    assert s["removed"] == 0 and s["library"]["connectable"] is False
    (web.music / "x.mp3").write_bytes(b"x")
    s = web.get("/api/state").json()
    assert s["library"]["ok"] is False and s["library"]["connectable"] is True


def test_songs_you_already_have_are_not_offered_after_a_check(web):
    """A new song that is the same recording as one in the library needs no download."""
    web.spotify.liked = [sp_track("a", isrc="X", duration_ms=10_000)]
    web.spotify.playlists = []
    ready(web)
    web.post("/api/download", json={})
    idle(web)
    web.spotify.liked.append(sp_track("again", isrc="X", duration_ms=10_000))
    web.post("/api/check")
    idle(web)
    s = web.get("/api/state").json()
    assert (s["ready"], s["have"], s["total"]) == (0, 2, 2)


def test_missing_and_retry_one(web):
    ready(web)
    web.downloader.plan = {"spotify:track:a": "not_found", "spotify:track:b": "failed"}
    web.post("/api/download", json={})
    assert idle(web)["failed"] == 2
    missing = web.get("/api/missing").json()
    assert [(m["title"], m["attempts"]) for m in missing] == [
        ("Song a", {"soulseek": "not_found"}), ("Song b", {"soulseek": "failed"})]
    assert "Song a" in web.get("/api/missing.csv").text
    web.downloader.plan = {}
    web.post("/api/download", json={"retry": True, "uris": ["spotify:track:a"]})
    idle(web)
    assert web.downloader.batches[-1] == ["spotify:track:a"]


def test_not_on_spotify(web):
    ready(web)
    web.post("/api/download", json={})
    idle(web)
    web.spotify.liked.pop(0)
    web.post("/api/check")
    idle(web)
    assert [s["title"] for s in web.get("/api/removed").json()] == ["Song a"]


def test_only_one_thing_at_a_time_and_stop(web):
    ready(web)
    web.downloader.plan = {"spotify:track:b": "hang"}
    web.post("/api/download", json={})
    for _ in range(200):
        if web.downloader.hanging.is_set():
            break
        time.sleep(0.01)
    assert web.post("/api/check").status_code == 409
    assert web.post("/api/settings", json={"library_dir": "/tmp"}).status_code == 409
    assert web.post("/api/stop").status_code == 200
    a = idle(web)
    assert a["state"] == "stopped" and a["done"] == 1
    assert web.get("/api/state").json()["ready"] == 2


def test_download_error_is_shown(web):
    ready(web)
    (web.music / ".music-sync").unlink()
    web.post("/api/download", json={})
    a = idle(web)
    assert a["state"] == "error" and "drive" in a["message"]


def test_check_error_is_shown(web, monkeypatch):
    def boom(*a):
        raise srv.SpotifyError("Not signed in to Spotify.")
    monkeypatch.setattr(srv, "signed_in_client", boom)
    web.post("/api/check")
    a = idle(web)
    assert a["state"] == "error" and a["message"] == "Not signed in to Spotify."


def test_settings_never_return_the_password(web):
    r = web.post("/api/settings", json={"soulseek_username": "me", "soulseek_password": "hunter2"})
    assert r.status_code == 200 and web.db.get_setting("soulseek_password") == "hunter2"
    assert "hunter2" not in r.text + web.get("/api/state").text + web.get("/api/settings").text
    web.post("/api/settings", json={"soulseek_username": "me", "soulseek_password": ""})
    assert web.db.get_setting("soulseek_password") == "hunter2"  # empty = unchanged


@pytest.mark.parametrize("bad", [{"library_dir": "/no/such/folder"}, {"soulseek_min_bitrate": 9999}])
def test_bad_settings_are_explained(web, bad):
    r = web.post("/api/settings", json=bad)
    assert r.status_code == 400 and r.json()["error"]


def test_choosing_an_old_library_imports_it(web):
    (web.music / "x.mp3").write_bytes(b"x")
    (web.music / ".library.json").write_text(json.dumps({"tracks": {"spotify:track:a": {
        "status": "done", "path": "x.mp3", "isrc": None, "artist": "A", "title": "T", "album": "B"}}}))
    r = web.post("/api/settings", json={"library_dir": str(web.music)})
    assert "Imported 1" in r.json()["message"]
    assert web.get("/api/state").json()["library"]["songs"] == 1


# ---- other websites must not be able to use it --------------------------------

def test_other_host_names_are_refused(web):
    assert web.get("/api/state", headers={"Host": "evil.example:8765"}).status_code == 403


def test_changes_need_our_header_and_origin(web):
    web.headers.pop("X-Music-Sync")
    assert web.post("/api/check").status_code == 403
    assert web.post("/api/check", headers={**OURS, "Origin": "https://evil.example"}).status_code == 403
    assert web.post("/api/check", headers={**OURS, "Origin": BASE}).status_code == 200


# ---- Spotify login ------------------------------------------------------------

class FakeAuth:
    def get_authorize_url(self, state):
        self.state = state
        return f"https://accounts.spotify.com/authorize?state={state}"

    def get_access_token(self, code, check_cache):
        assert not check_cache
        self.code = code


def test_login_round_trip(web, monkeypatch):
    auth = FakeAuth()
    monkeypatch.setattr(srv, "make_client", lambda cid, path: type("C", (), {"auth_manager": auth})())
    assert web.get("/login", follow_redirects=False).headers["location"] == "/#settings"  # no client id yet
    web.post("/api/settings", json={"spotify_client_id": "cid"})
    r = web.get("/login", follow_redirects=False)
    assert r.headers["location"].startswith("https://accounts.spotify.com/")
    assert web.get("/callback?code=X&state=wrong", follow_redirects=False).status_code == 400
    assert not hasattr(auth, "code")
    assert web.get(f"/callback?code=X&state={auth.state}", follow_redirects=False).headers["location"] == "/"
    assert auth.code == "X"
    assert web.get(f"/callback?code=X&state={auth.state}", follow_redirects=False).status_code == 400  # once only


async def test_event_stream_sends_changes(tmp_path):
    runner = srv.Runner(Database(tmp_path / "x.db"), tmp_path)
    stream = srv.activity_stream(runner, every=0.01)
    assert json.loads((await anext(stream)).removeprefix("data: "))["running"] is False
    runner.say("hello")
    assert json.loads((await asyncio.wait_for(anext(stream), 2)).removeprefix("data: "))["notices"][-1]["text"] == "hello"


def test_songs_say_which_playlist_or_album_they_come_from(web):
    ready(web)
    web.downloader.plan = {"spotify:track:c": "not_found"}
    web.post("/api/download", json={})
    finished = {s["title"]: s["from"] for s in idle(web)["finished"]}
    assert finished["Song a"] == [{"name": "Liked Songs", "kind": "liked", "owned": True}]
    mix = [{"name": "Mix", "kind": "playlist", "owned": True}]
    assert finished["Song c"] == mix and web.get("/api/missing").json()[0]["from"] == mix


# ---- Navidrome ----------------------------------------------------------------

ND = {"navidrome_url": "http://localhost:4533", "navidrome_username": "u", "navidrome_password": "ndpass"}


def test_navidrome_runs_after_a_download_only_when_switched_on(web, monkeypatch):
    calls = []
    monkeypatch.setattr(srv.navidrome, "update", lambda db, lib, report, again=False: calls.append(again) or "Navidrome: 4 favourites added.")
    ready(web)
    web.post("/api/download", json={"uris": ["spotify:track:a"]})
    assert "Navidrome" not in idle(web)["message"] and calls == []
    assert web.post("/api/settings", json={**ND, "navidrome_enabled": True}).status_code == 200
    web.post("/api/download", json={})
    assert "4 favourites" in idle(web)["message"] and calls == [False]
    assert web.post("/api/navidrome").status_code == 200
    a = idle(web)
    assert (a["kind"], a["state"], calls) == ("navidrome", "done", [False, True])


def test_navidrome_problem_does_not_spoil_a_finished_download(web, monkeypatch):
    def broken(*a, **k):
        raise srv.navidrome.NavidromeError("Couldn't reach Navidrome.")
    monkeypatch.setattr(srv.navidrome, "update", broken)
    ready(web)
    web.post("/api/settings", json={**ND, "navidrome_enabled": True})
    web.post("/api/download", json={})
    a = idle(web)
    assert a["state"] == "done" and a["done"] == 3 and "reach Navidrome" in a["message"]
    web.post("/api/navidrome")
    assert idle(web)["state"] == "error"


def test_navidrome_settings(web):
    web.post("/api/settings", json={**ND, "navidrome_enabled": True})
    r = web.get("/api/settings")
    assert "ndpass" not in r.text and r.json()["navidrome_enabled"] is True
    web.post("/api/settings", json={"navidrome_enabled": False})
    s = web.get("/api/settings").json()
    assert s["navidrome_enabled"] is False and s["navidrome_url"] == ND["navidrome_url"]
    assert web.post("/api/settings", json={"navidrome_url": "ftp://x"}).status_code == 400


# ---- Docker and first setup ----------------------------------------------------

def test_state_estimates_the_space_the_new_songs_need(web, monkeypatch):
    ready(web)
    s = web.get("/api/state").json()
    assert s["ready_bytes"] == 3 * 10 * 40_000  # three songs of 10 s at 320 kbit/s
    assert s["library"]["free_bytes"] > 0


def test_song_without_a_length_counts_as_an_average_one(web):
    web.spotify.liked[0]["duration_ms"] = None
    ready(web)
    assert web.get("/api/state").json()["ready_bytes"] == 2 * 10 * 40_000 + 240 * 40_000


def test_container_suggests_its_music_folder(web, monkeypatch):
    assert web.get("/api/settings").json()["suggested_dir"] == ""
    monkeypatch.setenv("MUSIC_SYNC_LIBRARY", "/music")
    s = web.get("/api/settings").json()
    assert (s["library_dir"], s["suggested_dir"]) == ("", "/music")


@pytest.mark.parametrize("value, host", [(None, "127.0.0.1"), ("0.0.0.0", "0.0.0.0")])
def test_listens_on_this_computer_only_unless_told_otherwise(tmp_path, monkeypatch, value, host):
    import uvicorn
    monkeypatch.delenv("MUSIC_SYNC_LISTEN", raising=False)
    if value:
        monkeypatch.setenv("MUSIC_SYNC_LISTEN", value)
    seen = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: seen.append(self.config.host))
    srv.serve(Database(tmp_path / "x.db"), tmp_path, open_browser=False)
    assert seen == [host]


def test_times_say_their_timezone(web):
    """A container runs in UTC; the browser has to be able to show local time."""
    from datetime import datetime
    ready(web)
    s = web.get("/api/state").json()
    assert datetime.fromisoformat(s["last_check"]).tzinfo is not None
    assert all(abs(n["time"] - time.time()) < 60 for n in s["activity"]["notices"]) and s["activity"]["notices"]


def test_switching_youtube_on_offers_the_missing_songs_again(web):
    ready(web)
    web.db.record_attempt("spotify:track:a", "soulseek", "not_found")
    assert web.get("/api/settings").json()["youtube_enabled"] is False
    assert web.get("/api/state").json()["missing"] == 1
    assert web.post("/api/settings", json={"youtube_enabled": True}).status_code == 200
    s = web.get("/api/state").json()
    assert (s["missing"], s["ready"]) == (0, 3) and web.get("/api/settings").json()["youtube_enabled"] is True


def test_container_uses_its_music_folder_by_itself(tmp_path, monkeypatch):
    music = tmp_path / "music"
    music.mkdir()
    db = Database(tmp_path / "x.db")
    srv.use_container_folder(db)
    assert db.get_setting("library_dir") is None  # not in a container
    monkeypatch.setenv("MUSIC_SYNC_LIBRARY", str(tmp_path / "gone"))
    srv.use_container_folder(db)
    assert db.get_setting("library_dir") is None
    monkeypatch.setenv("MUSIC_SYNC_LIBRARY", str(music))
    (music / ".library.json").write_text("{}")
    srv.use_container_folder(db)
    assert db.get_setting("library_dir") is None  # an older library: the page imports it
    (music / ".library.json").unlink()
    srv.use_container_folder(db)
    assert db.get_setting("library_dir") == str(music) and (music / ".music-sync").exists()


def test_youtube_alone_is_enough_to_start(web):
    assert web.get("/api/state").json()["can_download"] is False
    web.post("/api/settings", json={"youtube_enabled": True})
    assert web.get("/api/state").json()["can_download"] is True
    assert web.db.downloader_ids() == ["youtube"]
    web.post("/api/settings", json={"soulseek_username": "u", "soulseek_password": "p"})
    assert web.db.downloader_ids() == ["soulseek", "youtube"]
