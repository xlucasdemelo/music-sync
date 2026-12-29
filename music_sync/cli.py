"""The music-sync command."""

from __future__ import annotations

import argparse
import asyncio
import csv
import fcntl
import getpass
import logging
import os
import signal
import sys
from contextlib import contextmanager
from pathlib import Path

from music_sync import navidrome
from music_sync.db import AccountMismatch, Database
from music_sync.downloaders import enabled
from music_sync.downloaders.base import DownloaderError, Event
from music_sync.importer import import_library
from music_sync.job import JobResult, run_job, update_playlists
from music_sync.library import Library, LibraryUnavailable, choose_folder
from music_sync.spotify import REDIRECT_URI, SpotifyError, check, make_client

log = logging.getLogger("music_sync")


class UserError(Exception):
    """Something the user can fix. Printed as one line."""


def data_dir() -> Path:
    path = Path(os.environ.get("MUSIC_SYNC_DATA") or "~/.local/share/music-sync").expanduser()
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)  # holds logins
    return path


@contextmanager
def only_one_running():
    with open(data_dir() / "lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UserError("music-sync is already running.") from None
        yield


def _library(db: Database) -> Library:
    folder = db.get_setting("library_dir")
    if not folder:
        raise UserError("No music folder yet. Run `music-sync setup --library FOLDER` first.")
    return Library(Path(folder), db)


def _spotify(db: Database):
    client_id = db.get_setting("spotify_client_id")
    if not client_id:
        raise UserError("No Spotify app yet. Run `music-sync setup --client-id ID` first.")
    return make_client(client_id, data_dir() / "spotify-token")


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def cmd_setup(db: Database, args) -> None:
    if args.library:
        known = db.all_paths()
        folder = choose_folder(db, args.library).root
        print(f"Music folder: {folder}")
        if (folder / ".library.json").exists() and not known:
            print("It has a library made by soulseek-dl. Run `music-sync import` to bring it in.")
    if args.client_id:
        db.set_setting("spotify_client_id", args.client_id)
        print(f"Spotify app saved. Its Redirect URIs must include exactly: {REDIRECT_URI}")
    if args.soulseek_user:
        password = getpass.getpass(f"Soulseek password for {args.soulseek_user}: ")
        db.set_setting("soulseek_username", args.soulseek_user)
        db.set_setting("soulseek_password", password)
        print("Soulseek account saved.")
    if not (args.library or args.client_id or args.soulseek_user):
        raise UserError("Nothing to set. See `music-sync setup --help`.")


def cmd_login(db: Database, args) -> None:
    (data_dir() / "spotify-token").unlink(missing_ok=True)
    client = _spotify(db)
    print(f"Opening Spotify in your browser. Your Spotify app's Redirect URIs must include: {REDIRECT_URI}")
    try:
        me = client.current_user()
    except Exception as e:
        log.warning("Spotify login failed", exc_info=True)
        raise SpotifyError("The Spotify login didn't work. Check the Client ID and the Redirect URI, and that "
                           "the app's owner has Premium.") from e
    print(f"Signed in as {me.get('display_name') or me['id']}.")


def cmd_import(db: Database, args) -> None:
    library = _library(db)
    library.check()
    try:
        n = import_library(db, library.root)
    except ValueError as e:
        raise UserError(str(e)) from e
    print(f"Imported {n['done']} songs ({n['files']} files), {n['not_found']} not found, {n['failed']} failed.")


def cmd_check(db: Database, args) -> None:
    result = check(_spotify(db), db, lambda message: print(message, flush=True))
    if db.get_setting("library_dir"):
        update_playlists(db, _library(db))
    print(f"\n{result.added_songs} songs added, {result.removed_songs} removed since the last check.")
    for label, names in (("New", result.new_collections), ("Gone", result.removed_collections)):
        if names:
            more = f" and {len(names) - 10} more" if len(names) > 10 else ""
            print(f"{label}: {', '.join(names[:10])}{more}")
    for w in result.warnings:
        print(f"! {w}")
    print(f"{len(db.needed(db.downloader_ids()))} songs ready to download.")


def cmd_list(db: Database, args) -> None:
    for c in db.collections():
        tick = "[x]" if c.selected else "[ ]"
        extra = "".join(f", {n} {word}" for n, word in ((c.new, "new"), (c.missing, "missing")) if n)
        print(f"{tick} {c.name}  ({c.have} of {c.total}{extra})  {c.id}")


def cmd_select(db: Database, args) -> None:
    known = {c.id for c in db.collections()}
    unknown = [i for i in args.ids if i not in known]
    if unknown:
        raise UserError(f"No such playlist or album: {', '.join(unknown)}. See `music-sync list`.")
    for i in args.ids:
        db.set_selected(i, args.command == "select")


def cmd_web(db: Database, args) -> None:
    from music_sync.web.server import serve
    serve(db, data_dir(), open_browser=not args.no_browser)


async def _run_job(db: Database, library: Library, args) -> JobResult:
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    titles = {t.uri: f"{t.first_artist} - {t.title}" for t in db.needed(db.downloader_ids(), args.retry)}

    def show(e: Event) -> None:
        if e.kind in ("searching", "waiting", "progress"):
            return
        if e.kind == "done":
            print(f"+ {titles.get(e.uri, e.uri)}", flush=True)
            return
        text = f"{titles.get(e.uri, e.uri)}: {e.kind.replace('_', ' ')}" if e.uri else e.message
        log.info("%s", text)
        print(f"  {text}", flush=True)
    return await run_job(db, library, enabled(db), show, limit=args.limit, retry=args.retry)


def cmd_download(db: Database, args) -> None:
    library = _library(db)
    if db.get_setting("last_check") is None:
        raise UserError("Nothing is known about your Spotify library yet. Run `music-sync check` first.")
    try:
        r = asyncio.run(_run_job(db, library, args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        raise UserError("Stopped. Finished songs are kept; run it again to continue.") from None
    summary = f"{r.downloaded} downloaded, {r.linked} already in the library, {r.missing} missing."
    log.info("%s: %s %s", r.state, summary, r.message)
    print(f"\n{summary}")
    if r.state == "error":
        raise UserError(r.message)


def cmd_navidrome(db: Database, args) -> None:
    print(navidrome.update(db, _library(db), lambda message: message and print(message, flush=True), again=True))


def cmd_missing(db: Database, args) -> None:
    songs = db.missing(db.downloader_ids())
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["status", "artist", "title", "album", "spotify_uri"])
            for m in songs:
                status = "failed" if "failed" in m.attempts.values() else "not_found"
                w.writerow([status, m.track.first_artist, m.track.title, m.track.album, m.track.uri])
        print(f"{len(songs)} missing songs saved to {args.csv}")
        return
    for m in songs:
        tried = ", ".join(f"{d}: {s.replace('_', ' ')}" for d, s in m.attempts.items())
        print(f"{m.track.first_artist} - {m.track.title}  ({tried})")
    print(f"{len(songs)} missing songs.")


def cmd_status(db: Database, args) -> None:
    ids, n = db.downloader_ids(), db.counts()
    print(f"Music folder:      {db.get_setting('library_dir') or 'not set'}")
    print(f"Last check:        {db.get_setting('last_check') or 'never'}")
    print(f"In your library:   {n['with_file']} songs ({n['files']} files)")
    print(f"Ready to download: {len(db.needed(ids))}")
    print(f"Missing:           {len(db.missing(ids))}")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="music-sync",
                                description="Keep a local music library in step with your Spotify library.")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, run, help, lock=True):
        s = sub.add_parser(name, help=help, description=help)
        s.set_defaults(run=run, lock=lock)
        return s

    add("web", cmd_web, "Open music-sync in your browser. Ctrl+C stops it.").add_argument(
        "--no-browser", action="store_true", help="only start it")
    s = add("setup", cmd_setup, "Set the music folder, Spotify app and Soulseek account.")
    s.add_argument("--library", metavar="FOLDER", help="where your music goes")
    s.add_argument("--client-id", metavar="ID", help="Client ID of your Spotify app")
    s.add_argument("--soulseek-user", metavar="NAME", help="asks for the password")
    add("login", cmd_login, "Sign in to Spotify.")
    add("import", cmd_import, "Bring in a library made by soulseek-dl.")
    add("check", cmd_check, "See what changed on Spotify.")
    add("list", cmd_list, "Show playlists and albums.", lock=False)
    for name, help in (("select", "Download these playlists or albums."), ("unselect", "Don't download these.")):
        add(name, cmd_select, help).add_argument("ids", nargs="+", metavar="ID", help="see `music-sync list`")
    add("navidrome", cmd_navidrome, "Update Navidrome's favourites and covers. Set it up in the web page first.")
    s = add("download", cmd_download, "Download what's needed. Ctrl+C stops it cleanly.")
    s.add_argument("--limit", type=int, metavar="N", help="at most N songs")
    s.add_argument("--retry", action="store_true", help="also try missing songs again")
    add("missing", cmd_missing, "Show songs that couldn't be found.", lock=False).add_argument(
        "--csv", metavar="FILE", help="save the list instead")
    add("status", cmd_status, "Show totals.", lock=False)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    folder = data_dir()
    handler = logging.FileHandler(folder / "music-sync.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
    logging.getLogger("aioslsk").addHandler(logging.NullHandler())  # chatty about every unreachable user
    try:
        if args.lock:
            with only_one_running():
                args.run(Database(folder / "music-sync.db"), args)
        else:
            args.run(Database(folder / "music-sync.db"), args)
        return 0
    except (UserError, SpotifyError, DownloaderError, LibraryUnavailable, AccountMismatch,
            navidrome.NavidromeError) as e:
        log.info("%s: %s", args.command, e)
        print(e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 1
    finally:
        log.removeHandler(handler)
        handler.close()


if __name__ == "__main__":
    sys.exit(main())
