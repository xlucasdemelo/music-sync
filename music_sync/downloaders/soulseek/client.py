"""Everything that touches aioslsk, the Soulseek network library."""

from __future__ import annotations

import asyncio
import logging
import os
import resource
import time
from collections.abc import Callable
from pathlib import Path

from aioslsk.client import SoulSeekClient
from aioslsk.exceptions import AioSlskException, AuthenticationError
from aioslsk.network.connection import ConnectionState
from aioslsk.protocol.primitives import AttributeKey
from aioslsk.settings import CredentialsSettings, SharedDirectorySettingEntry, Settings
from aioslsk.transfer.state import TransferState

from music_sync.db import Database
from music_sync.downloaders.base import DownloaderError
from music_sync.downloaders.soulseek.matching import Candidate

log = logging.getLogger(__name__)

SEARCH_WAIT_S = 8.0     # how long to collect search results
QUEUE_TIMEOUT_S = 90.0  # give up on a source that hasn't started sending after this
POLL_S = 0.5
DONE_STATES = {TransferState.COMPLETE, TransferState.FAILED, TransferState.ABORTED, TransferState.INCOMPLETE}


def build_settings(db: Database, download_dir: Path) -> Settings:
    user, password = db.get_setting("soulseek_username"), db.get_setting("soulseek_password")
    if not user or not password:
        raise DownloaderError("The Soulseek username or password isn't set. Run `music-sync setup`.")
    settings = Settings(credentials=CredentialsSettings(username=user, password=password))
    settings.shares.download = str(download_dir)
    settings.rooms.auto_join = False
    settings.network.server.reconnect.auto = True  # log back in after a drop
    port = int(db.get_setting("soulseek_port") or 60000)
    settings.network.listening.port = port
    settings.network.listening.obfuscated_port = port + 1
    share = db.get_setting("soulseek_share_dir")
    if share:
        settings.shares.directories = [SharedDirectorySettingEntry(path=os.path.expanduser(share))]
    settings.shares.scan_on_start = bool(share)
    return settings


async def connect(settings: Settings) -> SoulSeekClient:
    client = SoulSeekClient(settings)
    try:
        await client.start()
        await client.login()
        return client
    except BaseException as e:
        await stop(client)
        if isinstance(e, AuthenticationError):
            raise DownloaderError({
                "INVALIDPASS": "Soulseek says the password is wrong for that username.",
                "INVALIDUSERNAME": "Soulseek says that username isn't valid.",
            }.get(e.reason, f"Soulseek refused the login: {e.reason}")) from e
        if isinstance(e, (OSError, AioSlskException, asyncio.TimeoutError)):
            raise DownloaderError(f"Couldn't reach Soulseek: {e or type(e).__name__}") from e
        raise


async def stop(client, timeout: float = 30) -> None:
    """Disconnect; a broken connection must not hang or fail whatever comes next."""
    try:
        await asyncio.wait_for(client.stop(), timeout)
    except Exception as e:
        log.info("While disconnecting from Soulseek: %r", e)


def raise_open_file_limit(want: int = 65536) -> int:
    """Each search answer is a network connection; the usual limit of 1024 open
    files runs out after a few busy searches."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = want if hard == resource.RLIM_INFINITY else min(want, hard)
    if soft < target:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    return resource.getrlimit(resource.RLIMIT_NOFILE)[0]


def collect_candidates(request) -> list[Candidate]:
    out = []
    for res in list(request.results):
        for f in res.shared_items:  # locked results can't be downloaded
            attrs = {a.key: a.value for a in f.attributes}
            out.append(Candidate(
                username=res.username, path=f.filename, size=f.filesize,
                ext=(f.extension or f.filename.rsplit(".", 1)[-1]).lower().lstrip("."),
                bitrate=attrs.get(AttributeKey.BITRATE.value), duration=attrs.get(AttributeKey.DURATION.value),
                free_slot=res.has_free_slots, speed=res.avg_speed, queue=res.queue_size))
    return out


async def download(client, c: Candidate, queue_timeout_s: float,
                   on_progress: Callable[[float], None]) -> Path | None:
    transfer = await client.transfers.download(c.username, c.path)
    try:
        waiting_since, last_bytes = time.monotonic(), -1
        while (state := transfer.state.VALUE) not in DONE_STATES:
            if state == TransferState.DOWNLOADING:
                waiting_since = time.monotonic()
                done = transfer.bytes_transfered
                if done != last_bytes:
                    last_bytes = done
                    on_progress(min(100.0, done * 100 / (transfer.filesize or c.size or 1)))
            elif time.monotonic() - waiting_since > queue_timeout_s:
                await _discard(client, transfer, abort=True)
                return None
            await asyncio.sleep(POLL_S)
    except BaseException:  # cancelled, or the job can't go on: stop the transfer too
        await _discard(client, transfer, abort=True)
        raise
    if transfer.state.VALUE == TransferState.COMPLETE:
        return Path(transfer.local_path)
    await _discard(client, transfer)
    return None


async def _discard(client, transfer, abort: bool = False) -> None:
    """Abort/remove a transfer, ignoring aioslsk's state errors: cleaning up must never fail."""
    for step in ([client.transfers.abort] if abort else []) + [client.transfers.remove]:
        try:
            await step(transfer)
        except Exception:
            pass


class RealOps:
    """SlskOps for a logged-in client."""

    def __init__(self, client, settings, connect=connect, relogin_wait: float = 30, stop_timeout: float = 30):
        self.client, self.settings, self.connect = client, settings, connect
        self.relogin_wait, self.stop_timeout = relogin_wait, stop_timeout

    def connected(self) -> bool:
        conn = self.client.network.server_connection
        return conn is not None and conn.state == ConnectionState.CONNECTED and self.client.session is not None

    async def search(self, query: str) -> list[Candidate]:
        request = await self.client.searches.search(query)
        await asyncio.sleep(SEARCH_WAIT_S)
        self.client.searches.remove_request(request)
        return collect_candidates(request)

    async def download(self, c: Candidate, on_progress: Callable[[float], None]) -> Path | None:
        return await download(self.client, c, QUEUE_TIMEOUT_S, on_progress)

    async def relogin(self) -> None:
        """Drop the (possibly stale) connection and log in again, however long it takes."""
        await stop(self.client, self.stop_timeout)
        delay = self.relogin_wait
        while True:
            try:
                self.client = await self.connect(self.settings)
                return
            except DownloaderError as e:
                log.info("Soulseek login failed (%s); trying again in %.0f s", e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 600)
