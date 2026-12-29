"""Shared test helpers: Spotify API objects and MP3 files."""

import shutil
import subprocess
from pathlib import Path

import pytest

PROFILE_ID = "me123"


def sp_track(tid, title=None, artists=("Artist",), album="Album", album_artist=None,
             isrc=None, duration_ms=200_000, track_number=1, disc_number=1,
             release_date="2001-05-01", with_album=True, type_="track", is_local=False):
    """A Spotify track object shaped like the API returns it."""
    obj = {
        "id": tid, "uri": f"spotify:track:{tid}", "name": title or f"Song {tid}",
        "type": type_, "is_local": is_local,
        "artists": [{"name": a} for a in artists],
        "duration_ms": duration_ms, "track_number": track_number, "disc_number": disc_number,
        "external_ids": {"isrc": isrc} if isrc else {},
    }
    if with_album:
        obj["album"] = {"name": album, "release_date": release_date,
                        "artists": [{"name": album_artist or artists[0]}]}
    return obj


def playlist_item(track, use_item=True):
    entry = {"added_at": "2024-01-01T00:00:00Z", "added_by": {"id": "x"}, "is_local": False}
    if use_item:
        entry["item"] = track
        entry["track"] = track
    else:
        entry["track"] = track
    return entry


def make_mp3(path: Path, seconds: int) -> Path:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "anullsrc=r=44100:cl=stereo", "-t", str(seconds), "-b:a", "192k",
                    str(path)], check=True)
    return path


@pytest.fixture(scope="session")
def mp3_cache(tmp_path_factory):
    """Generate fixture MP3s once per session; returns {seconds: path}."""
    d = tmp_path_factory.mktemp("mp3")
    return {s: make_mp3(d / f"{s}s.mp3", s) for s in (3, 10)}


@pytest.fixture
def mp3_copy(mp3_cache, tmp_path):
    """Return a function that copies a fixture MP3 of N seconds to a path."""
    def _copy(seconds: int, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(mp3_cache[seconds], dest)
        return dest
    return _copy
