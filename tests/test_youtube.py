import asyncio
import shutil
import threading

import pytest
from conftest import T

from music_sync.db import Database
from music_sync.downloaders import REGISTRY, enabled
from music_sync.downloaders import youtube as yt
from music_sync.downloaders.base import DownloaderError
from music_sync.downloaders.youtube.matching import rank


def V(title, channel="Artist", seconds=200, id=None):
    return {"id": id or title, "title": title, "channel": channel, "duration": seconds}


def fits(track, *videos):
    return [v["id"] for v in rank(list(videos), track)]


HOLE = T("h", "Hole in the Earth", artist="Deftones", dur=200_000)


def test_official_audio_first_then_the_artists_channel():
    assert fits(HOLE, V("Deftones - Hole In The Earth (lyrics)", "somebody", id="fan"),
                V("Deftones - Hole In The Earth (Official Music Video)", "Deftones", id="video"),
                V("Hole in the Earth", "Deftones - Topic", id="audio")) == ["audio", "video", "fan"]


@pytest.mark.parametrize("video", [
    V("Deftones - Hole In The Earth (Live at Conan)"), V("Deftones - Hole In The Earth (Guitar Cover)"),
    V("Deftones - Hole in the Earth (En Vivo)"), V("Deftones - Hole in the Earth slowed + reverb"),
    V("Deftones - Hole in the Earth", seconds=206), V("Deftones - Hole in the Earth", seconds=None),
    V("Hole in the Earth", "Some Other Band - Topic"), V("Deftones - Change", "Deftones - Topic")])
def test_wrong_videos_are_refused(video):
    assert fits(HOLE, video) == []


def test_a_version_in_the_title_must_be_in_the_video_too():
    live = T("l", "Hino - Ao Vivo", artist="Emicida", dur=200_000)
    assert fits(live, V("Hino", "Emicida - Topic", id="studio"), V("Hino (Ao Vivo)", "Emicida - Topic", id="live")) == ["live"]


def test_any_of_the_artists_will_do():
    t = T("k", "Knights of Bostonia", dur=200_000)
    t = type(t)(**{**t.__dict__, "artists": ("Chadwick Stokes", "State Radio")})
    assert fits(t, V("State Radio - Knights Of Bostonia", "NettwerkMusic", id="x")) == ["x"]


def test_long_titles_that_youtube_cut_off():
    t = T("m", "Die Zauberflöte, K.620 / Act 2: Eingeweihte Diener (Sarastro, Sprecher, Zweiter und Dritter Priester)",
          artist="Harry Peeters", dur=201_000)
    good = V("Die Zauberflöte, K.620 / Act 2: Eingeweihte Diener (Sarastro, Sprecher, Zweiter und Drit...", "Harry Peeters - Topic", 201, "good")
    bad = V("Die Zauberflöte, K.620 / Act 2: Tamino! Lass mich nicht im Stich! (Papageno, Sprecher,...", "Harry Peeters - Topic", 201, "bad")
    assert fits(t, good, bad) == ["good"]


def test_titles_in_other_alphabets_are_compared():
    t = T("j", "夜に駆ける", artist="YOASOBI", dur=200_000)
    assert fits(t, V("アイドル", "YOASOBI - Topic", id="other"), V("夜に駆ける", "YOASOBI - Topic", id="right")) == ["right"]


class FakeYouTube:
    def __init__(self, mp3, results=None, broken=(), search_error=None, download_error=None):
        self.mp3, self.results, self.broken = mp3, results or {}, set(broken)
        self.search_error, self.download_error = search_error, download_error
        self.downloads, self.hang, self.ended = [], None, threading.Event()

    def search(self, query):
        if self.search_error:
            raise self.search_error
        return next((v for k, v in self.results.items() if k in query), [])

    def download(self, video_id, folder, on_progress, stopped):
        self.downloads.append(video_id)
        if self.download_error:
            raise self.download_error
        if self.hang:
            self.hang.set()
            while not stopped():
                pass
            self.ended.set()
            raise yt.VideoError("stopped")
        if video_id in self.broken:
            raise yt.VideoError("gone")
        on_progress(50.0)
        return shutil.copy(self.mp3, folder / f"{video_id}.mp3")


async def run(db, songs, fake, tmp_path, accept=lambda t, f, s: True):
    events, taken = [], []

    def take(t, f, s):
        ok = accept(t, f, s)
        if ok:
            taken.append((t.uri, s))
        return ok
    d = yt.YouTubeDownloader(db, client=fake, wait_s=0)
    await d.run(songs, tmp_path, take, events.append)
    return [(e.kind, e.uri) for e in events], taken


SONG = T("a", "Alpha", dur=10_000)
GOOD = [V("Alpha", "Artist - Topic", 10, "v1"), V("Artist - Alpha", "Artist", 10, "v2")]


async def test_downloads_and_says_where_it_came_from(db, tmp_path, mp3_cache):
    events, taken = await run(db, [SONG], FakeYouTube(mp3_cache[10], {"Alpha": GOOD}), tmp_path)
    assert events == [("searching", "a"), ("progress", "a")]
    assert taken[0][0] == "a" and taken[0][1]["downloader"] == "youtube" and "v1" in taken[0][1]["url"]


async def test_next_video_when_one_is_gone_or_refused(db, tmp_path, mp3_cache):
    fake = FakeYouTube(mp3_cache[10], {"Alpha": GOOD}, broken=["v1"])
    assert (await run(db, [SONG], fake, tmp_path))[1] and fake.downloads == ["v1", "v2"]
    events, taken = await run(db, [SONG], FakeYouTube(mp3_cache[10], {"Alpha": GOOD}), tmp_path, accept=lambda *a: False)
    assert taken == [] and events[-1] == ("failed", "a")


async def test_nothing_that_fits_is_not_found(db, tmp_path, mp3_cache):
    events, _ = await run(db, [SONG], FakeYouTube(mp3_cache[10]), tmp_path)
    assert events == [("searching", "a"), ("not_found", "a")]


@pytest.mark.parametrize("where", ["search_error", "download_error"])
async def test_blocked_by_youtube_marks_no_song_as_missing(db, tmp_path, mp3_cache, where):
    fake = FakeYouTube(mp3_cache[10], {"Alpha": GOOD}, **{where: DownloaderError("YouTube is refusing")})
    events = []
    with pytest.raises(DownloaderError):
        await yt.YouTubeDownloader(db, client=fake, wait_s=0).run([SONG], tmp_path, lambda *a: True, events.append)
    assert {e.kind for e in events} <= {"searching"}


async def test_cancelling_ends_the_download(db, tmp_path, mp3_cache):
    fake = FakeYouTube(mp3_cache[10], {"Alpha": GOOD})
    fake.hang = threading.Event()
    task = asyncio.create_task(run(db, [SONG], fake, tmp_path))
    await asyncio.to_thread(fake.hang.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert fake.ended.is_set()


@pytest.mark.parametrize("text, blocked", [
    ("Sign in to confirm you’re not a bot", True), ("HTTP Error 429: Too Many Requests", True),
    ("Unable to download webpage: Temporary failure in name resolution", True),
    ("Video unavailable. This video is private", False), ("Sign in to confirm your age", False)])
def test_which_errors_mean_stop(text, blocked):
    assert isinstance(yt.explain(text), DownloaderError) == blocked


def test_off_until_switched_on(db: Database):
    db.set_setting("soulseek_username", "u")
    db.set_setting("soulseek_password", "p")
    assert "youtube" in REGISTRY and [d.id for d in enabled(db)] == ["soulseek"]
    db.use_downloader("youtube", True)
    db.use_downloader("youtube", True)
    assert [d.id for d in enabled(db)] == ["soulseek", "youtube"]
    db.use_downloader("youtube", False)
    assert db.downloader_ids() == ["soulseek"]
