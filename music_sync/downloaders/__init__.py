"""The downloaders the app knows. To add one: write a class that follows
base.Downloader and list it in REGISTRY."""

from __future__ import annotations

from collections.abc import Callable

from music_sync.db import Database
from music_sync.downloaders.base import Downloader
from music_sync.downloaders.soulseek import SoulseekDownloader
from music_sync.downloaders.youtube import YouTubeDownloader

REGISTRY: dict[str, Callable[[Database], Downloader]] = {
    "soulseek": SoulseekDownloader,
    "youtube": YouTubeDownloader,  # off until switched on in the settings
}


def enabled(db: Database) -> list[Downloader]:
    """The downloaders to use, in the user's order."""
    return [REGISTRY[i](db) for i in db.downloader_ids() if i in REGISTRY]
