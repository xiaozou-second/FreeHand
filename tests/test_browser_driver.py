"""A broken browser should fail before an entire shard, without leaving child processes behind."""
import os
import shutil
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import test_web_e2e as e2e


def test_browser_connects(chrome_binary):
    page = e2e.CDPPage(chrome_binary)
    try:
        assert page.eval('1 + 1') == 2
    finally:
        page.close()


@pytest.mark.parametrize('failed', ['connect', 'Runtime.enable', 'Page.enable', 'Log.enable', 'Emulation.setEmulatedMedia'])
def test_initialization_failures_close_browser_and_remove_profile(tmp_path, monkeypatch, failed):
    profile = tmp_path / 'profile'
    profile.mkdir()
    proc, ws = Mock(), Mock()
    monkeypatch.setattr(e2e.tempfile, 'mkdtemp', lambda **kwargs: str(profile))
    monkeypatch.setattr(e2e.subprocess, 'Popen', lambda *args, **kwargs: proc)
    monkeypatch.setattr(e2e.CDPPage, '_wait_ws_url', lambda self: 'ws://fake')

    def connect(*args, **kwargs):
        if failed == 'connect':
            raise TimeoutError('connection failed')
        return ws

    def call(self, method, params=None):
        if method == failed:
            raise TimeoutError('initialization failed')

    monkeypatch.setattr(e2e, 'wsclient', SimpleNamespace(WebSocket=connect))
    monkeypatch.setattr(e2e.CDPPage, 'call', call)
    page = object.__new__(e2e.CDPPage)
    with pytest.raises(TimeoutError):
        page.__init__('/fake/chrome')
    proc.terminate.assert_called_once()
    proc.wait.assert_called_once_with(timeout=5)
    if failed != 'connect':
        ws.close.assert_called_once()
    assert not profile.exists() and page not in e2e.CDPPage.live


@pytest.mark.skipif(os.name != "nt", reason="this is where a Windows installation puts Chrome")
def test_chrome_is_found_in_the_windows_install_folder(tmp_path, monkeypatch):
    chrome = tmp_path / "Google" / "Chrome" / "Application" / "chrome.exe"
    chrome.parent.mkdir(parents=True)
    chrome.write_bytes(b"")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.delenv("FREEHAND_CHROME", raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LocalAppData", raising=False)
    assert e2e._find_chrome() == str(chrome)
