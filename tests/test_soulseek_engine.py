import asyncio
from pathlib import Path

import pytest
from conftest import T as _T

from music_sync.downloaders.soulseek import engine as eng
from music_sync.downloaders.soulseek.engine import EngineConfig, run_engine
from music_sync.downloaders.soulseek.matching import Candidate
from music_sync.library import LibraryUnavailable

N = eng.MAX_NOT_FOUND_IN_A_ROW


def T(uri, title="Change", artist="Deftones"):
    return _T(uri, title, artist=artist)


def songs(n, word="Song"):
    return [T(f"u{i}", f"{word}{i}") for i in range(n)]


def C(name, user="u1", **kw):
    base = dict(username=user, path=f"Music\\{name}", size=1, ext="mp3", bitrate=320,
                duration=None, free_slot=True, speed=1_000_000, queue=0)
    base.update(kw)
    return Candidate(**base)


class FakeOps:
    """search(query) -> results from a dict (default: one matching candidate)."""

    def __init__(self, results=None, block=False):
        self.results, self.block = results, block
        self.searches: list[str] = []
        self.downloads: list[Candidate] = []
        self.in_flight = self.max_in_flight = 0
        self.relogins: list[int] = []  # downloads in flight at each relogin

    def connected(self):
        return True

    async def relogin(self):
        self.relogins.append(self.in_flight)

    async def search(self, query):
        self.searches.append(query)
        await asyncio.sleep(0)
        if self.results is None:
            return [C(f"{query}.mp3")]
        return list(self.results.get(query, []))

    async def download(self, c, on_progress):
        self.downloads.append(c)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.block:
                await asyncio.Event().wait()
            on_progress(50.0)
            await asyncio.sleep(0.01)
            return Path(f"{c.username}.mp3")
        finally:
            self.in_flight -= 1


class Sink:
    """The job's side: which files were accepted, and what was reported."""

    def __init__(self, reject=()):
        self.reject = reject  # usernames whose files are wrong
        self.got: dict[str, dict] = {}
        self.events = []

    def accept(self, track, file, source):
        if source["user"] in self.reject:
            return False
        self.got[track.uri] = source
        return True

    def report(self, event):
        self.events.append(event)

    def final(self) -> dict[str, str]:
        """Last reported status of each song that wasn't downloaded."""
        return {e.uri: e.kind for e in self.events
                if e.kind in ("failed", "not_found") and e.uri not in self.got}

    def of(self, kind):
        return [e for e in self.events if e.kind == kind]


async def run(tracks, ops, sink=None, **cfg):
    sink = sink or Sink()
    await asyncio.wait_for(run_engine(tracks, ops, EngineConfig(**cfg), sink.accept, sink.report), timeout=20)
    return sink


async def test_downloads_and_passes_the_source():
    ops = FakeOps()
    sink = await run([T("u1")], ops)
    assert sink.got == {"u1": {"user": "u1", "remote_path": ops.downloads[0].path, "bitrate": 320}}
    assert sink.final() == {}


async def test_rejected_file_tries_next_source():
    ops = FakeOps({"Deftones Change": [C("Deftones - Change.mp3", "short"), C("Deftones - Change.mp3", "good", queue=5)]})
    sink = await run([T("u1")], ops, Sink(reject=["short"]))
    assert [c.username for c in ops.downloads] == ["short", "good"]
    assert sink.got["u1"]["user"] == "good"


async def test_not_found_and_failed_reported():
    ops = FakeOps({"Deftones Change": [C("Deftones - Change.mp3", "x")]})
    sink = await run([T("nf", "Nothing"), T("bad", "Change")], ops, Sink(reject=["x"]))
    assert sink.final() == {"nf": "not_found", "bad": "failed"}


async def test_fallback_query_used():
    ops = FakeOps({"The Today": [C("The Smashing Pumpkins - Today.mp3")]})
    sink = await run([T("u1", "Today", "The Smashing Pumpkins")], ops)
    assert ops.searches[:2] == ["The Smashing Pumpkins Today", "The Today"] and "u1" in sink.got


async def test_wildcard_search_when_the_artist_is_filtered():
    ops = FakeOps({"*eftones Drive": [C("Other Band - Drive.mp3", "other"),
                                      C("Deftones\\Around the Fur\\Deftones - Drive.mp3", "good", queue=5)]})
    await run([T("u1", "Drive")], ops)
    assert ops.searches == ["Deftones Drive", "*eftones Drive"]
    assert [c.username for c in ops.downloads] == ["good"]  # the artist must be in the path


async def test_wildcard_results_without_the_artist_are_rejected():
    ops = FakeOps({"*eftones Drive": [C("Leftones - Drive.mp3")]})
    sink = await run([T("u1", "Drive")], ops, extra_rounds=0)
    assert sink.final() == {"u1": "not_found"} and ops.downloads == []


async def test_another_song_from_a_release_with_the_same_name_is_not_taken():
    ops = FakeOps({"Yanamaste Evil": [C("Yanamaste - Evil\\06 - Ohohoi.mp3", "wrong"),
                                      C("Yanamaste - Evil\\01 - Evil.mp3", "right", queue=9)]})
    sink = await run([T("u1", "Evil", "Yanamaste")], ops)
    assert [c.username for c in ops.downloads] == ["right"] and sink.got["u1"]["user"] == "right"


async def test_concurrency_cap():
    ops = FakeOps()
    sink = await run(songs(6), ops, workers=2)
    assert len(sink.got) == 6 and ops.max_in_flight <= 2


async def test_progress_events_carry_uri_and_percent():
    sink = await run([T("u1")], FakeOps())
    assert [(e.uri, e.percent) for e in sink.of("progress")] == [("u1", 50.0)]


# ---- lost connections and dead searches --------------------------------------

class FlakyOps(FakeOps):
    """Disconnected for the first `down_for` connected() checks; searches are empty meanwhile."""

    def __init__(self, *a, down_for=0, **k):
        super().__init__(*a, **k)
        self.down_for = down_for

    def connected(self):
        if self.down_for > 0:
            self.down_for -= 1
            return False
        return True

    async def search(self, query):
        if self.down_for > 0:
            self.searches.append(query)
            return []
        return await super().search(query)


async def test_disconnect_waits_instead_of_reporting_not_found(monkeypatch):
    monkeypatch.setattr(eng, "RECONNECT_WAIT_S", 0.001)
    sink = await run([T("u1")], FlakyOps(down_for=3))
    assert "u1" in sink.got and sink.of("not_found") == []


async def test_empty_search_while_disconnected_is_retried(monkeypatch):
    monkeypatch.setattr(eng, "RECONNECT_WAIT_S", 0.001)
    ops = FlakyOps()
    real = ops.search

    async def drop_during_search(q):
        if not ops.searches:  # the server drops while the first search runs
            ops.down_for = 1
            ops.searches.append(q)
            return []
        return await real(q)
    ops.search = drop_during_search
    sink = await run([T("u1")], ops)
    assert "u1" in sink.got and sink.of("not_found") == []


class BlockedOps(FakeOps):
    """Search returns nothing for the first `blocked` searches, then works.
    With fixed_by_relogin, a relogin ends the block (a stale connection)."""

    def __init__(self, *a, blocked=0, fixed_by_relogin=False, **kw):
        super().__init__(*a, **kw)
        self.blocked, self.fixed_by_relogin = blocked, fixed_by_relogin

    async def relogin(self):
        await super().relogin()
        if self.fixed_by_relogin:
            self.blocked = 0

    async def search(self, query):
        if self.blocked > 0:
            self.blocked -= 1
            self.searches.append(query)
            return []
        return await super().search(query)


async def test_blocked_search_pauses_then_retries_the_same_songs():
    # a round is 2 searches per song plus the "does search work?" test; the relogin round fails too
    sink = await run(songs(N + 5), BlockedOps(blocked=2 * (2 * N + 1)), block_pause_s=0)
    assert len(sink.got) == N + 5 and sink.of("not_found") == []
    assert len(sink.of("paused")) == 1


async def test_dead_search_reports_no_song_as_not_found():
    ops = FakeOps(results={})
    sink = await run(songs(40, "Missing"), ops, block_pause_s=0, max_pauses=2)
    assert ops.searches.count("Deftones Missing0") == 4  # first try, after relogin, after 2 pauses
    assert sink.final() == {}  # so the next job tries them again
    assert len(ops.relogins) == 3 and len(sink.of("paused")) == 2


async def test_stale_connection_is_fixed_by_relogin_without_pausing():
    ops = BlockedOps(blocked=10_000, fixed_by_relogin=True)
    sink = await run(songs(N + 5), ops, block_pause_s=3600)
    assert len(sink.got) == N + 5 and len(ops.relogins) == 1


def goes_stale_after(ops, first_query):
    real, stale = ops.search, False

    async def search(q):
        nonlocal stale
        if q != first_query and not stale:
            stale = True
            ops.blocked = 10_000
        await asyncio.sleep(0)  # let the download start
        return await real(q)
    ops.search = search


async def test_relogin_waits_for_downloads_in_flight():
    ops = BlockedOps(fixed_by_relogin=True)
    goes_stale_after(ops, "Deftones First")
    real = ops.download

    async def slow(c, on_progress):
        ops.in_flight += 1
        await asyncio.sleep(0.2)
        ops.in_flight -= 1
        return await real(c, on_progress)
    ops.download = slow
    sink = await run([T("first", "First")] + songs(N), ops, block_pause_s=0)
    assert ops.relogins == [0]  # "First" finished before logging out
    assert len(sink.got) == N + 1


async def test_relogin_does_not_wait_forever_for_a_stuck_download(monkeypatch):
    monkeypatch.setattr(eng, "RELOGIN_DOWNLOAD_WAIT_S", 0.05)
    ops = BlockedOps(fixed_by_relogin=True)
    goes_stale_after(ops, "Deftones Stuck")
    real = ops.download

    async def download(c, on_progress):
        if "Stuck" in c.path:
            await asyncio.Event().wait()
        return await real(c, on_progress)
    ops.download = download
    task = asyncio.create_task(run([T("stuck", "Stuck")] + songs(N), ops, block_pause_s=0))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if ops.relogins:
            break
    assert ops.relogins, "waited forever for the stuck download"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_long_run_of_missing_songs_is_skipped_when_search_works():
    tracks = [T("ok", "Change")] + songs(N + 5, "Missing") + [T("ok2", "Digital")]
    ops = FakeOps({"Deftones Change": [C("Deftones - Change.mp3")], "Deftones Digital": [C("Deftones - Digital.mp3")]})
    sink = await run(tracks, ops, block_pause_s=3600, extra_rounds=0)
    assert ops.relogins == [] and set(sink.got) == {"ok", "ok2"}
    assert sink.final() == {f"u{i}": "not_found" for i in range(N + 5)}


# ---- retry rounds and errors -------------------------------------------------

async def test_retry_round_gets_songs_that_failed_first_time():
    ops, calls = FakeOps(), 0
    real = ops.download

    async def download(c, on_progress):
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real(c, on_progress)
    ops.download = download
    sink = await run([T("u1")], ops, extra_rounds=1)
    assert "u1" in sink.got


async def test_retry_rounds_stop_when_nothing_new_is_found():
    ops = FakeOps(results={})
    await run([T("u1", "Gone")], ops, extra_rounds=5)
    assert ops.searches.count("Deftones Gone") == 2


async def test_error_in_download_is_noted_and_next_source_used():
    ops = FakeOps({"Deftones Change": [C("Deftones - Change.mp3", "boom"), C("Deftones - Change.mp3", "good", queue=5)]})
    real = ops.download

    async def download(c, on_progress):
        if c.username == "boom":
            raise RuntimeError("InvalidStateTransition")
        return await real(c, on_progress)
    ops.download = download
    sink = await run([T("u1")], ops)
    assert sink.got["u1"]["user"] == "good"
    assert any("InvalidStateTransition" in e.message for e in sink.of("notice"))


async def test_error_in_search_does_not_end_run():
    ops = FakeOps()
    real = ops.search

    async def search(q):
        if "Bad" in q:
            raise RuntimeError("search exploded")
        return await real(q)
    ops.search = search
    sink = await run([T("bad", "Bad"), T("ok")], ops)
    assert set(sink.got) == {"ok"} and sink.final() == {}  # "bad" wasn't really tried


async def test_library_unavailable_stops_the_engine():
    ops = FakeOps()
    sink = Sink()

    def accept(*a):
        raise LibraryUnavailable("drive gone")
    sink.accept = accept
    with pytest.raises(LibraryUnavailable):
        await run(songs(50), ops, sink)
    assert sink.of("failed") == [] and ops.in_flight == 0
    assert len(ops.searches) < 50  # stopped early


async def test_library_unavailable_from_report_stops_the_engine():
    sink = Sink(reject=["u1"])

    def report(event):
        if event.kind == "failed":
            raise LibraryUnavailable("drive gone")
    sink.report = report
    with pytest.raises(LibraryUnavailable):
        await run(songs(50), FakeOps(), sink)


async def test_cancel_stops_downloads_in_flight():
    ops = FakeOps(block=True)
    task = asyncio.create_task(run(songs(3), ops))
    while ops.in_flight < 3:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ops.in_flight == 0
