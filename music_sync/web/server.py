"""The web server: pages, the JSON API behind them, and the one running activity."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import secrets
import shutil
import time
import webbrowser
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from spotipy.oauth2 import SpotifyOauthError

from music_sync import navidrome
from music_sync.db import AccountMismatch, Database
from music_sync.downloaders import REGISTRY, enabled
from music_sync.downloaders.base import DownloaderError, Event
from music_sync.importer import RECORD_NAME, import_library
from music_sync.job import run_job, update_playlists
from music_sync.library import MARKER_FILE, Library, LibraryUnavailable, choose_folder
from music_sync.models import Track
from music_sync.spotify import REDIRECT_URI, SpotifyError, check, make_client

log = logging.getLogger(__name__)

HOST, PORT = "127.0.0.1", 8765
STATIC = Path(__file__).parent / "static"
KEEP_NOTICES = 50
KEEP_FINISHED = 200
BITRATES = (128, 192, 256, 320)
BYTES_PER_SECOND = 40_000  # an MP3 at 320 kbit/s, the largest there is
USUAL_LENGTH_S = 240       # for the few songs without a known length


class Problem(Exception):
    """An answer the user can act on."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def token_path(data: Path) -> Path:
    return data / "spotify-token"


def signed_in_client(db: Database, data: Path):
    """A Spotify client that never tries to open a login page by itself."""
    client_id = db.get_setting("spotify_client_id")
    if not client_id or not token_path(data).exists():
        raise SpotifyError("You're not signed in to Spotify. Sign in under Settings.")
    client = make_client(client_id, token_path(data))
    auth = client.auth_manager
    try:
        token = auth.validate_token(auth.cache_handler.get_cached_token())
    except SpotifyOauthError:
        token = None
    if not token:
        raise SpotifyError("The Spotify login has expired. Sign in again under Settings.")
    return client


def song(t: Track, **extra) -> dict:
    return {"uri": t.uri, "title": t.title, "artist": ", ".join(t.artists), "album": t.album, **extra}


# --------------------------------------------------------------------------- #
# The running activity: a Spotify check or a download, one at a time
# --------------------------------------------------------------------------- #

class Stopped(Exception):
    """The user pressed Stop during work that runs in a thread."""


class Runner:
    def __init__(self, db: Database, data: Path):
        self.db, self.data = db, data
        self.task: asyncio.Task | None = None
        self.version = 0
        self.reset(None)

    def reset(self, kind: str | None) -> None:
        self.kind, self.state, self.message = kind, "running" if kind else "idle", ""
        self.total = self.done = 0
        self.failed: set[str] = set()
        self.titles: dict[str, dict] = {}
        self.current: dict[str, dict] = {}     # songs being searched for or downloaded
        self.finished: list[dict] = []         # newest last
        self.notices: list[dict] = []
        self.paused = False
        self.stopping = False
        self.in_thread = False                 # threads can't be cancelled; they notice `stopping`
        self.version += 1

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def snapshot(self) -> dict:
        return {"running": self.running, "kind": self.kind, "state": self.state, "message": self.message,
                "total": self.total, "done": self.done, "failed": len(self.failed), "paused": self.paused,
                "stopping": self.stopping, "current": list(self.current.values()),
                "finished": self.finished[-KEEP_FINISHED:][::-1], "notices": self.notices[-KEEP_NOTICES:]}

    def say(self, text: str) -> None:
        self.notices.append({"time": time.time(), "text": text})
        self.version += 1

    def start(self, kind: str, work: Coroutine) -> None:
        if self.running:
            work.close()
            raise Problem("Something is already running. Wait for it to finish, or stop it.", 409)
        self.reset(kind)
        self.task = asyncio.create_task(self._guard(work))

    async def _guard(self, work: Coroutine) -> None:
        try:
            self.state, self.message = await work
        except asyncio.CancelledError:
            self.state, self.message = "stopped", "Stopped. Finished songs are kept."
        except (SpotifyError, DownloaderError, LibraryUnavailable, AccountMismatch, navidrome.NavidromeError, Stopped) as e:
            self.state, self.message = "stopped" if isinstance(e, Stopped) else "error", str(e)
        except Exception as e:
            log.exception("%s failed", self.kind)
            self.state, self.message = "error", f"Something went wrong: {e!r}. Details are in the log."
        finally:
            self.current.clear()
            self.paused = self.stopping = False
            self.task = None
            self.version += 1

    def stop(self) -> None:
        if self.running and not self.stopping:
            self.stopping = True
            self.version += 1
            if not self.in_thread:
                self.task.cancel()

    async def shut_down(self) -> None:
        task = self.task
        self.stop()
        if task:
            await asyncio.wait({task}, timeout=40)

    # ---- the two activities ----------------------------------------------

    def library(self) -> Library:
        folder = self.db.get_setting("library_dir")
        if not folder:
            raise LibraryUnavailable("Choose a music folder under Settings first.")
        return Library(Path(folder), self.db)

    async def _in_thread(self, work, stopped: str):
        """Run work(db, say) in a thread, with its own database connection. say("") only
        looks whether to stop."""
        loop = asyncio.get_running_loop()

        def say(message: str) -> None:
            if self.stopping:
                raise Stopped(stopped)
            if message:
                loop.call_soon_threadsafe(self.say, message)

        def run():
            db = Database(self.data / "music-sync.db")
            try:
                return work(db, say)
            finally:
                db.con.close()
        self.in_thread = True
        try:
            return await asyncio.to_thread(run)
        finally:
            self.in_thread = False

    async def check(self) -> tuple[str, str]:
        first = self.db.get_setting("last_check") is None
        r = await self._in_thread(lambda db, say: check(signed_in_client(db, self.data), db, say),
                                  "Stopped. Nothing was changed.")
        if self.db.get_setting("library_dir"):
            update_playlists(self.db, self.library())
        for w in r.warnings:
            self.say(w)
        if first:
            return "done", f"Found {r.added_songs:,} songs on Spotify."
        return "done", f"{r.added_songs:,} songs added and {r.removed_songs:,} removed on Spotify since the last check."

    async def download(self, retry: bool, only: set[str] | None) -> tuple[str, str]:
        ids = self.db.downloader_ids()
        songs = [t for t in self.db.needed(ids, retry) if only is None or t.uri in only]
        self.total = len(songs)
        sources = self.db.sources()
        self.titles = {t.uri: song(t, **{"from": sources.get(t.uri, [])}) for t in songs}
        r = await run_job(self.db, self.library(), enabled(self.db), self.on_event, retry=retry, only=only)
        parts = [f"{r.downloaded} downloaded"]
        if r.linked:
            parts.append(f"{r.linked} already in your library")
        parts.append(f"{r.missing} not found")
        message = r.message or ", ".join(parts) + "."
        if r.state == "done" and self.db.get_setting("navidrome_enabled") == "1":
            self.current.clear()
            try:
                message += " " + (await self.update_navidrome())[1]
            except (navidrome.NavidromeError, LibraryUnavailable, Stopped) as e:
                message += f" Navidrome wasn't updated: {e}"
        return r.state, message

    async def update_navidrome(self, again: bool = False) -> tuple[str, str]:
        folder = self.library().root
        return "done", await self._in_thread(
            lambda db, say: navidrome.update(db, Library(folder, db), say, again=again), "Stopped.")

    def on_event(self, e: Event) -> None:
        if e.kind in ("notice", "paused"):
            self.paused = e.kind == "paused"
            log.info("%s", e.message)
            self.say(e.message)
            return
        info = self.titles.get(e.uri) or {"uri": e.uri, "title": e.uri, "artist": "", "album": ""}
        self.paused = False
        if e.kind in ("searching", "waiting", "progress"):
            self.current[e.uri] = {**info, "status": e.kind, "percent": e.percent}
            # a song that isn't found yet is only reported later, so drop earlier searches
            if e.kind == "searching":
                for uri in [u for u, c in self.current.items() if c["status"] == "searching" and u != e.uri]:
                    del self.current[uri]
        else:
            self.current.pop(e.uri, None)
            if e.kind == "done":
                self.done += 1
                self.failed.discard(e.uri)
            else:
                self.failed.add(e.uri)
            self.finished = [f for f in self.finished if f["uri"] != e.uri]
            self.finished.append({**info, "status": e.kind})
        self.version += 1


async def activity_stream(runner: Runner, every: float = 0.4) -> AsyncIterator[str]:
    sent = None
    quiet = 0.0
    while True:
        if runner.version != sent:
            sent, quiet = runner.version, 0.0
            yield f"data: {json.dumps(runner.snapshot(), ensure_ascii=False)}\n\n"
        elif quiet > 15:
            quiet = 0.0
            yield ": still here\n\n"
        await asyncio.sleep(every)
        quiet += every


# --------------------------------------------------------------------------- #
# The app
# --------------------------------------------------------------------------- #

class Selected(BaseModel):
    selected: bool


class Download(BaseModel):
    retry: bool = False
    uris: list[str] | None = None


class SettingsIn(BaseModel):
    library_dir: str | None = None
    spotify_client_id: str | None = None
    soulseek_username: str | None = None
    soulseek_password: str | None = None
    soulseek_min_bitrate: int | None = None
    youtube_enabled: bool | None = None
    navidrome_url: str | None = None
    navidrome_username: str | None = None
    navidrome_password: str | None = None
    navidrome_enabled: bool | None = None
    navidrome_complete_albums: bool | None = None


def create_app(db: Database, data: Path) -> FastAPI:
    runner = Runner(db, data)
    pending_login: dict = {}

    @asynccontextmanager
    async def lifespan(app):
        yield
        await runner.shut_down()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"{h}:{PORT}" for h in ("127.0.0.1", "localhost")}
    origins = {f"http://{h}" for h in hosts}

    @app.middleware("http")
    async def only_this_page(request: Request, call_next):
        """There is no password, so make sure only our own page can use the app."""
        if request.headers.get("host") not in hosts:
            return JSONResponse({"error": "Unknown address."}, 403)
        if request.method not in ("GET", "HEAD") and (
                request.headers.get("x-music-sync") != "1"
                or request.headers.get("origin", next(iter(origins))) not in origins):
            return JSONResponse({"error": "This request didn't come from music-sync."}, 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' https://*.scdn.co https://*.spotifycdn.com; "
            "frame-ancestors 'none'; base-uri 'none'")
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(Problem)
    async def problem(request, e: Problem):
        return JSONResponse({"error": str(e)}, e.status)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def page():
        return FileResponse(STATIC / "index.html")

    # ---- what the page shows ---------------------------------------------

    def library_state() -> dict:
        n = db.counts()
        folder, trouble, free = db.get_setting("library_dir"), None, None
        try:
            library = runner.library()
            library.check()
            free = shutil.disk_usage(library.root).free
        except (LibraryUnavailable, OSError) as e:
            trouble = str(e)
        # your music is there, only our marker isn't: the page offers to connect the folder
        connectable = bool(trouble and folder and not (Path(folder) / MARKER_FILE).exists()
                           and any((Path(folder) / rel).is_file() for rel in db.all_paths()[:20]))
        return {"dir": folder, "ok": trouble is None, "problem": trouble, "connectable": connectable, "songs": n["with_file"], "files": n["files"],
                "free_bytes": free}

    @app.get("/api/state")
    async def state():
        ids = db.downloader_ids()
        have, total = db.coverage()
        needed = db.needed(ids)
        return {
            "have": have, "total": total,
            "library": library_state(),
            "spotify": {"app": bool(db.get_setting("spotify_client_id")), "signed_in": token_path(data).exists()},
            "soulseek": {"account": bool(db.get_setting("soulseek_username") and db.get_setting("soulseek_password"))},
            "can_download": ids != ["soulseek"] or bool(
                db.get_setting("soulseek_username") and db.get_setting("soulseek_password")),
            "last_check": db.get_setting("last_check"),
            "ready": len(needed),
            "ready_bytes": round(sum(t.duration_s or USUAL_LENGTH_S for t in needed) * BYTES_PER_SECOND),
            "missing": len(db.missing(ids)), "removed": len(db.not_on_spotify()),
            "activity": runner.snapshot()}

    @app.get("/api/events")
    async def events():
        return StreamingResponse(activity_stream(runner), media_type="text/event-stream")

    @app.get("/api/collections")
    async def collections():
        return [asdict(c) for c in db.collections()]

    @app.get("/api/collections/{cid}")
    async def collection(cid: str):
        tried = db.tried()
        return [song(t, have=path is not None, tried=bool(tried.get(t.uri))) for t, path in db.collection_songs(cid)]

    @app.post("/api/collections/{cid}")
    async def select(cid: str, body: Selected):
        try:
            db.set_selected(cid, body.selected)
        except KeyError:
            raise Problem("That playlist or album isn't in your library any more.", 404) from None
        return {"ready": len(db.needed(db.downloader_ids()))}

    @app.get("/api/missing")
    async def missing():
        sources = db.sources()
        return [song(m.track, attempts=m.attempts, **{"from": sources.get(m.track.uri, [])}) for m in db.missing(db.downloader_ids())]

    @app.get("/api/missing.csv")
    async def missing_csv():
        out = io.StringIO()
        w = csv.writer(out, lineterminator="\n")
        w.writerow(["status", "artist", "title", "album", "spotify_uri"])
        for m in db.missing(db.downloader_ids()):
            status = "failed" if "failed" in m.attempts.values() else "not_found"
            w.writerow([status, m.track.first_artist, m.track.title, m.track.album, m.track.uri])
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="missing-songs.csv"'})

    @app.get("/api/removed")
    async def removed():
        return [song(t, path=path) for t, path in db.not_on_spotify()]

    # ---- doing things ----------------------------------------------------

    @app.post("/api/check")
    async def start_check():
        runner.start("check", runner.check())
        return {}

    @app.post("/api/download")
    async def start_download(body: Download):
        runner.start("download", runner.download(body.retry, set(body.uris) if body.uris is not None else None))
        return {}

    @app.post("/api/navidrome")
    async def update_navidrome():
        runner.start("navidrome", runner.update_navidrome(again=True))
        return {}

    @app.post("/api/stop")
    async def stop():
        runner.stop()
        return {}

    # ---- settings --------------------------------------------------------

    @app.get("/api/settings")
    async def settings():
        return {"library_dir": db.get_setting("library_dir") or "",
                "suggested_dir": os.environ.get("MUSIC_SYNC_LIBRARY") or "",  # set in the Docker image
                "spotify_client_id": db.get_setting("spotify_client_id") or "", "redirect_uri": REDIRECT_URI,
                "soulseek_username": db.get_setting("soulseek_username") or "",
                "soulseek_password_set": bool(db.get_setting("soulseek_password")),
                "soulseek_min_bitrate": int(db.get_setting("soulseek_min_bitrate") or 192), "bitrates": BITRATES,
                "youtube_enabled": "youtube" in db.downloader_ids(),
                "navidrome_url": db.get_setting("navidrome_url") or "",
                "navidrome_username": db.get_setting("navidrome_username") or "",
                "navidrome_password_set": bool(db.get_setting("navidrome_password")),
                "navidrome_enabled": db.get_setting("navidrome_enabled") == "1",
                "navidrome_complete_albums": db.get_setting("navidrome_complete_albums") == "1"}

    @app.post("/api/settings")
    async def save_settings(body: SettingsIn):
        if runner.running:
            raise Problem("Settings can't change while something is running.", 409)
        if body.soulseek_min_bitrate is not None:
            if body.soulseek_min_bitrate not in BITRATES:
                raise Problem("Choose one of the listed qualities.")
            db.set_setting("soulseek_min_bitrate", str(body.soulseek_min_bitrate))
        url = (body.navidrome_url or "").strip()
        if url and not url.startswith(("http://", "https://")):
            raise Problem("Navidrome's address must start with http:// or https://.")
        message = "Saved."
        if body.library_dir:
            fresh = not db.all_paths()
            try:
                library = choose_folder(db, Path(body.library_dir.strip()))
                if fresh and (library.root / RECORD_NAME).exists():
                    n = import_library(db, library.root)
                    message = f"Imported {n['done']} songs from your existing library."
            except (LibraryUnavailable, ValueError) as e:
                raise Problem(str(e)) from e
        for key in ("spotify_client_id", "soulseek_username", "navidrome_url", "navidrome_username"):
            if value := (getattr(body, key) or "").strip():
                db.set_setting(key, value)
        for key in ("soulseek_password", "navidrome_password"):
            if value := getattr(body, key):
                db.set_setting(key, value)
        if body.youtube_enabled is not None:
            db.use_downloader("youtube", body.youtube_enabled)
        for key in ("navidrome_enabled", "navidrome_complete_albums"):
            if (value := getattr(body, key)) is not None:
                db.set_setting(key, "1" if value else "0")
        return {"message": message}

    @app.post("/api/test/navidrome")
    async def test_navidrome():
        try:
            await asyncio.to_thread(navidrome.Navidrome, *(
                db.get_setting(f"navidrome_{k}") or "" for k in ("url", "username", "password")))
        except navidrome.NavidromeError as e:
            raise Problem(str(e)) from e
        return {"message": "It works."}

    @app.post("/api/test/{downloader}")
    async def test_downloader(downloader: str):
        if downloader not in REGISTRY:
            raise Problem("Unknown downloader.", 404)
        if runner.running:
            raise Problem("Wait until the current activity is finished.", 409)
        try:
            await REGISTRY[downloader](db).test()
        except DownloaderError as e:
            raise Problem(str(e)) from e
        return {"message": "It works."}

    @app.get("/login")
    async def login():
        client_id = db.get_setting("spotify_client_id")
        if not client_id:
            return RedirectResponse("/#settings", 303)
        pending_login.update(state=secrets.token_urlsafe(24), auth=make_client(client_id, token_path(data)).auth_manager)
        return RedirectResponse(pending_login["auth"].get_authorize_url(state=pending_login["state"]), 303)

    @app.get("/callback")
    async def callback(state: str = "", code: str = "", error: str = ""):
        expected, auth = pending_login.pop("state", None), pending_login.get("auth")
        failed = HTMLResponse('<p>The Spotify login didn\'t work. <a href="/#settings">Go back and try again</a>.</p>', 400)
        if not expected or not secrets.compare_digest(state.encode(), expected.encode()):
            if expected:
                pending_login["state"] = expected  # someone else's request must not cancel a real login
            return failed
        if not code:
            return failed
        try:
            await asyncio.to_thread(auth.get_access_token, code=code, check_cache=False)
        except Exception:
            log.warning("Spotify login failed", exc_info=True)
            return failed
        return RedirectResponse("/", 303)

    return app


def use_container_folder(db: Database) -> None:
    """In Docker the music is always at the same place, so nobody has to type it in."""
    folder = os.environ.get("MUSIC_SYNC_LIBRARY")
    if not folder or db.get_setting("library_dir") or (Path(folder) / RECORD_NAME).exists():
        return
    try:
        choose_folder(db, Path(folder))
    except LibraryUnavailable as e:
        log.warning("%s", e)  # the settings page shows it when they try


def serve(db: Database, data: Path, open_browser: bool = True) -> None:
    import uvicorn
    use_container_folder(db)
    url = f"http://{HOST}:{PORT}"
    # a container has to listen to more; compose.yaml then only lets this computer in
    listen = os.environ.get("MUSIC_SYNC_LISTEN") or HOST

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started:
                print(f"music-sync is running at {url}  (Ctrl+C stops it)", flush=True)
                if open_browser:
                    webbrowser.open(url)
    Server(uvicorn.Config(create_app(db, data), host=listen, port=PORT, log_level="warning",
                          timeout_graceful_shutdown=3)).run()
