"""Which YouTube videos are the song itself, and not a live version, a cover or something else."""

from __future__ import annotations

import re
import unicodedata

from music_sync.downloaders.soulseek.matching import simplify_title
from music_sync.models import Track

MAX_LENGTH_DIFFERENCE_S = 3
# word in a title -> which kind of version it means
VERSIONS = {"live": "live", "vivo": "live", "acoustic": "acoustic", "acustico": "acoustic", "acustica": "acoustic",
            "remix": "remix", "karaoke": "karaoke", "instrumental": "instrumental", "cover": "cover",
            "nightcore": "nightcore", "slowed": "slowed", "sped": "sped", "reverb": "reverb", "8d": "8d",
            "demo": "demo", "reaction": "reaction", "tutorial": "tutorial", "lesson": "tutorial", "mashup": "mashup"}


def words(text: str) -> list[str]:
    """Lower-case words without accents. Keeps other alphabets."""
    text = unicodedata.normalize("NFKD", re.sub(r"['’`´]", "", text or ""))
    return re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c)).casefold())


def _versions(text: str) -> set[str]:
    return {VERSIONS[w] for w in words(text) if w in VERSIONS}


def _score(video: dict, track: Track) -> float | None:
    """Higher is better. None = not this song."""
    title, channel, length = video.get("title") or "", video.get("channel") or "", video.get("duration")
    if not length or (track.duration_s and abs(length - track.duration_s) > MAX_LENGTH_DIFFERENCE_S):
        return None

    official_audio = channel.endswith(" - Topic")  # made by YouTube from what the label delivers
    channel_words, title_words = set(words(channel.removesuffix(" - Topic"))), words(title)
    artists = [set(words(a)) for a in track.artists or (track.first_artist,)]
    by_artist = any(a and a <= channel_words for a in artists)
    if not by_artist and (official_audio or not any(a and a <= set(title_words) for a in artists)):
        return None

    cut_off = title.endswith(("...", "…"))
    if cut_off:  # everything that's left must be in our title, and it must be enough to go by
        ours = set(words(track.title)).union(*artists)
        if len(title_words) < 5 or not set(title_words[:-1]) <= ours:
            return None
    else:
        wanted = set(words(simplify_title(track.title))) or set(words(track.title))
        if not wanted or not wanted <= set(title_words):
            return None

    ours, theirs = _versions(track.title), _versions(title)
    if theirs - ours or (ours - theirs and not cut_off):
        return None

    score = 100.0 * official_audio + 50.0 * by_artist
    if track.duration_s:
        score -= 5 * abs(length - track.duration_s)
    return score


def rank(videos: list[dict], track: Track) -> list[dict]:
    """The videos that are this song, best first."""
    scored = [(s, v) for v in videos if (s := _score(v, track)) is not None]
    return [v for _, v in sorted(scored, key=lambda x: x[0], reverse=True)]


def queries_for(track: Track) -> list[str]:
    first = f"{track.first_artist} {track.title}"
    everyone = f"{' '.join(track.artists[:3])} {simplify_title(track.title)}"
    return list(dict.fromkeys([first, everyone]))
