"""The music folder: is it safe to use, and how a downloaded file gets into it."""

from __future__ import annotations

import errno
import os
import shutil
from contextlib import contextmanager
from pathlib import Path

from music_sync.db import Database
from music_sync.files import target_relpath, verify_mp3, write_tags
from music_sync.models import Track

MARKER_FILE = ".music-sync"
MARKER_TEXT = "music-sync uses this file to recognise your music folder. Please leave it here.\n"
MIN_FREE_BYTES = 200_000_000
MEDIA_ROOTS = ("/media", "/mnt", "/run/media")  # where removable drives get mounted
DRIVE_ERRORS = (errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EROFS, errno.ENODEV)


class LibraryUnavailable(Exception):
    """The music folder can't be used right now. The message is meant for the user."""


@contextmanager
def _drive_errors():
    """Turn "disk full", "drive gone" and similar into LibraryUnavailable."""
    try:
        yield
    except OSError as e:
        if e.errno in DRIVE_ERRORS:
            raise LibraryUnavailable(f"The music folder can't be written to: {e.strerror}.") from e
        raise


def choose_folder(db: Database, folder: Path) -> Library:
    """Make `folder` the music library from now on."""
    folder = Path(folder).expanduser().resolve()
    library, known = Library(folder, db), db.all_paths()
    if known and folder.is_dir() and not any((folder / rel).is_file() for rel in known):
        raise LibraryUnavailable(f"{folder} has none of your {len(known)} downloaded files. Move your music there "
                                 "first; otherwise all of it would be downloaded again.")
    library.set_up()
    db.set_setting("library_dir", str(folder))
    return library


class Library:
    def __init__(self, root: Path, db: Database):
        self.root = Path(root)
        self.db = db

    def set_up(self) -> None:
        """Mark the folder as the music library. Refuses an empty mount point: without
        its drive, everything would be written to the system disk."""
        if not self.root.is_dir():
            raise LibraryUnavailable(f"The folder {self.root} does not exist. Is the drive plugged in?")
        path = os.path.abspath(self.root)
        media = next((r for r in MEDIA_ROOTS if path.startswith(r.rstrip("/") + "/")), None)
        if media:
            mount = path
            while not os.path.ismount(mount) and mount != os.path.dirname(mount):
                mount = os.path.dirname(mount)
            if not mount.startswith(media.rstrip("/") + "/"):
                raise LibraryUnavailable(f"The drive for {self.root} is not mounted.")
        try:
            (self.root / MARKER_FILE).write_text(MARKER_TEXT)
        except OSError as e:
            raise LibraryUnavailable(f"Can't write to {self.root}: {e.strerror}.") from e
        self.check()

    def check(self) -> None:
        if not (self.root / MARKER_FILE).is_file():
            raise LibraryUnavailable(f"{self.root} isn't available, or isn't your music folder (its "
                                     f"{MARKER_FILE} file is missing). Is the drive plugged in?")
        if not os.access(self.root, os.W_OK):
            raise LibraryUnavailable(f"Can't write to {self.root}.")
        try:
            free = shutil.disk_usage(self.root)[2]
        except OSError as e:
            raise LibraryUnavailable(f"Can't read {self.root}: {e.strerror}.") from e
        if free < MIN_FREE_BYTES:
            raise LibraryUnavailable(f"There's almost no space left on the drive with {self.root}.")

    def incoming(self, downloader_id: str) -> Path:
        with _drive_errors():
            path = self.root / ".incoming" / downloader_id
            path.mkdir(parents=True, exist_ok=True)
            return path

    def clear_incoming(self) -> None:
        """Remove unfinished downloads; they are never resumed."""
        shutil.rmtree(self.root / ".incoming", ignore_errors=True)

    def reconcile(self) -> int:
        """Forget files that were deleted, so their songs are downloaded again."""
        self.check()
        gone = [rel for rel in self.db.all_paths() if not (self.root / rel).is_file()]
        self.check()  # still there: the files really are gone, not the drive
        for rel in gone:
            self.db.forget_file(rel)
        return len(gone)

    def accept(self, track: Track, file: Path, source: dict) -> bool:
        """Check, tag and file a download. False = not the right song, try another source.
        Never awaits, so two songs can't be given the same path. Always uses up `file`."""
        file = Path(file)
        try:
            self.check()
            if self.db.path_of(track.uri):
                return True
            if not verify_mp3(file, track.duration_s):
                return False
            with _drive_errors():
                write_tags(file, track)
                rel = target_relpath(track, lambda r: (self.root / r).exists() or self.db.path_taken(r))
                dest = self.root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(file, dest)
            self.db.add_file(track.uri, rel, source)
            return True
        finally:
            try:
                file.unlink(missing_ok=True)
            except OSError:
                pass  # e.g. the drive is gone; .incoming is emptied before the next job
