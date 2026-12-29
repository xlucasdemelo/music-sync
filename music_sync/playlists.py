"""One .m3u8 file per Spotify playlist (plus Liked Songs) in <library>/Playlists.

Paths inside are relative, so the drive can be mounted anywhere; Navidrome imports
these files. Only files carrying one of our markers are ever replaced or removed.
"""

from __future__ import annotations

import os
from pathlib import Path

from music_sync.db import Database
from music_sync.files import safe_name

MARKER = "# generated-by: music-sync"
OLD_MARKER = "# generated-by: library_sync"  # soulseek-dl's playlists, which ours replace


def _is_generated(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8", errors="ignore") as f:
            f.readline()
            return f.readline().strip() in (MARKER, OLD_MARKER)
    except OSError:
        return False


def write_playlists(root: Path, db: Database) -> list[tuple[str, int, int]]:
    """Returns (name, songs available, songs in total) per playlist written."""
    if db.get_setting("last_check") is None:
        return []  # nothing known about Spotify yet: don't clear out existing playlists
    out_dir = Path(root) / "Playlists"
    out_dir.mkdir(parents=True, exist_ok=True)
    existing = list(out_dir.glob("*.m3u8"))
    used = {p.name.lower() for p in existing if not _is_generated(p)}  # the user's own files
    written: set[str] = set()
    result = []

    for c in db.collections():
        if c.kind == "album" or not (c.selected or c.have):
            continue
        base = safe_name(c.name)
        fname, n = f"{base}.m3u8", 2
        while fname.lower() in used:
            fname, n = f"{base} ({n}).m3u8", n + 1
        used.add(fname.lower())

        songs = db.collection_songs(c.id)
        entries = []
        for t, rel in songs:
            if rel:
                secs = t.duration_s if t.duration_s else -1
                entries += [f"#EXTINF:{secs},{t.first_artist} - {t.title}", f"../{rel}"]
        available = len(entries) // 2
        header = ["#EXTM3U", MARKER, f"# {available} of {len(songs)} songs available"]
        title = " ".join(c.name.split())
        if title != Path(fname).stem:  # the real name, when the file name can't hold it
            header.append(f"#PLAYLIST:{title}")
        path = out_dir / fname
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("\n".join([*header, *entries]) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        written.add(fname)
        result.append((c.name, available, len(songs)))

    for old in existing:
        if old.name not in written and _is_generated(old):
            old.unlink()
    return result
