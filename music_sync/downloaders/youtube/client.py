"""Everything that touches yt-dlp. These calls block, so they run in a thread."""

from __future__ import annotations

import logging
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import yt_dlp

from music_sync.downloaders.base import DownloaderError

log = logging.getLogger(__name__)

RESULTS = 10
JS_RUNTIMES = ("deno", "node")  # yt-dlp needs one of these for YouTube
MAX_BYTES = 300_000_000
BLOCKED = ("not a bot", "429", "too many requests", "rate-limit", "rate limit")
OFFLINE = ("name resolution", "network is unreachable", "connection refused", "timed out", "unable to connect",
           "failed to resolve", "getaddrinfo")


class VideoError(Exception):
    """This video can't be downloaded; another one might."""


def explain(text: str) -> Exception:
    """Is it this video, or YouTube as a whole?"""
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    low = text.lower()
    if any(b in low for b in BLOCKED):
        return DownloaderError("YouTube is refusing downloads from this computer for now. Try again in a few hours.")
    if any(b in low for b in OFFLINE):
        return DownloaderError("Couldn't reach YouTube. Is the internet connection working?")
    return VideoError(text)


class _Quiet:
    def debug(self, message): pass
    def info(self, message): pass
    def warning(self, message): log.info("YouTube: %s", message)
    def error(self, message): pass  # raised as well


class YouTube:
    def __init__(self):
        if not shutil.which("ffmpeg"):
            raise DownloaderError("YouTube needs ffmpeg. Install it, for example with: sudo apt install ffmpeg")
        if not any(shutil.which(r) for r in JS_RUNTIMES):
            raise DownloaderError("YouTube needs Deno or Node.js. Install one of them, for example from https://deno.com")
        self.options = {"quiet": True, "no_warnings": False, "noprogress": True, "logger": _Quiet(), "noplaylist": True,
                        "js_runtimes": {r: {} for r in JS_RUNTIMES}, "socket_timeout": 15, "retries": 3, "cachedir": False}

    def search(self, query: str) -> list[dict]:
        try:
            with yt_dlp.YoutubeDL({**self.options, "extract_flat": True}) as y:
                found = y.extract_info(f"ytsearch{RESULTS}:{query}", download=False)
        except yt_dlp.utils.YoutubeDLError as e:
            error = explain(str(e))
            # a search that fails says nothing about the song
            raise error if isinstance(error, DownloaderError) else DownloaderError(f"YouTube's search failed: {error}") from e
        return [{"id": v["id"], "title": v.get("title"), "channel": v.get("channel") or v.get("uploader"),
                 "duration": v.get("duration")}
                for v in found.get("entries") or [] if v and re.fullmatch(r"[\w-]{11}", v.get("id") or "")]

    def download(self, video_id: str, folder: Path, on_progress: Callable[[float], None],
                 stopped: Callable[[], bool]) -> Path:
        def hook(d: dict) -> None:
            if stopped():
                raise yt_dlp.utils.DownloadCancelled()
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if d["status"] == "downloading" and total:
                on_progress(min(100.0, 100 * d.get("downloaded_bytes", 0) / total))
        options = {**self.options, "format": "bestaudio/best", "outtmpl": str(folder / f"yt-{video_id}.%(ext)s"),
                   "max_filesize": MAX_BYTES, "progress_hooks": [hook],
                   "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "2"}]}
        try:
            with yt_dlp.YoutubeDL(options) as y:
                y.extract_info(f"https://www.youtube.com/watch?v={video_id}")
        except yt_dlp.utils.DownloadCancelled as e:
            raise VideoError("stopped") from e
        except yt_dlp.utils.YoutubeDLError as e:
            raise explain(str(e)) from e
        file = folder / f"yt-{video_id}.mp3"
        if not file.is_file():
            raise VideoError("no audio")
        return file
