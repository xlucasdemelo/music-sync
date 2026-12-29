"""Bring in a library made by soulseek-dl's library_sync.py. Only reads .library.json."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from music_sync.db import Database

RECORD_NAME = ".library.json"


def import_library(db: Database, library_dir: Path) -> dict[str, int]:
    path = Path(library_dir) / RECORD_NAME
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["tracks"]
        status = Counter(e["status"] for e in entries.values())
        files = {e["path"] for e in entries.values() if e["status"] == "done"}
    except FileNotFoundError:
        raise ValueError(f"There is no {path} to import.") from None
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"{path} can't be read as a library record.") from e
    db.import_entries(entries)
    return {"done": status["done"], "not_found": status["not_found"], "failed": status["failed"],
            "files": len(files)}
