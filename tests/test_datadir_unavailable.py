"""Data-dir-unavailable handling — fully mocked, zero network.

The review's recommended fix: when the plugin data dir is unavailable the tools
must return a clean error, NOT fall back to a temporary folder (tokens written
there vanish on restart and misreport session lifetime).
"""

from __future__ import annotations

import json
import sys

import pytest

import xiaoai.client as client_mod
from xiaoai_speaker_plugin import tools

ACCOUNT = {
    "userId": "123456789",
    "deviceId": "android_testdevice0001",
    "serviceToken": "fake-service-token-value",
    "pass": {"passToken": "fake-pass-token-value"},
}


@pytest.fixture
def broken_datadir(monkeypatch):
    """Make ``_data_dir`` fail, like a deleted profile home does."""
    monkeypatch.setattr(
        tools, "_data_dir",
        lambda: (_ for _ in ()).throw(
            tools.DataDirUnavailable("plugin data directory unavailable: gone")))
    # Also stop any real transport, so a leaked fallback path cannot touch network.
    monkeypatch.setattr(
        client_mod, "http_get_post",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network in datadir tests")))


def _assert_storage_error(result: dict):
    assert "error" in result
    assert "data directory is unavailable" in result["error"]
    assert "temporary folder" in result["error"]


def test_data_dir_raises_instead_of_tempfile_fallback(monkeypatch):
    """_data_dir must NOT create a temp dir when the API is unavailable."""
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "plugins.plugin_storage":
            raise ImportError("plugins not available in this environment")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(tools.DataDirUnavailable):
        tools._data_dir()
    # And no tempfile fallback exists any more.
    import inspect
    src = inspect.getsource(tools._data_dir)
    assert "tempfile" not in src


def test_login_returns_clean_error_when_datadir_unavailable(broken_datadir):
    result = json.loads(tools._handle_login({}))
    _assert_storage_error(result)


def test_gated_handlers_return_clean_error_when_datadir_unavailable(broken_datadir):
    calls = {
        tools._handle_devices: {},
        tools._handle_play: {"url": "https://example.invalid/a.mp3"},
        tools._handle_say: {"text": "hello"},
        tools._handle_stop: {},
        tools._handle_status: {},
    }
    for handler, args in calls.items():
        result = json.loads(handler(args))
        _assert_storage_error(result)


def test_check_fn_false_when_datadir_unavailable(broken_datadir):
    """The gate must report logged-out rather than raise from a dead data dir."""
    assert tools.check_xiaoai_ready() is False


def test_is_logged_in_swallows_datadir_error(broken_datadir):
    assert tools._is_logged_in() is False