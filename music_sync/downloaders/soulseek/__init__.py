"""Download songs from Soulseek."""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from pathlib import Path

from music_sync.db import Database
from music_sync.downloaders.base import Accept, Report
from music_sync.downloaders.soulseek import client as slsk
from music_sync.downloaders.soulseek.engine import EngineConfig, run_engine
from music_sync.models import Track


class SoulseekDownloader:
    id = "soulseek"
    name = "Soulseek"

    def __init__(self, db: Database):
        self.db = db

    async def test(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            client = await slsk.connect(slsk.build_settings(self.db, Path(d)))
            await slsk.stop(client)

    async def run(self, songs: Sequence[Track], incoming: Path, accept: Accept, report: Report) -> None:
        settings = slsk.build_settings(self.db, incoming)
        slsk.raise_open_file_limit()
        ops = slsk.RealOps(await slsk.connect(settings), settings)
        cfg = EngineConfig(min_bitrate=int(self.db.get_setting("soulseek_min_bitrate") or 192))
        try:
            await run_engine(songs, ops, cfg, accept, report)
        finally:
            await slsk.stop(ops.client)  # the current client, after any new logins
