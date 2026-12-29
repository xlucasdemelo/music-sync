"""One download job: decide what's needed, hand it to the downloaders in order,
record what happened."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from music_sync.db import Database
from music_sync.downloaders.base import Downloader, DownloaderError, Event, Report
from music_sync.library import Library, LibraryUnavailable
from music_sync.models import Track
from music_sync.playlists import write_playlists

log = logging.getLogger(__name__)


@dataclass
class JobResult:
    state: str        # "done" | "stopped" | "error"
    downloaded: int
    linked: int       # songs that turned out to be a recording already in the library
    missing: int      # songs of this job that still have no file
    message: str = ""


async def run_job(db: Database, library: Library, downloaders: Sequence[Downloader], report: Report,
                  limit: int | None = None, retry: bool = False,
                  only: set[str] | None = None) -> JobResult:
    """`only`: consider just these songs."""
    library.reconcile()
    library.clear_incoming()
    before = db.counts()
    db.link_known_recordings()
    songs = [t for t in db.needed([d.id for d in downloaders], retry) if only is None or t.uri in only][:limit]
    job_id = db.start_job()
    state, message = "error", "The download stopped unexpectedly."

    def result() -> JobResult:
        now = db.counts()
        files = now["files"] - before["files"]
        return JobResult(state, downloaded=files, linked=now["with_file"] - before["with_file"] - files,
                         missing=sum(1 for t in songs if db.path_of(t.uri) is None), message=message)

    try:
        message = await _download(db, library, downloaders, report, songs, retry)
        state = "error" if message else "done"
    except LibraryUnavailable as e:
        message = str(e)
    except asyncio.CancelledError:
        state, message = "stopped", ""
        raise
    finally:
        library.clear_incoming()
        update_playlists(db, library)
        r = result()
        db.finish_job(job_id, state, {"downloaded": r.downloaded, "linked": r.linked, "missing": r.missing})
    return r


def update_playlists(db: Database, library: Library) -> None:
    try:
        library.check()
        write_playlists(library.root, db)
    except (LibraryUnavailable, OSError) as e:
        log.warning("Playlists not updated: %s", e)


async def _download(db: Database, library: Library, downloaders: Sequence[Downloader], report: Report,
                    songs: list[Track], retry: bool) -> str:
    """Returns an error message if no downloader could work at all, else ""."""
    usable = list(downloaders)
    errors: list[str] = []
    tried: set[str] = set()
    while usable and (batch := _next_batch(db, songs, tried)):
        tried.update(t.uri for t in batch)
        for d in list(usable):
            done_before = set() if retry else db.attempted_by(d.id)
            todo = [t for t in batch if t.uri not in done_before and db.path_of(t.uri) is None]
            if not todo:
                continue
            reported: set[str] = set()

            def on_event(event: Event) -> None:
                if event.kind in ("not_found", "failed"):
                    library.check()  # a missing drive must not look like a missing song
                    reported.add(event.uri)
                    if db.path_of(event.uri) is None:
                        db.record_attempt(event.uri, d.id, event.kind)
                report(event)

            def accept(track: Track, file: Path, source: dict) -> bool:
                ok = library.accept(track, file, source)
                if ok:
                    report(Event("done", track.uri))
                return ok

            try:
                await d.run(todo, library.incoming(d.id), accept, on_event)
            except LibraryUnavailable:
                raise
            except Exception as e:
                text = str(e) if isinstance(e, DownloaderError) else f"{d.name} stopped with an error: {e!r}"
                log.warning("%s: %s", d.name, text, exc_info=not isinstance(e, DownloaderError))
                errors.append(text)
                usable.remove(d)
                report(Event("notice", message=text))
                continue
            if any(t.uri not in reported and db.path_of(t.uri) is None for t in todo):
                usable.remove(d)  # it gave up partway; asking again now won't help
    return " ".join(errors) if len(errors) == len(downloaders) else ""


def _next_batch(db: Database, songs: list[Track], tried: set[str]) -> list[Track]:
    """Songs still to do, only one per recording: if it's found, the others get the same
    file; if not, the next one goes in the next batch."""
    batch, recordings = [], set()
    for t in songs:
        if t.uri in tried or db.path_of(t.uri) is not None or (t.isrc and t.isrc in recordings):
            continue
        if t.isrc:
            recordings.add(t.isrc)
        batch.append(t)
    return batch
