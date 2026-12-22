"""Host allowlist: every request must go to a Xiaomi host extracted from the ported code.

The ported protocol layer (xiaoai/client.py, xiaoai/mina.py) talks to exactly two
hosts: ``account.xiaomi.com`` (login/OTP/token exchange) and ``api2.mina.mi.com``
(MiNA device list + ubus + TTS). This test asserts that no other domain is ever
contacted, even when the tools are exercised end-to-end with a mocked transport.
"""

from __future__ import annotations

import json
import shutil
from urllib.parse import urlparse

import pytest

# The conftest auto-loads the plugin package as ``xiaoai_speaker_plugin``.
import xiaoai.client as client_mod
import xiaoai.mina as mina_mod
from xiaoai_speaker_plugin import tools

# The allowlist is derived from the ported code's own constants — if someone adds
# a new host constant to the client, this test must be updated deliberately.
ALLOWED_HOSTS = {client_mod.ACCOUNT_HOST, mina_mod.MINA_HOST}


def test_allowlist_covers_all_protocol_hosts():
    assert ALLOWED_HOSTS == {"account.xiaomi.com", "api2.mina.mi.com"}


@pytest.fixture
def recorded_http(monkeypatch):
    """Mock the transport seam and record every URL's netloc."""
    calls = []

    def _record(url, data=None, headers=None, cookie=None, timeout=None):
        calls.append(urlparse(url).netloc)
        return (200, {}, json.dumps({"code": 0}).encode(), [])

    monkeypatch.setattr(client_mod, "http_get_post", _record)
    monkeypatch.setattr(mina_mod, "http_get_post", _record)
    return calls


@pytest.fixture
def logged_in_store(tmp_path, monkeypatch):
    store = tools.TokenStore(tmp_path)
    monkeypatch.setattr(tools, "_store", lambda: store)
    account = {
        "userId": "123456789",
        "deviceId": "android_testdevice0001",
        "serviceToken": "-fake-service-token",
        "pass": {"passToken": "-fake-pass-token"},
    }
    store.save_auth(account)
    tools._set_session(account)
    return account


def test_all_six_tool_calls_stay_on_xiaomi_hosts(recorded_http, logged_in_store,
                                                  tmp_path, monkeypatch):
    """Exercise every handler; assert every netloc is in the allowlist."""
    # device_list response for the mina mock
    devices = [{"deviceID": "did-1", "alias": "Speaker", "online": True,
                "serialNumber": "SN1", "hardware": "lx06", "deviceSNProfile": "p1"}]

    def _mina_reply(url, data=None, headers=None, cookie=None, timeout=None):
        recorded_http.append(urlparse(url).netloc)
        if "device_list" in url:
            body = {"code": 0, "data": json.dumps(devices)}
        else:
            body = {"code": 0, "data": {"code": 0}}
        return (200, {}, json.dumps(body).encode(), [])

    monkeypatch.setattr(client_mod, "http_get_post", _mina_reply)
    monkeypatch.setattr(mina_mod, "http_get_post", _mina_reply)

    tools._handle_devices({})
    tools._handle_play({"url": "https://example.invalid/a.mp3", "did": "did-1"})
    tools._handle_say({"text": "hello", "did": "did-1"})
    tools._handle_stop({"did": "did-1"})
    tools._handle_status({"did": "did-1"})

    assert recorded_http, "no HTTP calls were recorded"
    assert set(recorded_http) <= ALLOWED_HOSTS


def test_login_flow_stays_on_xiaomi_hosts(recorded_http, tmp_path, monkeypatch):
    """Password login + OTP flow must only touch account.xiaomi.com."""
    store = tools.TokenStore(tmp_path)
    monkeypatch.setattr(tools, "_store", lambda: store)
    monkeypatch.setattr(tools, "_secret",
                        lambda name: "fake-user@example.invalid"
                        if name == "XIAOMI_ACCOUNT" else "fake-password")

    # Mock the login HTTP: serviceLogin → OTP required (security check).
    def _login_reply(url, data=None, headers=None, cookie=None, timeout=None):
        recorded_http.append(urlparse(url).netloc)
        if "serviceLogin?" in url:
            body = {"code": -100, "notificationUrl":
                    "https://account.xiaomi.com/pass/security/identity/list",
                    "qs": "q", "_sign": "s"}
        else:
            body = {"code": 0}
        return (200, {}, json.dumps(body).encode(), [])

    monkeypatch.setattr(client_mod, "http_get_post", _login_reply)
    # The OTP prepare step will hit identity/list etc. — all on account.xiaomi.com.
    tools._handle_login({})
    assert set(recorded_http) <= ALLOWED_HOSTS
