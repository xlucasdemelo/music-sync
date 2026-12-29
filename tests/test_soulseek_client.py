import asyncio
import types

import pytest
from aioslsk.exceptions import AuthenticationError
from aioslsk.transfer.state import TransferState

from music_sync.downloaders.base import DownloaderError
from music_sync.downloaders.soulseek import SoulseekDownloader, client as mod
from music_sync.downloaders.soulseek.matching import Candidate


def cand(path="a.mp3"):
    return Candidate(username="u", path=path, size=100, ext="mp3", bitrate=320, duration=200,
                     free_slot=True, speed=1, queue=0)


class FakeTransfer:
    def __init__(self, state=TransferState.COMPLETE):
        self.state = types.SimpleNamespace(VALUE=state)
        self.local_path = "/tmp/x.mp3"
        self.place_in_queue = None
        self.filesize = 100
        self.bytes_transfered = 50


def fake_client(transfer, **extra):
    async def download(user, path):
        return transfer
    return types.SimpleNamespace(transfers=types.SimpleNamespace(download=download, **extra))


async def test_download_reports_progress_and_prints_nothing(capsys, monkeypatch):
    monkeypatch.setattr(mod, "POLL_S", 0.001)
    t = FakeTransfer(TransferState.DOWNLOADING)
    seen = []

    def progress(percent):
        seen.append(percent)
        t.state.VALUE = TransferState.COMPLETE
    assert str(await mod.download(fake_client(t), cand(), 5, progress)) == "/tmp/x.mp3"
    assert seen == [50.0]
    assert capsys.readouterr().out == ""


async def test_download_survives_abort_errors():
    """A transfer that never starts: abort() raises (no transition from its state)."""
    async def abort(tr):
        raise RuntimeError("InvalidStateTransition")

    async def remove(tr):
        raise RuntimeError("TransferNotFoundError")
    client = fake_client(FakeTransfer(TransferState.QUEUED), abort=abort, remove=remove)
    assert await mod.download(client, cand(), 0, lambda p: None) is None


async def test_cancelled_download_is_aborted():
    aborted = []

    async def abort(tr):
        aborted.append(tr)

    async def remove(tr):
        pass
    t = FakeTransfer(TransferState.QUEUED)
    task = asyncio.create_task(mod.download(fake_client(t, abort=abort, remove=remove), cand(), 60, lambda p: None))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert aborted == [t]


def test_settings(db, tmp_path):
    db.set_setting("soulseek_username", "me")
    db.set_setting("soulseek_password", "pw")
    s = mod.build_settings(db, tmp_path)
    assert s.credentials.username == "me" and s.shares.download == str(tmp_path)
    assert s.network.server.reconnect.auto is True
    assert (s.network.listening.port, s.network.listening.obfuscated_port) == (60000, 60001)
    assert s.shares.scan_on_start is False


def test_missing_account_is_a_clear_error(db, tmp_path):
    with pytest.raises(DownloaderError, match="username"):
        mod.build_settings(db, tmp_path)


class FakeSoulSeek:
    error = None

    def __init__(self, settings):
        self.stopped = False
        FakeSoulSeek.last = self

    async def start(self):
        pass

    async def login(self):
        if self.error:
            raise self.error

    async def stop(self):
        self.stopped = True


@pytest.mark.parametrize("error, text", [
    (AuthenticationError("INVALIDPASS", "no"), "password"),
    (OSError("network is unreachable"), "reach Soulseek"),
])
async def test_login_problems_are_downloader_errors(db, monkeypatch, error, text):
    db.set_setting("soulseek_username", "me")
    db.set_setting("soulseek_password", "hunter2")
    monkeypatch.setattr(mod, "SoulSeekClient", FakeSoulSeek)
    monkeypatch.setattr(FakeSoulSeek, "error", error)
    with pytest.raises(DownloaderError, match=text) as e:
        await SoulseekDownloader(db).test()
    assert "hunter2" not in str(e.value) and FakeSoulSeek.last.stopped


class Client:
    def __init__(self, on_stop=None):
        self.stopped, self.on_stop = False, on_stop

    async def stop(self):
        self.stopped = True
        if self.on_stop:
            await self.on_stop()


async def test_relogin_replaces_the_client():
    async def broken():
        raise RuntimeError("already broken")  # must not stop the relogin
    old, new = Client(broken), Client()

    async def connect(settings):
        assert settings == "SETTINGS"
        return new
    ops = mod.RealOps(old, "SETTINGS", connect=connect)
    await ops.relogin()
    assert old.stopped and ops.client is new


async def test_relogin_keeps_trying_when_login_fails():
    new, attempts = Client(), 0

    async def connect(settings):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise DownloaderError("Couldn't reach Soulseek")
        return new
    ops = mod.RealOps(Client(), None, connect=connect, relogin_wait=0)
    await ops.relogin()
    assert attempts == 3 and ops.client is new


async def test_relogin_does_not_hang_when_stop_hangs():
    async def forever():
        await asyncio.Event().wait()
    new = Client()

    async def connect(settings):
        return new
    ops = mod.RealOps(Client(forever), None, connect=connect, stop_timeout=0.05)
    await asyncio.wait_for(ops.relogin(), timeout=5)
    assert ops.client is new


def test_raise_open_file_limit():
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))
        want = 65536 if hard == resource.RLIM_INFINITY else min(65536, hard)
        assert mod.raise_open_file_limit() == want == resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
