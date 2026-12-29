"""Library file naming, MP3 checking and ID3 tagging."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from mutagen import MutagenError
from mutagen.id3 import (ID3, ID3NoHeaderError, TALB, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK,
                         TSRC, TXXX)
from mutagen.mp3 import MP3

from music_sync.models import Track

FORBIDDEN = re.compile(r'[/\\:*?"<>|]')


def safe_name(text: str, max_len: int = 120) -> str:
    """A filesystem-safe name. max_len counts UTF-8 bytes (ext4 allows 255 per
    name, and a filename joins two of these), so it is also ≤ max_len characters."""
    name = FORBIDDEN.sub("_", text or "")
    name = "".join(ch for ch in name if ch.isprintable())
    name = name.encode("utf-8")[:max_len].decode("utf-8", errors="ignore")
    name = name.strip(" .")
    return name or "Unknown"


def target_relpath(track: Track, taken: Callable[[str], bool]) -> str:
    folder = f"{safe_name(track.album_artist)}/{safe_name(track.album)}"
    stem = f"{safe_name(track.first_artist)} - {safe_name(track.title)}"
    rel = f"{folder}/{stem}.mp3"
    n = 2
    while taken(rel):
        rel = f"{folder}/{stem} ({n}).mp3"
        n += 1
    return rel


def verify_mp3(path: Path, expected_s: int | None, tolerance: int = 5) -> bool:
    try:
        audio = MP3(str(path))
    except (MutagenError, OSError):
        return False
    length = audio.info.length if audio.info else 0
    if length <= 0:
        return False
    return expected_s is None or abs(length - expected_s) <= tolerance


def write_tags(path: Path, track: Track) -> None:
    """Replace all tags with Spotify's data; keep embedded cover art."""
    try:
        old = ID3(str(path))
        art = old.getall("APIC")
    except ID3NoHeaderError:
        art = []
    tags = ID3()
    for frame in art:
        tags.add(frame)
    tags.add(TIT2(encoding=3, text=track.title))
    tags.add(TPE1(encoding=3, text=list(track.artists) or [track.first_artist]))
    tags.add(TPE2(encoding=3, text=track.album_artist))
    tags.add(TALB(encoding=3, text=track.album))
    if track.track_number:
        tags.add(TRCK(encoding=3, text=str(track.track_number)))
    if track.disc_number:
        tags.add(TPOS(encoding=3, text=str(track.disc_number)))
    if track.release_date:
        tags.add(TDRC(encoding=3, text=track.release_date[:4]))
    if track.isrc:
        tags.add(TSRC(encoding=3, text=track.isrc))
    tags.add(TXXX(encoding=3, desc="spotify_uri", text=track.uri))
    tags.save(str(path), v2_version=4)
