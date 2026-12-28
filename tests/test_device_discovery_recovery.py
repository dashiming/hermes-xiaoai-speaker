"""Device-discovery recovery — a rejected session must never look like an empty list.

Covers the review's requirements:
- distinguish an authentication failure from a VALID empty device list;
- never cache a failed discovery;
- retry discovery after refreshing the session;
- for a selected speaker (explicit did AND the ``xiaoai_default_did`` setting)
  as well as automatic selection.

Fully mocked at the transport seams, zero network.
"""

from __future__ import annotations

import json

import pytest

import xiaoai.client as client_mod
import xiaoai.mina as mina_mod
from xiaoai.client import LoginError, MinaApiError, MinaAuthError, error_category
from xiaoai_speaker_plugin import tools

ACCOUNT = {
    "userId": "123456789",
    "deviceId": "android_testdevice0001",
    "serviceToken": "fake-stale-service-token",
    "pass": {"passToken": "fake-pass-token-value"},
}
REFRESHED = {
    "userId": "123456789",
    "deviceId": "android_testdevice0001",
    "serviceToken": "fake-refreshed-service-token",
    "pass": {"passToken": "fake-fresh-pass-token"},
}
DEVICES = [
    {"deviceID": "did-1", "alias": "Speaker", "online": True,
     "serialNumber": "SN1", "hardware": "lx06", "deviceSNProfile": "p1"},
]


class TokenAwareMina:
    """MiNA transport that rejects the STALE serviceToken and accepts the
    refreshed one — what an expired session looks like to device discovery.

    Default rejection is the rejected-session envelope code (-1); pass
    ``http_status=401`` to reject with the HTTP status the real API returns.
    """

    def __init__(self, devices=DEVICES, reject_code=-1, http_status=200):
        self.devices = devices
        self.reject_code = reject_code
        self.http_status = http_status
        self.calls = []  # (kind, serviceToken)

    def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
        token = (cookie or {}).get("serviceToken")
        kind = "device_list" if "device_list" in url else "ubus"
        self.calls.append((kind, token))
        if token != REFRESHED["serviceToken"]:
            if self.http_status == 401:
                return (401, {"Content-Type": "text/html"},
                        b"<html><title>HTTP Status 401 Unauthorized</title></html>", [])
            body = {"code": self.reject_code, "message": "invalid serviceToken"}
            return (200, {}, json.dumps(body).encode(), [])
        if kind == "device_list":
            body = {"code": 0, "data": json.dumps(self.devices)}
        else:
            body = {"code": 0, "data": {
                "code": 0,
                "info": json.dumps({"status": 1, "loop_type": 0, "volume": 50}),
            }}
        return (200, {}, json.dumps(body).encode(), [])


class EmptyListMina:
    """MiNA transport whose device_list is a VALID, successful empty list."""

    def __init__(self):
        self.calls = []

    def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
        kind = "device_list" if "device_list" in url else "ubus"
        self.calls.append(kind)
        if kind == "device_list":
            return (200, {}, json.dumps({"code": 0, "data": "[]"}).encode(), [])
        return (200, {}, json.dumps({"code": 0, "data": {"code": 0}}).encode(), [])


class GarbageBodyMina:
    """MiNA transport returning a non-JSON body (rejected-session shape)."""

    def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
        return (200, {}, b"<html>session expired</html>", [])


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = tools.TokenStore(tmp_path)
    monkeypatch.setattr(tools, "_store", lambda: store)
    return store


@pytest.fixture
def client_offline(monkeypatch):
    """The account-login transport must never be reached in these tests."""
    monkeypatch.setattr(
        client_mod, "http_get_post",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("unexpected account.xiaomi.com call")))
    calls = {"n": 0}

    def fake_refresh(auth):
        calls["n"] += 1
        return dict(REFRESHED)

    monkeypatch.setattr(tools, "silent_refresh", fake_refresh)
    return calls


def _install(monkeypatch, transport):
    monkeypatch.setattr(mina_mod, "http_get_post", transport)


# -- selected speaker (explicit did) -------------------------------------------------

def test_selected_did_recovers_after_rejected_discovery(store, client_offline, monkeypatch):
    """xiaoai_stop with an explicit did: the rejected device_list must trigger
    the silent refresh and the discovery must be retried, not surfaced as
    'unknown did'."""
    transport = TokenAwareMina()
    _install(monkeypatch, transport)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_stop({"did": "did-1"}))

    assert result == {"ok": True, "did": "did-1", "stopped": True}
    assert client_offline["n"] == 1, "the silent refresh must run exactly once"
    assert [kind for kind, _ in transport.calls] == ["device_list", "device_list", "ubus"]
    assert transport.calls[0][1] == ACCOUNT["serviceToken"]
    assert transport.calls[1][1] == REFRESHED["serviceToken"]
    assert transport.calls[2][1] == REFRESHED["serviceToken"]
    assert tools._session["refresh_exhausted"] is False


def test_selected_did_status_recovers_after_rejected_discovery(store, client_offline,
                                                                monkeypatch):
    """Same recovery for xiaoai_status with an explicit did."""
    transport = TokenAwareMina()
    _install(monkeypatch, transport)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_status({"did": "did-1"}))

    assert "error" not in result
    assert result["did"] == "did-1"
    assert client_offline["n"] == 1


# -- selected speaker (xiaoai_default_did setting) ------------------------------------

def test_default_did_setting_recovers_after_rejected_discovery(store, client_offline,
                                                               monkeypatch):
    """With xiaoai_default_did configured no did is passed; discovery is still
    part of the retried operation."""
    transport = TokenAwareMina()
    _install(monkeypatch, transport)
    tools.set_settings_provider(
        lambda key: "did-1" if key == "xiaoai_default_did" else None)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_say({"text": "hello"}))

    assert result["ok"] is True and result["did"] == "did-1"
    assert client_offline["n"] == 1
    assert [kind for kind, _ in transport.calls] == ["device_list", "device_list", "ubus"]


# -- automatic selection ---------------------------------------------------------------

def test_auto_selection_recovers_after_rejected_discovery(store, client_offline,
                                                          monkeypatch):
    """No did and no default: auto-selection retries discovery after refresh."""
    transport = TokenAwareMina()
    _install(monkeypatch, transport)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_say({"text": "hello"}))

    assert result["ok"] is True and result["did"] == "did-1"
    assert client_offline["n"] == 1
    assert [kind for kind, _ in transport.calls] == ["device_list", "device_list", "ubus"]


def test_xiaoai_devices_recovers_after_rejected_discovery(store, client_offline,
                                                          monkeypatch):
    """xiaoai_devices must not answer a rejected session with {"devices": []}."""
    transport = TokenAwareMina()
    _install(monkeypatch, transport)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_devices({}))

    assert result["devices"] == [{"did": "did-1", "name": "Speaker", "online": True}]
    assert client_offline["n"] == 1


# -- failures are visible, NOT empty, NOT cached ----------------------------------------

def test_rejected_discovery_is_an_error_not_an_empty_list(store, monkeypatch):
    """Refresh fails → clean error naming the rejection, never {"devices": []},
    and no empty device list is left in the cache."""
    transport = TokenAwareMina()
    _install(monkeypatch, transport)
    monkeypatch.setattr(
        client_mod, "http_get_post",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("unexpected account.xiaomi.com call")))
    refresh_calls = {"n": 0}

    def failing_refresh(auth):
        refresh_calls["n"] += 1
        raise LoginError("cached passToken expired")

    monkeypatch.setattr(tools, "silent_refresh", failing_refresh)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_devices({}))

    assert "error" in result, result
    assert "devices" not in result
    assert "rejected the session" in result["error"] and "code=-1" in result["error"]
    assert refresh_calls["n"] == 1
    assert tools._session["refresh_exhausted"] is True
    assert tools._device_cache["devices"] is None


def test_failed_discovery_is_never_cached(store, monkeypatch):
    """Two consecutive calls after a failed refresh each attempt discovery again —
    no cached [] short-circuits the lookup, and no second refresh is spent."""
    transport = TokenAwareMina()
    _install(monkeypatch, transport)
    monkeypatch.setattr(
        client_mod, "http_get_post",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("unexpected account.xiaomi.com call")))
    refresh_calls = {"n": 0}

    def failing_refresh(auth):
        refresh_calls["n"] += 1
        raise LoginError("cached passToken expired")

    monkeypatch.setattr(tools, "silent_refresh", failing_refresh)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    first = json.loads(tools._handle_stop({"did": "did-1"}))
    second = json.loads(tools._handle_stop({"did": "did-1"}))

    assert "error" in first and "error" in second
    assert refresh_calls["n"] == 1, "the silent refresh is spent only once"
    assert tools._device_cache["devices"] is None
    # Both calls attempted device discovery themselves (no cached empty list).
    assert [kind for kind, _ in transport.calls] == ["device_list", "device_list"]
    assert all(token == ACCOUNT["serviceToken"] for _, token in transport.calls)


def test_non_json_device_list_body_is_an_api_error_not_an_empty_list(store, monkeypatch):
    """A non-JSON body (rejected session) surfaces as a MinaApiError — not []."""
    _install(monkeypatch, GarbageBodyMina())
    monkeypatch.setattr(
        client_mod, "http_get_post",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("unexpected account.xiaomi.com call")))
    monkeypatch.setattr(
        tools, "silent_refresh",
        lambda auth: (_ for _ in ()).throw(LoginError("expired")))
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_devices({}))

    assert "error" in result and "non-JSON" in result["error"]
    assert "devices" not in result
    assert tools._device_cache["devices"] is None


def test_device_list_raises_on_unparseable_data_payload(monkeypatch):
    """MinaClient.device_list itself distinguishes failure from an empty list."""
    def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
        return (200, {}, json.dumps({"code": 0, "data": "not-json"}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
    client = mina_mod.MinaClient(ACCOUNT, {"deviceId": "did-1"})
    with pytest.raises(MinaApiError):
        client.device_list()


def test_device_list_returns_empty_only_for_a_valid_empty_list(monkeypatch):
    """A successful code=0 reply with data="[]" IS a valid empty list."""
    def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
        return (200, {}, json.dumps({"code": 0, "data": "[]"}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
    client = mina_mod.MinaClient(ACCOUNT, {"deviceId": "did-1"})
    assert client.device_list() == []


def test_device_list_rejects_missing_data_payload(monkeypatch):
    """code=0 with data=null is not a device list either."""
    def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
        return (200, {}, json.dumps({"code": 0, "data": None}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
    client = mina_mod.MinaClient(ACCOUNT, {"deviceId": "did-1"})
    with pytest.raises(MinaApiError):
        client.device_list()


# -- valid empty list is NOT a session problem -----------------------------------------

def test_valid_empty_device_list_is_cached_and_does_not_spend_a_refresh(
        store, client_offline, monkeypatch):
    """A valid empty list is a SUCCESSFUL answer: xiaoai_devices succeeds with
    [] and it is cached for the TTL (no refresh is spent, no repeat request);
    auto-selection reports 'no online speakers' without spending a refresh."""
    transport = EmptyListMina()
    _install(monkeypatch, transport)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    listed = json.loads(tools._handle_devices({}))
    assert listed == {"devices": []}
    assert client_offline["n"] == 0
    assert tools._device_cache["devices"] == []  # a successful empty answer is cacheable

    calls_after_first = len(transport.calls)
    spoken = json.loads(tools._handle_say({"text": "hello"}))
    assert "error" in spoken
    assert "no online XiaoAi speakers found" in spoken["error"]
    assert client_offline["n"] == 0, "a valid empty list is not a session problem"
    assert tools._session["refresh_exhausted"] is False
    assert len(transport.calls) == calls_after_first, "the valid empty list came from cache"


def test_mina_api_error_keeps_code_and_request_context(monkeypatch):
    """A rejected MiNA envelope raises MinaApiError carrying code/path and a
    requestId in the message for diagnosis."""
    def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
        return (200, {}, json.dumps(
            {"code": 70001, "message": "invalid serviceToken"}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
    client = mina_mod.MinaClient(ACCOUNT, {"deviceId": "did-1"})
    with pytest.raises(MinaApiError) as excinfo:
        client.device_list()
    err = excinfo.value
    assert err.code == 70001
    assert err.path == "/admin/v2/device_list"
    text = str(err)
    assert "70001" in text and "invalid serviceToken" in text
    assert "requestId=" in text


# -- auth vs business error classification (MinaAuthError vs MinaApiError) -------------

def test_http_401_is_an_explicit_auth_error(monkeypatch):
    """Real API shape for a stale serviceToken: HTTP 401 + HTML body."""
    def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
        return (401, {"Content-Type": "text/html"}, b"<html>Unauthorized</html>", [])

    monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
    client = mina_mod.MinaClient(ACCOUNT, {"deviceId": "did-1"})
    with pytest.raises(MinaAuthError) as excinfo:
        client.device_list()
    err = excinfo.value
    assert isinstance(err, MinaApiError)
    assert err.suspected is False
    assert err.code == 401
    assert "HTTP 401" in str(err) and "requestId=" in str(err)


def test_non_json_body_is_marked_suspected_auth(monkeypatch):
    """A non-JSON body only SUGGESTS a session rejection: flagged suspected=True."""
    def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
        return (200, {}, b"<html><body>login required</body></html>", [])

    monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
    client = mina_mod.MinaClient(ACCOUNT, {"deviceId": "did-1"})
    with pytest.raises(MinaAuthError) as excinfo:
        client.device_list()
    err = excinfo.value
    assert err.suspected is True
    assert "suspected session rejection" in str(err)


def test_business_api_code_is_not_an_auth_error(monkeypatch):
    """A non-zero envelope code that is not a session code is a plain
    MinaApiError (not MinaAuthError) — it must not trigger a refresh."""
    def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
        return (200, {}, json.dumps(
            {"code": 12345, "message": "invalid parameter"}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
    client = mina_mod.MinaClient(ACCOUNT, {"deviceId": "did-1"})
    with pytest.raises(MinaApiError) as excinfo:
        client.device_list()
    assert not isinstance(excinfo.value, MinaAuthError)
    assert excinfo.value.code == 12345
    assert "invalid parameter" in str(excinfo.value)


def test_business_api_code_does_not_spend_a_refresh(store, monkeypatch):
    """device_list rejected with a business code: xiaoai_devices reports the
    error, does NOT refresh, does NOT mark the session dead, does not cache."""
    class BusinessErrorMina:
        def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
            return (200, {}, json.dumps(
                {"code": 12345, "message": "invalid parameter"}).encode(), [])

    _install(monkeypatch, BusinessErrorMina())
    monkeypatch.setattr(
        client_mod, "http_get_post",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("unexpected account.xiaomi.com call")))
    refresh_calls = {"n": 0}

    def counting_refresh(auth):
        refresh_calls["n"] += 1
        raise LoginError("must not be called")

    monkeypatch.setattr(tools, "silent_refresh", counting_refresh)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_devices({}))
    assert "error" in result and "12345" in result["error"]
    assert "devices" not in result
    assert refresh_calls["n"] == 0, "a business API error must not spend the silent refresh"
    assert tools._session["refresh_exhausted"] is False
    assert tools._device_cache["devices"] is None


def test_business_api_code_on_selected_did_does_not_refresh(store, monkeypatch):
    """Explicit did + business API error on ubus: error reported, no refresh."""
    class BusinessUbusMina:
        def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
            if "device_list" in url:
                return (200, {}, json.dumps(
                    {"code": 0, "data": json.dumps(DEVICES)}).encode(), [])
            return (200, {}, json.dumps(
                {"code": 12345, "message": "invalid parameter"}).encode(), [])

    _install(monkeypatch, BusinessUbusMina())
    monkeypatch.setattr(
        client_mod, "http_get_post",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("unexpected account.xiaomi.com call")))
    refresh_calls = {"n": 0}
    monkeypatch.setattr(
        tools, "silent_refresh",
        lambda auth: refresh_calls.__setitem__("n", refresh_calls["n"] + 1))
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_stop({"did": "did-1"}))
    assert "error" in result and "12345" in result["error"]
    assert refresh_calls["n"] == 0
    assert tools._session["refresh_exhausted"] is False


@pytest.mark.parametrize("http_status", [200, 401])
def test_http_401_rejection_recovers_after_one_refresh(store, client_offline,
                                                       monkeypatch, http_status):
    """HTTP 401 (explicit) and envelope code -1 both recover through one silent
    refresh and a discovery retry."""
    transport = TokenAwareMina(http_status=http_status)
    _install(monkeypatch, transport)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_status({"did": "did-1"}))
    assert "error" not in result and result["did"] == "did-1"
    assert client_offline["n"] == 1


def test_non_json_rejection_recovers_after_one_refresh(store, client_offline,
                                                       monkeypatch):
    """Non-JSON (suspected session rejection) gets the same single controlled
    recovery: refresh once, retry discovery and the operation."""
    class HtmlThenOkMina:
        def __init__(self):
            self.calls = []

        def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
            token = (cookie or {}).get("serviceToken")
            kind = "device_list" if "device_list" in url else "ubus"
            self.calls.append((kind, token))
            if token != REFRESHED["serviceToken"]:
                return (200, {}, b"<html>login page</html>", [])
            if kind == "device_list":
                return (200, {}, json.dumps(
                    {"code": 0, "data": json.dumps(DEVICES)}).encode(), [])
            return (200, {}, json.dumps(
                {"code": 0, "data": {"code": 0, "info": json.dumps(
                    {"status": 1, "loop_type": 0, "volume": 50})}}).encode(), [])

    transport = HtmlThenOkMina()
    _install(monkeypatch, transport)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)

    result = json.loads(tools._handle_status({"did": "did-1"}))
    assert "error" not in result and result["status"] == "playing"
    assert client_offline["n"] == 1
    assert [kind for kind, _ in transport.calls] == ["device_list", "device_list", "ubus"]


def test_recovery_categories_on_miio_errors(monkeypatch):
    """Recovery semantics are kept as a category: auth_confirmed /
    auth_suspected / api_business — one place for the refresh policy."""
    def run(status, body):
        def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
            return (status, {}, body, [])
        monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
        client = mina_mod.MinaClient(ACCOUNT, {"deviceId": "did-1"})
        with pytest.raises(MinaApiError) as excinfo:
            client.device_list()
        return excinfo.value

    confirmed = run(401, b"<html>Unauthorized</html>")
    assert isinstance(confirmed, MinaAuthError)
    assert error_category(confirmed) == "auth_confirmed"
    assert confirmed.category == "auth_confirmed"

    suspected = run(200, b"<html>login page</html>")
    assert isinstance(suspected, MinaAuthError)
    assert error_category(suspected) == "auth_suspected"
    assert suspected.category == "auth_suspected"

    business = run(200, json.dumps({"code": 12345, "message": "bad param"}).encode())
    assert not isinstance(business, MinaAuthError)
    assert error_category(business) == "api_business"
    assert business.category == "api_business"


def test_transport_failure_category(monkeypatch):
    """A network error from the transport is categorised transport_failure
    (distinct from an auth or API-business failure)."""
    import urllib.error

    class _BoomOpener:
        def open(self, *args, **kwargs):
            raise urllib.error.URLError("timed out")

    monkeypatch.setattr(client_mod.urllib.request, "build_opener",
                        lambda *a, **k: _BoomOpener())
    with pytest.raises(LoginError) as excinfo:
        client_mod.http_get_post("https://api2.mina.mi.com/admin/v2/device_list")
    assert error_category(excinfo.value) == "transport_failure"
    assert getattr(excinfo.value, "category", None) == "transport_failure"
