import asyncio

import pytest
from conftest import T, snap, uris

from music_sync.downloaders.base import DownloaderError, Event
from music_sync.job import run_job
from music_sync.library import Library


class FakeDownloader:
    """plan: song uri -> "ok" (default) | "wrong" | "not_found" | "failed" | "silent" | "hang"."""

    def __init__(self, mp3s, id="one", plan=None, crash=None):
        self.id = self.name = id
        self.mp3s, self.plan, self.crash = mp3s, plan or {}, crash
        self.batches: list[list[str]] = []
        self.hanging = asyncio.Event()

    async def test(self):
        pass

    async def run(self, songs, incoming, accept, report):
        self.batches.append(uris(songs))
        for t in songs:
            await asyncio.sleep(0)
            what = self.plan.get(t.uri, "ok")
            if what in ("ok", "wrong", "hang"):
                f = incoming / f"{t.uri}.mp3"
                f.write_bytes(self.mp3s[3 if what == "wrong" else 10].read_bytes())
                if what == "hang":
                    self.hanging.set()
                    await asyncio.Event().wait()
                if not accept(t, f, {"user": "u"}):
                    report(Event("failed", t.uri))
            elif what in ("not_found", "failed"):
                report(Event(what, t.uri))
            elif what == "drive gone":
                (incoming.parent.parent / ".music-sync").unlink()
                report(Event("failed", t.uri))
        if self.crash:
            raise self.crash


@pytest.fixture
def lib(tmp_path, db):
    (tmp_path / "lib").mkdir()
    library = Library(tmp_path / "lib", db)
    library.set_up()
    return library


@pytest.fixture
def fake(mp3_cache):
    return lambda *a, **k: FakeDownloader(mp3_cache, *a, **k)


@pytest.fixture
def events():
    return []


async def go(db, lib, *downloaders, events=None, **kw):
    return await run_job(db, lib, downloaders, (events if events is not None else []).append, **kw)


async def test_downloads_and_writes_playlists(db, lib, fake, events):
    db.apply_snapshot(snap(liked=["a", "b"]))
    r = await go(db, lib, fake(), events=events)
    assert (r.state, r.downloaded, r.linked, r.missing) == ("done", 2, 0, 0)
    assert (lib.root / "Playlists" / "liked.m3u8").read_text().count("../Artist") == 2
    assert not (lib.root / ".incoming").exists()


async def test_second_downloader_gets_only_what_the_first_missed(db, lib, fake):
    db.apply_snapshot(snap(liked=["a", "b", "c"]))
    one, two = fake("one", {"b": "not_found", "c": "failed"}), fake("two", {"c": "not_found"})
    r = await go(db, lib, one, two)
    assert two.batches == [["b", "c"]]
    assert (r.downloaded, r.missing) == (2, 1)
    assert db.missing(["one", "two"])[0].attempts == {"one": "failed", "two": "not_found"}


async def test_newly_added_downloader_gets_old_failures_but_the_first_does_not(db, lib, fake):
    db.apply_snapshot(snap(liked=["a"]))
    db.record_attempt("a", "one", "not_found")
    one, two = fake("one"), fake("two")
    await go(db, lib, one, two)
    assert one.batches == [] and two.batches == [["a"]]


async def test_rejected_file_is_not_recorded_as_done(db, lib, fake):
    db.apply_snapshot(snap(liked=["a"], songs=[T("a", dur=60_000)]))
    r = await go(db, lib, fake(plan={"a": "wrong"}))
    assert db.path_of("a") is None and r.missing == 1


async def test_crash_moves_on_and_records_no_attempt_for_the_crashed_one(db, lib, fake, events):
    db.apply_snapshot(snap(liked=["a"]))
    one = fake("one", {"a": "silent"}, crash=RuntimeError("boom"))
    r = await go(db, lib, one, fake("two", {"a": "not_found"}), events=events)
    assert r.state == "done" and db.attempted_by("one") == set() and db.attempted_by("two") == {"a"}
    assert any("boom" in e.message for e in events)


async def test_every_downloader_failing_is_an_error(db, lib, fake):
    db.apply_snapshot(snap(liked=["a"]))
    r = await go(db, lib, fake(plan={"a": "silent"}, crash=DownloaderError("wrong password")))
    assert r.state == "error" and "wrong password" in r.message
    assert uris(db.needed(["one"])) == ["a"]


async def test_unreported_song_is_still_needed_afterwards(db, lib, fake):
    db.apply_snapshot(snap(liked=["a", "b"]))
    await go(db, lib, fake(plan={"a": "silent"}))
    assert uris(db.needed(["one"])) == ["a"]


def same_recording(db):
    db.apply_snapshot(snap(liked=["a", "b"], songs=[T("a", isrc="X"), T("b", isrc="X")]))


async def test_same_isrc_is_sent_once_and_linked(db, lib, fake):
    same_recording(db)
    one = fake()
    r = await go(db, lib, one)
    assert one.batches == [["a"]] and (r.downloaded, r.linked) == (1, 1)
    assert db.path_of("a") == db.path_of("b")


async def test_same_isrc_second_song_tried_if_first_not_found(db, lib, fake):
    same_recording(db)
    one = fake(plan={"a": "not_found"})
    r = await go(db, lib, one)
    assert one.batches == [["a"], ["b"]] and db.path_of("a") == db.path_of("b") is not None
    assert r.missing == 0


async def test_dead_downloader_is_not_asked_again(db, lib, fake):
    same_recording(db)
    one = fake(plan={"a": "silent"})
    await go(db, lib, one)
    assert one.batches == [["a"]] and uris(db.needed(["one"])) == ["a", "b"]


async def test_limit_and_retry(db, lib, fake):
    db.apply_snapshot(snap(liked=["a", "b", "c"]))
    db.record_attempt("a", "one", "not_found")
    one = fake()
    await go(db, lib, one, limit=1)
    assert one.batches == [["b"]]
    two = fake()
    await go(db, lib, two, retry=True)
    assert two.batches == [["a", "c"]]


async def test_cancel_keeps_finished_songs_and_empties_incoming(db, lib, fake):
    db.apply_snapshot(snap(liked=["a", "b"]))
    one = fake(plan={"b": "hang"})
    task = asyncio.create_task(go(db, lib, one))
    await asyncio.wait_for(one.hanging.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert db.path_of("a") and uris(db.needed(["one"])) == ["b"]
    assert not (lib.root / ".incoming").exists()
    assert (lib.root / "Playlists" / "liked.m3u8").exists()
    assert db.con.execute("SELECT state FROM jobs").fetchone()[0] == "stopped"


async def test_drive_gone_mid_job_marks_nothing_failed(db, lib, fake):
    db.apply_snapshot(snap(liked=["a", "b", "c"]))
    r = await go(db, lib, fake(plan={"b": "drive gone"}))
    assert r.state == "error" and "drive" in r.message
    assert db.path_of("a") and db.attempted_by("one") == set()
    assert uris(db.needed(["one"])) == ["b", "c"]


async def test_songs_are_announced_only_once_accepted(db, lib, fake, events):
    db.apply_snapshot(snap(liked=["a", "b"], songs=[T("b", dur=60_000)]))
    await go(db, lib, fake(plan={"b": "wrong"}), events=events)
    assert [e.uri for e in events if e.kind == "done"] == ["a"]


async def test_only_these_songs(db, lib, fake):
    db.apply_snapshot(snap(liked=["a", "b", "c"]))
    one = fake()
    await go(db, lib, one, retry=True, only={"b"})
    assert one.batches == [["b"]]
