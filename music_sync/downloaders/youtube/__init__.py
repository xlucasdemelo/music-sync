"""Download songs from YouTube, with yt-dlp."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Sequence
from pathlib import Path

from music_sync.db import Database
from music_sync.downloaders.base import Accept, DownloaderError, Event, Report
from music_sync.downloaders.youtube.client import VideoError, YouTube, explain
from music_sync.downloaders.youtube.matching import queries_for, rank
from music_sync.models import Track

__all__ = ["DownloaderError", "VideoError", "YouTubeDownloader", "explain"]
log = logging.getLogger(__name__)

WAIT_S = 2.0         # between songs, so YouTube isn't flooded
MAX_VIDEOS = 3       # per song


class YouTubeDownloader:
    id = "youtube"
    name = "YouTube"

    def __init__(self, db: Database, client=None, wait_s: float = WAIT_S):
        self.client, self.wait_s = client, wait_s

    async def test(self) -> None:
        if not await self._thread(YouTube().search, "Kevin MacLeod Monkeys Spinning Monkeys"):
            raise DownloaderError("YouTube answered, but its search found nothing.")

    async def run(self, songs: Sequence[Track], incoming: Path, accept: Accept, report: Report) -> None:
        self.client = self.client or YouTube()
        for i, track in enumerate(songs):
            if i:
                await asyncio.sleep(self.wait_s)
            report(Event("searching", track.uri))
            outcome = await self._one(track, incoming, accept, report)
            if outcome:
                report(Event(outcome, track.uri))

    async def _one(self, track: Track, incoming: Path, accept: Accept, report: Report) -> str | None:
        """None = it's in the library."""
        for query in queries_for(track):
            videos = rank(await self._thread(self.client.search, query), track)
            if videos:
                break
        else:
            return "not_found"
        loop, stop = asyncio.get_running_loop(), threading.Event()

        def progress(percent: float) -> None:  # called from the thread
            loop.call_soon_threadsafe(report, Event("progress", track.uri, percent=percent))
        for v in videos[:MAX_VIDEOS]:
            try:
                file = await self._thread(self.client.download, v["id"], incoming, progress, stop.is_set, stop=stop)
            except VideoError as e:
                log.info("YouTube %s: %s", v["id"], e)
                continue
            if accept(track, file, {"downloader": self.id, "url": f"https://www.youtube.com/watch?v={v['id']}",
                                    "title": v["title"], "channel": v["channel"]}):
                return None
        return "failed"

    @staticmethod
    async def _thread(work, *args, stop: threading.Event | None = None):
        """Run blocking work. A thread can't be cancelled, so ask it to stop and wait for it:
        nothing may still be writing files when this returns."""
        task = asyncio.ensure_future(asyncio.to_thread(work, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if stop:
                stop.set()
            await asyncio.wait({task})
            if not task.cancelled():
                task.exception()  # seen; the cancellation is what counts
            raise
