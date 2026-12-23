"""Session-expiry recovery chain — fully mocked, zero network.

Covers the review's exact requirement: a session Xiaomi rejected must NOT make
``xiaoai_login`` report "already logged in". The chain is: session rejected →
silent token refresh tried ONCE → refresh fails → password login. Also covers
the gate (``check_fn``) and the per-handler refresh behaviour.
"""

from __future__ import annotations

import json

import pytest

import xiaoai.client as client_mod
from xiaoai.client import LoginError, MinaApiError
from xiaoai_speaker_plugin import tools

ACCOUNT = {
    "userId": "123456789",
    "deviceId": "android_testdevice0001",
    "serviceToken": "fake-service-token-value",
    "pass": {"passToken": "fake-pass-token-value"},
}
REFRESHED = {
    "userId": "123456789",
    "deviceId": "android_testdevice0001",
    "serviceToken": "fake-refreshed-service-token",
    "pass": {"passToken": "fake-fresh-pass-token"},
}
PASSWORD_ACCOUNT = {
    "userId": "123456789",
    "deviceId": "android_testdevice0001",
    "serviceToken": "fake-password-login-token",
    "pass": {"passToken": "fake-password-login-pass"},
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = tools.TokenStore(tmp_path)
    monkeypatch.setattr(tools, "_store", lambda: store)
    return store


@pytest.fixture
def no_network(monkeypatch):
    """Any accidental real transport call fails the test loudly."""
    monkeypatch.setattr(
        client_mod, "http_get_post",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network in recovery tests")))


# -- the gate must not report a dead session ------------------------------------

def test_gate_false_after_refresh_exhausted(store, no_network):
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    tools._mark_refresh_exhausted()
    assert tools.check_xiaoai_ready() is False


def test_gate_true_again_after_successful_recovery(store, no_network):
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    tools._mark_refresh_exhausted()
    assert tools.check_xiaoai_ready() is False
    # A successful silent refresh clears the exhausted flag (via _set_session).
    tools._session["refresh_exhausted"] = False  # simulate a login-driven reset
    store.save_auth(REFRESHED)
    tools._set_session(REFRESHED)
    assert tools.check_xiaoai_ready() is True


# -- xiaoai_login recovery chain ---------------------------------------------------

def test_login_recovery_refresh_once_then_password_login(store, no_network, monkeypatch):
    """Rejected session → silent refresh tried ONCE → fails → password login wins."""
    store.save_auth(ACCOUNT)  # has passToken, so the refresh is attempted
    tools._set_session(ACCOUNT)
    tools._mark_refresh_exhausted()  # the session was already rejected once

    refresh_calls = {"n": 0}
    password_calls = {"n": 0}

    def fake_refresh(auth):
        refresh_calls["n"] += 1
        raise LoginError("cached passToken expired")

    def fake_password_login(user, auth_user, secret, pass_cache=None,
                            device_id=None, on_otp_prepare=None):
        password_calls["n"] += 1
        return dict(PASSWORD_ACCOUNT)

    monkeypatch.setattr(tools, "silent_refresh", fake_refresh)
    monkeypatch.setattr(tools, "login_with_password", fake_password_login)
    monkeypatch.setattr(tools, "_secret",
                        lambda name: "fake-user@example.invalid" if name == "XIAOMI_ACCOUNT"
                        else ("fake-password" if name == "XIAOMI_PASSWORD" else ""))

    result = json.loads(tools._handle_login({}))
    assert result == {"status": "logged_in", "via": "password"}
    assert refresh_calls["n"] == 1, "the silent refresh must be tried exactly once"
    assert password_calls["n"] == 1
    # The password-login account was persisted and the flags cleared.
    assert store.load_auth()["serviceToken"] == "fake-password-login-token"
    assert tools._session["refresh_exhausted"] is False
    assert tools.check_xiaoai_ready() is True


def test_login_never_reports_already_logged_in_for_rejected_session(store, no_network,
                                                                      monkeypatch):
    """The exact review complaint: rejected session + working secrets must NOT
    return already_logged_in — recovery must run."""
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    tools._mark_refresh_exhausted()

    monkeypatch.setattr(tools, "silent_refresh",
                        lambda auth: (_ for _ in ()).throw(LoginError("expired")))
    monkeypatch.setattr(tools, "login_with_password",
                        lambda *a, **k: dict(PASSWORD_ACCOUNT))
    monkeypatch.setattr(tools, "_secret",
                        lambda name: "fake-user@example.invalid" if name == "XIAOMI_ACCOUNT"
                        else ("fake-password" if name == "XIAOMI_PASSWORD" else ""))

    result = json.loads(tools._handle_login({}))
    assert result.get("status") != "already_logged_in"
    assert result == {"status": "logged_in", "via": "password"}


def test_login_recovery_refresh_succeeds_without_password(store, no_network, monkeypatch):
    """When the one refresh attempt succeeds, the password login is never touched."""
    # Expired session: passToken stored but no serviceToken, and the session was
    # already rejected once (refresh_exhausted) — the recovery chain must run.
    store.save_auth({"userId": "123456789",
                     "pass": {"passToken": "fake-pass-token-value"}})
    tools._mark_refresh_exhausted()
    password_calls = {"n": 0}

    def fake_refresh(auth):
        return dict(REFRESHED)

    def fake_password_login(*a, **k):
        password_calls["n"] += 1
        return dict(PASSWORD_ACCOUNT)

    monkeypatch.setattr(tools, "silent_refresh", fake_refresh)
    monkeypatch.setattr(tools, "login_with_password", fake_password_login)

    result = json.loads(tools._handle_login({}))
    assert result == {"status": "logged_in", "via": "silent_refresh"}
    assert password_calls["n"] == 0
    assert store.load_auth()["serviceToken"] == "fake-refreshed-service-token"


def test_login_recovery_when_refresh_and_password_both_fail(store, no_network, monkeypatch):
    """Refresh fails AND password login errors → clean error envelope, not a crash."""
    # Rejected session (refresh_exhausted) so the recovery chain actually runs.
    store.save_auth(ACCOUNT)
    tools._mark_refresh_exhausted()
    monkeypatch.setattr(tools, "silent_refresh",
                        lambda auth: (_ for _ in ()).throw(LoginError("expired")))
    monkeypatch.setattr(tools, "login_with_password",
                        lambda *a, **k: (_ for _ in ()).throw(LoginError("wrong credentials")))
    monkeypatch.setattr(tools, "_secret",
                        lambda name: "fake-user@example.invalid" if name == "XIAOMI_ACCOUNT"
                        else ("fake-password" if name == "XIAOMI_PASSWORD" else ""))

    result = json.loads(tools._handle_login({}))
    assert "error" in result and "wrong credentials" in result["error"]


def test_gated_handler_does_not_run_password_login(store, no_network, monkeypatch):
    """A gated tool surfaces the error; only xiaoai_login runs the password fallback.

    The password login can trigger an SMS security check, so it must stay under
    the user's explicit control (calling xiaoai_login), never fire from inside
    a playback tool.
    """
    import xiaoai.mina as mina_mod

    devices = [{"deviceID": "did-1", "alias": "Sp", "online": True,
                "serialNumber": "SN1", "hardware": "lx06", "deviceSNProfile": "p1"}]

    def dead(url, data=None, headers=None, cookie=None, timeout=None):
        if "device_list" in url:
            return (200, {}, json.dumps(
                {"code": 0, "data": json.dumps(devices)}).encode(), [])
        return (200, {}, json.dumps({"code": -1}).encode(), [])  # expired session

    monkeypatch.setattr(mina_mod, "http_get_post", dead)
    monkeypatch.setattr(tools, "silent_refresh",
                        lambda auth: (_ for _ in ()).throw(LoginError("expired")))
    monkeypatch.setattr(tools, "login_with_password",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("password login must not run from a gated tool")))
    monkeypatch.setattr(tools, "_secret",
                        lambda name: "fake-user@example.invalid" if name == "XIAOMI_ACCOUNT"
                        else ("fake-password" if name == "XIAOMI_PASSWORD" else ""))

    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    result = json.loads(tools._handle_status({"did": "did-1"}))
    assert "error" in result
    assert tools._session["refresh_exhausted"] is True
    # The gate now reports logged-out, so xiaoai_login becomes the way back in.
    assert tools.check_xiaoai_ready() is False


# -- per-handler behaviour after a rejected session --------------------------------

class RejectingMina:
    """MiNA transport: device_list answers normally; ubus always replies like an
    expired serviceToken (code=-1)."""

    def __init__(self, devices):
        self.devices = devices
        self.calls = 0

    def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
        self.calls += 1
        if "device_list" in url:
            return (200, {}, json.dumps(
                {"code": 0, "data": json.dumps(self.devices)}).encode(), [])
        return (200, {}, json.dumps({"code": -1}).encode(), [])


@pytest.fixture
def rejecting_mina(monkeypatch):
    """MiNA transport that answers device_list normally but every ubus call like an
    expired serviceToken (code=-1) — the failure mode a dead session shows."""
    devices = [{"deviceID": "did-1", "alias": "Sp", "online": True,
                "serialNumber": "SN1", "hardware": "lx06", "deviceSNProfile": "p1"}]
    mock = RejectingMina(devices)
    import xiaoai.mina as mina_mod
    monkeypatch.setattr(mina_mod, "http_get_post", mock)
    return mock


def test_handler_marks_session_dead_and_gate_closes(store, no_network, rejecting_mina,
                                                     monkeypatch):
    """Expired serviceToken → one refresh attempt → refresh fails → the session is
    marked dead, the gate closes, no further refresh attempts."""
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    refresh_calls = {"n": 0}

    def fake_refresh(auth):
        refresh_calls["n"] += 1
        raise LoginError("expired")

    monkeypatch.setattr(tools, "silent_refresh", fake_refresh)

    # _handle_stop always raises MinaApiError on a code=-1 reply, so the first
    # call exercises the full rejection path deterministically.
    result = json.loads(tools._handle_stop({"did": "did-1"}))
    assert "error" in result
    assert refresh_calls["n"] == 1, "the refresh must be tried exactly once"
    assert tools._session["refresh_exhausted"] is True
    assert tools.check_xiaoai_ready() is False

    # A second call must NOT try the refresh again — it surfaces the error
    # straight away (the model is expected to call xiaoai_login instead).
    # (The device cache was cleared when the session died, so the second call
    # re-fetches the device list — exactly one request more than the stop.)
    before = rejecting_mina.calls
    result2 = json.loads(tools._handle_stop({"did": "did-1"}))
    assert "error" in result2
    assert refresh_calls["n"] == 1, "no second refresh attempt after exhaustion"
    assert rejecting_mina.calls == before + 2  # device_list + stop, no refresh


def test_handler_refresh_success_retries_operation_once(store, no_network, monkeypatch):
    """First op fails with MinaApiError, refresh succeeds, op retried once → ok."""
    import xiaoai.mina as mina_mod

    calls = {"ubus": 0}

    def flaky(url, data=None, headers=None, cookie=None, timeout=None):
        from urllib.parse import parse_qs
        if "device_list" in url:
            return (200, {}, json.dumps(
                {"code": 0, "data": json.dumps(
                    [{"deviceID": "did-1", "alias": "Sp", "online": True,
                      "serialNumber": "SN1", "hardware": "lx06",
                      "deviceSNProfile": "p1"}])}).encode(), [])
        if calls["ubus"] == 0:
            calls["ubus"] += 1
            return (200, {}, json.dumps({"code": -1}).encode(), [])  # expired session
        calls["ubus"] += 1
        return (200, {}, json.dumps({"code": 0, "data": {"code": 0}}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", flaky)
    monkeypatch.setattr(tools, "silent_refresh", lambda auth: dict(REFRESHED))

    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    result = json.loads(tools._handle_stop({"did": "did-1"}))
    assert result["ok"] is True and result["stopped"] is True
    assert store.load_auth()["serviceToken"] == "fake-refreshed-service-token"
    assert tools._session["refresh_exhausted"] is False


def test_login_error_from_transport_also_triggers_refresh(store, no_network, monkeypatch):
    """A LoginError mid-operation (not just MinaApiError) gets the one refresh retry."""
    import xiaoai.mina as mina_mod

    calls = {"ubus": 0}

    def flaky(url, data=None, headers=None, cookie=None, timeout=None):
        if "device_list" in url:
            return (200, {}, json.dumps(
                {"code": 0, "data": json.dumps(
                    [{"deviceID": "did-1", "alias": "Sp", "online": True,
                      "serialNumber": "SN1", "hardware": "lx06",
                      "deviceSNProfile": "p1"}])}).encode(), [])
        calls["ubus"] += 1
        if calls["ubus"] == 1:
            raise LoginError("connection reset")  # session rejected client-side
        return (200, {}, json.dumps(
            {"code": 0, "data": {"info": json.dumps(
                {"status": 1, "loop_type": 0, "volume": 50})}}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", flaky)
    refresh_calls = {"n": 0}

    def fake_refresh(auth):
        refresh_calls["n"] += 1
        return dict(REFRESHED)

    monkeypatch.setattr(tools, "silent_refresh", fake_refresh)

    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    result = json.loads(tools._handle_status({"did": "did-1"}))
    # retried once after the refresh and succeeded (status payload, no "error")
    assert "error" not in result and result["status"] == "playing"
    assert refresh_calls["n"] == 1
    assert calls["ubus"] == 2
    assert tools._session["refresh_exhausted"] is False


def test_unknown_did_lookup_error_does_not_refresh(store, no_network, rejecting_mina,
                                                    monkeypatch):
    """A LookupError (bad did) is not a session problem: no refresh is spent on it."""
    import xiaoai.mina as mina_mod

    devices = [{"deviceID": "did-1", "alias": "Sp", "online": True,
                "serialNumber": "SN1", "hardware": "lx06", "deviceSNProfile": "p1"}]

    def route(url, data=None, headers=None, cookie=None, timeout=None):
        if "device_list" in url:
            return (200, {}, json.dumps(
                {"code": 0, "data": json.dumps(devices)}).encode(), [])
        return (200, {}, json.dumps({"code": -1}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", route)
    refresh_calls = {"n": 0}
    monkeypatch.setattr(tools, "silent_refresh",
                        lambda auth: refresh_calls.__setitem__("n", refresh_calls["n"] + 1)
                        or (_ for _ in ()).throw(LoginError("no")))

    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    result = json.loads(tools._handle_status({"did": "does-not-exist"}))
    assert "error" in result
    assert refresh_calls["n"] == 0, "a bad did must not spend the silent refresh"