"""TokenStore: 0700 dir / 0600 files, atomic writes, stable device fingerprint."""

from __future__ import annotations

import json
import os
import stat

import pytest

# The conftest auto-loads the plugin package as ``xiaoai_speaker_plugin``.
from xiaoai_speaker_plugin.xiaoai.storage import TokenStore


def test_dir_created_with_0700(tmp_path):
    store = TokenStore(tmp_path / "plugin-data")
    path = store.ensure_dir()
    assert path.is_dir()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o700


def test_auth_file_mode_0600(tmp_path):
    store = TokenStore(tmp_path)
    store.save_auth({"userId": "123456789", "serviceToken": "-fake-token"})
    auth_path = store.data_dir / "auth.json"
    assert stat.S_IMODE(os.stat(auth_path).st_mode) == 0o600


def test_otp_file_mode_0600(tmp_path):
    store = TokenStore(tmp_path)
    store.save_otp({"cookies": {}, "method": "Phone", "flag": 4})
    otp_path = store.data_dir / "otp_state.json"
    assert stat.S_IMODE(os.stat(otp_path).st_mode) == 0o600


def test_auth_roundtrip(tmp_path):
    store = TokenStore(tmp_path)
    account = {"userId": "123456789", "serviceToken": "-fake-token",
               "pass": {"passToken": "-fake-pass"}}
    store.save_auth(account)
    assert store.load_auth() == account


def test_clear_otp(tmp_path):
    store = TokenStore(tmp_path)
    store.save_otp({"cookies": {}})
    store.clear_otp()
    assert store.load_otp() == {}


def test_device_id_stable_across_restarts(tmp_path):
    """The device fingerprint must survive plugin restarts (same data dir)."""
    dir_a = tmp_path / "data"
    id1 = TokenStore(dir_a).ensure_device_id()
    id2 = TokenStore(dir_a).ensure_device_id()  # "restart": new instance, same dir
    assert id1 == id2
    assert id1.startswith("android_")


def test_device_id_different_dirs_differ(tmp_path):
    id1 = TokenStore(tmp_path / "a").ensure_device_id()
    id2 = TokenStore(tmp_path / "b").ensure_device_id()
    assert id1 != id2


def test_device_id_file_mode_0600(tmp_path):
    store = TokenStore(tmp_path)
    store.ensure_device_id()
    path = store.data_dir / "device_id.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_save_is_atomic(tmp_path):
    """A failed save must not corrupt a previously good file."""
    store = TokenStore(tmp_path)
    store.save("state.json", {"v": 1})
    # Simulate a crash mid-write: write garbage to the tmp path, then a good save.
    tmp = store.data_dir / "state.json.tmp"
    tmp.write_text("{broken")
    store.save("state.json", {"v": 2})
    assert store.load("state.json") == {"v": 2}
    assert not tmp.exists()


def test_load_missing_returns_default(tmp_path):
    store = TokenStore(tmp_path)
    assert store.load("nope.json", {}) == {}
    assert store.load_auth() == {}
