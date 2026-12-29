"""Which Soulseek search results fit a song, and what to search for."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from music_sync.models import Track

BAD_WORDS = ("live", "remix", "karaoke", "instrumental", "cover", "acapella", "8d", "nightcore")
MAX_LENGTH_DIFFERENCE_S = 5


@dataclass
class Candidate:
    username: str
    path: str
    size: int
    ext: str
    bitrate: int | None
    duration: int | None
    free_slot: bool
    speed: int
    queue: int
    score: float = 0.0

    @property
    def basename(self) -> str:
        return re.split(r"[\\/]", self.path)[-1]


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _words(text: str) -> list[str]:
    text = re.sub(r"['’`´]", "", text)
    return normalize(re.sub(r"[\u2010-\u2015]", "-", text)).split()  # all kinds of hyphens and dashes


def title_in_file_name(title: str, path: str) -> bool:
    """The song's own file name must hold the title. The folder isn't enough: every
    song of a release called "Evil" has that word in its path."""
    wanted, name = _words(title), _words(re.split(r"[\\/]", path)[-1].rsplit(".", 1)[0])
    wanted = [w for w in wanted if w not in ("the", "a", "an")] or wanted  # often left out
    if set(wanted) <= set(name):
        return True
    joined = "".join(wanted)  # "Don_t Look Back", "Good Bye" / "Goodbye"
    return len(joined) >= 6 and joined in "".join(name)


def _score(c: Candidate, terms: list[str], in_title: set[str], min_bitrate: int, want_duration_s: int | None,
           exempt: frozenset[str]) -> float | None:
    """Higher is better. None = unsuitable."""
    name = normalize(c.path)
    # the artist must appear somewhere in the path; folder names count
    if not all(t in name for t in terms if t not in in_title):
        return None
    if c.ext != "mp3" or (c.bitrate or 0) < min_bitrate:
        return None
    if want_duration_s and c.duration and abs(c.duration - want_duration_s) > MAX_LENGTH_DIFFERENCE_S:
        return None  # another version (live, extended, radio edit...)
    s = 100.0 if c.free_slot else 0.0
    s -= min(c.queue, 50) * 2
    s += min(c.speed / 1_000_000, 10) * 5   # up to +50 for >= 10 MB/s
    s += min((c.bitrate or 0) / 10, 32)     # 320k -> +32
    s -= sum(15 for w in BAD_WORDS if w in name.split() and w not in terms and w not in exempt)
    if want_duration_s and c.duration:
        s += 10
    return s


def rank(cands: list[Candidate], query: str, min_bitrate: int, want_duration_s: int | None = None,
         exempt: frozenset[str] = frozenset(), title: str = "") -> list[Candidate]:
    """Suitable results, best first, the same file from the same user once."""
    terms = normalize(query).split()
    in_title = set(normalize(title).split())  # checked against the file name instead
    ranked = []
    for c in cands:
        if not title_in_file_name(title, c.path):
            continue
        score = _score(c, terms, in_title, min_bitrate, want_duration_s, exempt)
        if score is not None:
            c.score = score
            ranked.append(c)
    ranked.sort(key=lambda c: c.score, reverse=True)
    unique: dict[tuple[str, str], Candidate] = {}
    for c in ranked:
        unique.setdefault((c.username, c.basename.lower()), c)
    return list(unique.values())


def simplify_title(title: str) -> str:
    """'Song (feat. X) - 2011 Remaster' -> 'Song' : better search hit rate."""
    title = re.sub(r"\s*[\(\[].*?[\)\]]", "", title)
    title = re.split(r"\s+-\s+", title)[0]
    return title.strip() or title


def queries_for(track: Track) -> list[tuple[str, str]]:
    """(what to search for, words every result path must contain), best first.
    The last one masks the artist ("*eftones Drive"): the Soulseek server drops
    searches for some artists (e.g. "Deftones"), but a wildcard gets through
    and results must still contain the real artist name."""
    title = simplify_title(track.title)
    first = f"{track.first_artist} {title}".strip()
    words = track.first_artist.split()
    short = f"{words[0]} {title}".strip() if words else title
    masked = " ".join("*" + w[1:] if len(w) >= 3 else w for w in words)
    wild = f"{masked} {title}".strip()
    pairs = [(first, first)]
    for q in (short, wild):
        if q not in (p[0] for p in pairs):
            pairs.append((q, first if q == wild else q))
    return pairs
