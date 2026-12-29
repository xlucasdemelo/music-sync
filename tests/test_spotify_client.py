import stat

import pytest
import spotipy
from spotipy.exceptions import SpotifyException

from music_sync import spotify as sp_mod
from music_sync.spotify import PoliteSpotify, SpotifyError, explain_error, make_client


def error(status, reason=None, retry_after=None):
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else {}
    return SpotifyException(status, -1, "msg", reason=reason, headers=headers)


@pytest.fixture
def api(monkeypatch):
    """api.answers: what each request returns or raises, in order. api.slept: waits."""
    class Api:
        answers, slept, calls = [], [], 0
    api = Api()
    api.answers, api.slept = [], []

    def _get(self, url, args=None, payload=None, **kw):
        api.calls += 1
        a = api.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(spotipy.Spotify, "_get", _get)
    monkeypatch.setattr(sp_mod.time, "sleep", api.slept.append)
    return api


def test_429_waits_retry_after_then_succeeds(api):
    api.answers = [error(429, retry_after=7), {"ok": 1}]
    assert PoliteSpotify(auth="x")._get("me") == {"ok": 1}
    assert api.slept == [7]


def test_quota_exceeded_stops_at_once(api):
    api.answers = [error(429, reason="QUOTA_EXCEEDED", retry_after=1)]
    with pytest.raises(SpotifyError, match="quota"):
        PoliteSpotify(auth="x")._get("me")
    assert api.slept == [] and api.calls == 1


def test_429_gives_up_after_three_retries(api):
    api.answers = [error(429, retry_after=1) for _ in range(10)]
    with pytest.raises(SpotifyException):
        PoliteSpotify(auth="x")._get("me")
    assert api.calls == 4


def test_very_long_wait_is_not_waited_for(api):
    api.answers = [error(429, retry_after=4000)]
    with pytest.raises(SpotifyException):
        PoliteSpotify(auth="x")._get("me")
    assert api.slept == []


def test_403_message_mentions_premium_and_user_management():
    msg = explain_error(error(403))
    assert "Premium" in msg and "User Management" in msg


def test_401_message_says_to_login_again():
    assert "music-sync login" in explain_error(error(401))


def test_token_file_is_private(tmp_path):
    path = tmp_path / "token"
    client = make_client("client-id", path)
    client.auth_manager.cache_handler.save_token_to_cache({"access_token": "secret"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert client.auth_manager.cache_handler.get_cached_token() == {"access_token": "secret"}
    assert client.auth_manager.redirect_uri == "http://127.0.0.1:8765/callback"
