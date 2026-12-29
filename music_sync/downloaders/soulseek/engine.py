"""The Soulseek search and download loop.

Searches run one at a time (the server dislikes floods); downloads run in parallel.
Soulseek is reached only through SlskOps, so this can be tested without a network.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from music_sync.downloaders.base import Accept, Event, Report
from music_sync.downloaders.soulseek.matching import Candidate, normalize, queries_for, rank, simplify_title
from music_sync.library import LibraryUnavailable
from music_sync.models import Track

RECONNECT_WAIT_S = 10.0          # first wait after a lost connection (doubles, max 30x)
RELOGIN_DOWNLOAD_WAIT_S = 300.0  # before logging in again, wait at most this long for downloads
MAX_NOT_FOUND_IN_A_ROW = 25      # then check whether search went dead
DEFAULT_CHECK_QUERY = "Daft Punk Around the World"  # always has results; used until a search worked


class SlskOps(Protocol):
    def connected(self) -> bool: ...
    async def search(self, query: str) -> list[Candidate]: ...
    async def download(self, c: Candidate, on_progress: Callable[[float], None]) -> Path | None: ...
    async def relogin(self) -> None: ...


@dataclass
class EngineConfig:
    workers: int = 4
    min_bitrate: int = 192
    tries: int = 3               # sources per song
    block_pause_s: float = 900   # pause when searches seem blocked
    max_pauses: int = 12         # give up after this many pauses in a row with nothing found
    extra_rounds: int = 2        # retry failed / not-found songs at the end


async def run_engine(songs: Sequence[Track], ops: SlskOps, cfg: EngineConfig,
                     accept: Accept, report: Report) -> None:
    engine = _Engine(ops, cfg, accept, report)
    main = asyncio.create_task(engine.run(list(songs)))
    try:
        await asyncio.wait({main, engine.fatal}, return_when=asyncio.FIRST_COMPLETED)
        if engine.fatal.done():
            raise engine.fatal.result()
        await main
    finally:
        everything = {main, *engine.active}
        for t in everything:
            t.cancel()
        await asyncio.gather(*everything, return_exceptions=True)


class _Engine:
    def __init__(self, ops: SlskOps, cfg: EngineConfig, accept: Accept, report: Report):
        self.ops, self.cfg, self.accept, self.report = ops, cfg, accept, report
        self.workers = asyncio.Semaphore(cfg.workers)
        self.active: set[asyncio.Task] = set()
        self.fatal: asyncio.Future[LibraryUnavailable] = asyncio.get_running_loop().create_future()
        self.unfinished: dict[str, Track] = {}   # reported as failed / not found so far
        self.downloaded = 0
        self.last_good_query = DEFAULT_CHECK_QUERY

    def note(self, message: str, kind: str = "notice") -> None:
        self.report(Event(kind, message=message))

    def give_up(self, track: Track, kind: str) -> None:
        self.unfinished[track.uri] = track
        self.report(Event(kind, track.uri))

    async def run(self, songs: list[Track]) -> None:
        for round_no in range(self.cfg.extra_rounds + 1):
            if round_no:
                songs = list(self.unfinished.values())
                if not songs:
                    return
                self.note(f"Trying {len(songs)} failed or not-found songs again")
            before = self.downloaded
            search_alive = await self.one_pass(songs)
            if self.active:
                await asyncio.wait(set(self.active))
            if not search_alive or (round_no and self.downloaded == before):
                return  # nothing new this round: more rounds won't help now

    # ---- connection ------------------------------------------------------

    async def wait_connected(self) -> None:
        if self.ops.connected():
            return
        self.note("Lost the connection to Soulseek; waiting for it to come back")
        delay = RECONNECT_WAIT_S
        while not self.ops.connected():
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_WAIT_S * 30)
        self.note("Connected to Soulseek again")

    async def search_works(self) -> bool:
        try:
            return bool(await self.ops.search(self.last_good_query))
        except Exception:
            return False

    async def relogin(self) -> None:
        if self.active:  # let running downloads finish on the old connection
            await asyncio.wait(set(self.active), timeout=RELOGIN_DOWNLOAD_WAIT_S)
        await self.ops.relogin()

    # ---- searching -------------------------------------------------------

    async def find(self, track: Track) -> list[Candidate]:
        exempt = frozenset(normalize(track.title).split())
        while True:
            await self.wait_connected()
            for query, match in queries_for(track):
                results = await self.ops.search(query)
                ranked = rank(results, match, self.cfg.min_bitrate, track.duration_s, exempt,
                              title=simplify_title(track.title))
                if ranked:
                    self.last_good_query = query
                    return ranked
            if self.ops.connected():
                return []  # trustworthy; otherwise search again after reconnecting

    async def one_pass(self, songs: list[Track]) -> bool:
        """Search for each song and start its download. False = search stayed dead."""
        queue = deque(songs)
        held: list[Track] = []  # current not-found streak, reported only once we know search works
        pauses, relogged = 0, False

        def flush_held() -> None:
            for t in held:
                self.give_up(t, "not_found")
            held.clear()

        while queue:
            # don't search far ahead of the downloads: results go stale
            while len(self.active) >= self.cfg.workers * 2:
                await asyncio.wait(set(self.active), return_when=asyncio.FIRST_COMPLETED)
            track = queue.popleft()
            self.report(Event("searching", track.uri))
            try:
                cands = await self.find(track)
            except Exception as e:
                self.note(f"{track.first_artist} - {track.title}: search error {e!r}; will try again next time")
                continue
            if cands:
                flush_held()  # something was found, so the songs before it really are missing
                pauses, relogged = 0, False
                self.start_download(track, cands)
                continue

            held.append(track)
            if len(held) < MAX_NOT_FOUND_IN_A_ROW:
                continue
            if await self.search_works():
                flush_held()  # they're just not shared right now
                pauses, relogged = 0, False
                continue
            if relogged and pauses >= self.cfg.max_pauses:
                self.note(f"Soulseek searches still return nothing after {pauses} pauses. Stopping; "
                          "the songs that are left stay in the list for next time.")
                return False
            if relogged:  # a fresh login didn't help: Soulseek may be limiting searches
                pauses += 1
                self.note(f"Soulseek is probably limiting searches. Trying again in "
                          f"{self.cfg.block_pause_s / 60:.0f} minutes (pause {pauses} of {self.cfg.max_pauses}).",
                          kind="paused")
                await asyncio.sleep(self.cfg.block_pause_s)
            else:
                self.note("Soulseek searches stopped returning results. Logging in again.")
            await self.relogin()
            relogged = True
            queue.extendleft(reversed(held))
            held.clear()
        flush_held()
        return True

    # ---- downloading -----------------------------------------------------

    def start_download(self, track: Track, cands: list[Candidate]) -> None:
        task = asyncio.create_task(self.fetch(track, cands))
        self.active.add(task)
        task.add_done_callback(self.download_ended)

    def download_ended(self, task: asyncio.Task) -> None:
        self.active.discard(task)
        if task.cancelled() or task.exception() is None:
            return
        error = task.exception()
        if isinstance(error, LibraryUnavailable):
            if not self.fatal.done():
                self.fatal.set_result(error)
        else:
            self.note(f"Internal error in a download: {error!r}")

    async def fetch(self, track: Track, cands: list[Candidate]) -> None:
        self.report(Event("waiting", track.uri))
        async with self.workers:
            while True:
                for c in cands[: self.cfg.tries]:
                    try:
                        if await self.try_source(track, c):
                            self.unfinished.pop(track.uri, None)
                            self.downloaded += 1
                            return
                    except LibraryUnavailable:
                        raise
                    except Exception as e:  # one bad source must not end the song or the run
                        self.note(f"{track.first_artist} - {track.title}: error with {c.username}: {e!r}")
                if self.ops.connected():
                    break
                await self.wait_connected()  # the sources failed because we were offline
            self.give_up(track, "failed")

    async def try_source(self, track: Track, c: Candidate) -> bool:
        file = await self.ops.download(
            c, lambda percent: self.report(Event("progress", track.uri, percent=percent)))
        return file is not None and self.accept(
            track, file, {"user": c.username, "remote_path": c.path, "bitrate": c.bitrate})
