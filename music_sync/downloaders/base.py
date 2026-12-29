"""What a downloader is, as far as the rest of the app is concerned."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from music_sync.models import Track


@dataclass(frozen=True)
class Event:
    # from downloaders: "searching" | "waiting" (for a source) | "progress" |
    # "not_found" | "failed" | "paused" | "notice"
    # from the job itself: "done" (checked and in the library)
    kind: str
    uri: str | None = None        # set for all but paused and notice
    message: str = ""
    percent: float | None = None


class DownloaderError(Exception):
    """A downloader can't be used. The message is meant for the user."""


Accept = Callable[[Track, Path, dict], bool]
Report = Callable[[Event], None]


class Downloader(Protocol):
    id: str
    name: str

    async def test(self) -> None:
        """Try to log in. DownloaderError if that doesn't work."""

    async def run(self, songs: Sequence[Track], incoming: Path, accept: Accept, report: Report) -> None:
        """Try to get every song.

        Put files in `incoming` and call accept(song, file, source) for each. True means
        the song is done; False means the file was wrong, so try another source. Report
        songs you couldn't get as "not_found" (nobody has it) or "failed" (every source
        failed). A song you neither deliver nor report counts as not tried.

        - LibraryUnavailable, raised by accept or report, must leave this method.
        - Cancelling must stop all work this method started.
        """
