"""Tool layer: gating, did resolution order, handler behaviour — fully mocked."""

from __future__ import annotations

import json

import pytest

# The conftest auto-loads the plugin package as ``xiaoai_speaker_plugin``.
import xiaoai.mina as mina_mod
from xiaoai_speaker_plugin import tools

ACCOUNT = {
    "userId": "123456789",
    "deviceId": "android_testdevice0001",
    "serviceToken": "fake-service-token-value",
    "pass": {"passToken": "fake-pass-token-value"},
}
DEVICES = [
    {"deviceID": "did-bedroom", "alias": "Bedroom Speaker", "name": "LX06",
     "serialNumber": "SN1", "hardware": "lx06", "deviceSNProfile": "p1"},
    {"deviceID": "did-living", "alias": "Living Room", "name": "LX05",
     "serialNumber": "SN2", "hardware": "lx05"},
]


@pytest.fixture
def store(tmp_path, monkeypatch):
    """Redirect the plugin's TokenStore to a temp dir."""
    store = tools.TokenStore(tmp_path)
    monkeypatch.setattr(tools, "_store", lambda: store)
    return store


@pytest.fixture
def logged_in(store):
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    return ACCOUNT


class MinaHttpMock:
    """Mock the mina HTTP seam: device_list + ubus calls, all recorded."""

    def __init__(self, devices=None, ubus_replies=None):
        self.devices = devices if devices is not None else DEVICES
        self.ubus_replies = ubus_replies or {}
        self.calls = []  # (kind, detail)

    def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
        from urllib.parse import parse_qs
        if "device_list" in url:
            self.calls.append(("device_list", None))
            body = {"code": 0, "data": json.dumps(self.devices)}
            return (200, {}, json.dumps(body).encode(), [])
        form = {k: v[0] for k, v in parse_qs(data.decode()).items()}
        self.calls.append(("ubus", form))
        key = f"{form['path']}/{form['method']}"
        reply = self.ubus_replies.get(key, {"code": 0})
        if reply is None:
            return (200, {}, json.dumps({"code": -1}).encode(), [])
        return (200, {}, json.dumps({"code": 0, "data": reply}).encode(), [])


@pytest.fixture
def mina_http(monkeypatch):
    def _install(devices=None, ubus_replies=None):
        mock = MinaHttpMock(devices, ubus_replies)
        monkeypatch.setattr(mina_mod, "http_get_post", mock)
        return mock
    return _install


# -- registration ---------------------------------------------------------------

class RecordingContext:
    def __init__(self):
        self.registered = []
        self.hooks = []
        self.settings = {}

    def register_tool(self, name, toolset=None, schema=None, handler=None,
                      check_fn=None, emoji=None):
        self.registered.append({"name": name, "toolset": toolset, "schema": schema,
                                "handler": handler, "check_fn": check_fn})

    def register_hook(self, hook_name, callback, **kwargs):
        self.hooks.append((hook_name, callback))

    def get_config(self, key, default=""):
        return self.settings.get(key, default)


def test_register_six_tools_with_gate(plugin_module):
    ctx = RecordingContext()
    plugin_module.register(ctx)
    names = [entry["name"] for entry in ctx.registered]
    assert names == ["xiaoai_login", "xiaoai_devices", "xiaoai_play",
                     "xiaoai_say", "xiaoai_stop", "xiaoai_status"]
    for entry in ctx.registered:
        assert entry["toolset"] == "xiaoai"
    # xiaoai_login must stay callable while logged out; the rest are gated.
    login = next(e for e in ctx.registered if e["name"] == "xiaoai_login")
    assert login["check_fn"] is None
    for entry in ctx.registered:
        if entry["name"] != "xiaoai_login":
            assert entry["check_fn"] is not None


def test_every_schema_uses_parameters_not_input_schema(plugin_module):
    """Hermes reads ONLY ``schema["parameters"]`` — an ``input_schema`` key would
    make the model never see the tool's options (the review's fix 2)."""
    ctx = RecordingContext()
    plugin_module.register(ctx)
    assert len(ctx.registered) == 6
    for entry in ctx.registered:
        schema = entry["schema"]
        assert "parameters" in schema, f"{entry['name']} has no 'parameters'"
        assert "input_schema" not in schema, f"{entry['name']} still has 'input_schema'"
        params = schema["parameters"]
        assert params.get("type") == "object"
        assert isinstance(params.get("properties"), dict)
        assert isinstance(params.get("required"), list)


def test_tool_definitions_expose_parameters_to_the_model():
    """The registered schemas must carry the real option names (url, text, did,
    sms_code) under ``parameters`` — nothing hidden behind a legacy key."""
    expected = {
        "xiaoai_login": {"sms_code", "idempotency_key"},
        "xiaoai_devices": set(),
        "xiaoai_play": {"url", "did", "title", "idempotency_key"},
        "xiaoai_say": {"text", "did", "idempotency_key"},
        "xiaoai_stop": {"did", "idempotency_key"},
        "xiaoai_status": {"did"},
    }
    for schema, _handler in tools.TOOLS:
        name = schema["name"]
        assert set(schema["parameters"]["properties"]) == expected[name], name


# -- gating ------------------------------------------------------------------------

def test_check_fn_false_when_logged_out(store):
    assert tools.check_xiaoai_ready() is False


def test_check_fn_true_with_cached_auth(store):
    store.save_auth(ACCOUNT)
    assert tools.check_xiaoai_ready() is True


def test_gated_handler_returns_not_logged_in(store, mina_http):
    mina_http()
    result = json.loads(tools._handle_devices({}))
    assert result == {"error": tools.NOT_LOGGED_IN_ERROR}
    assert "xiaoai_login" in result["error"]


def test_devices_handler_strips_raw(logged_in, store, mina_http):
    """The public device list must not leak the internal ``_raw`` mirror."""
    mina_http()
    result = json.loads(tools._handle_devices({}))
    assert result["devices"] == [
        {"did": "did-bedroom", "name": "Bedroom Speaker", "online": True},
        {"did": "did-living", "name": "Living Room", "online": True},
    ]


def test_login_tool_available_without_session(store, mina_http, monkeypatch):
    """xiaoai_login with no secrets configured returns the actionable error."""
    monkeypatch.setattr(tools, "_secret", lambda name: "")
    result = json.loads(tools._handle_login({}))
    assert result == {"error": tools.NOT_LOGGED_IN_ERROR}


# -- did resolution ------------------------------------------------------------------

def test_did_resolution_explicit_wins(logged_in, store, mina_http):
    mock = mina_http()
    did = tools.resolve_did(logged_in, "did-living")
    assert did == "did-living"
    assert not any(kind == "device_list" for kind, _ in mock.calls)


def test_did_resolution_default_setting(logged_in, store, mina_http):
    tools.set_settings_provider(lambda key: "did-living" if key == "xiaoai_default_did" else None)
    did = tools.resolve_did(logged_in, None)
    assert did == "did-living"


def test_did_resolution_first_online_speaker(logged_in, store, mina_http):
    devices = [dict(DEVICES[0], online=False), DEVICES[1]]
    mina_http(devices=devices)
    did = tools.resolve_did(logged_in, "")
    assert did == "did-living"


def test_did_resolution_no_online_speakers(logged_in, store, mina_http):
    """A VALID device list with no online speaker is not a session problem:
    it raises a LookupError-derived error (no silent refresh is spent on it)."""
    devices = [dict(DEVICES[0], online=False)]
    mina_http(devices=devices)
    with pytest.raises(tools.NoSpeakersError) as excinfo:
        tools.resolve_did(logged_in, None)
    assert isinstance(excinfo.value, LookupError)
    assert "no online" in str(excinfo.value)


def test_device_list_cached_five_minutes(logged_in, store, mina_http):
    mock = mina_http()
    tools.resolve_did(logged_in, None)
    tools.resolve_did(logged_in, None)
    device_list_calls = [c for c in mock.calls if c[0] == "device_list"]
    assert len(device_list_calls) == 1


# -- play ----------------------------------------------------------------------------

def test_play_validates_url_scheme(logged_in, store, mina_http):
    mina_http()
    result = json.loads(tools._handle_play({"url": "ftp://example.invalid/a.mp3"}))
    assert "error" in result and "http" in result["error"]


def test_play_validates_url_length(logged_in, store, mina_http):
    mina_http()
    result = json.loads(tools._handle_play({"url": "https://example.invalid/" + "a" * 3000}))
    assert "error" in result and "long" in result["error"]


def test_play_set_loop_before_play_and_status_readback(logged_in, store, mina_http):
    mock = mina_http(ubus_replies={
        "mediaplayer/player_get_play_status":
            {"info": json.dumps({"status": 1, "loop_type": 0, "volume": 60})},
    })
    result = json.loads(tools._handle_play(
        {"url": "https://example.invalid/a.mp3", "did": "did-bedroom"}))
    assert result["ok"] is True
    assert result["did"] == "did-bedroom"
    assert result["status"]["status"] == "playing"
    ubus_methods = [form["method"] for kind, form in mock.calls if kind == "ubus"]
    assert ubus_methods == ["player_set_loop", "player_play_music",
                            "player_get_play_status"]


def test_play_refusal_clean_error(logged_in, store, mina_http):
    mina_http(ubus_replies={"mediaplayer/player_play_music": None})
    result = json.loads(tools._handle_play(
        {"url": "https://example.invalid/a.mp3", "did": "did-bedroom"}))
    assert "error" in result


def test_play_never_fetches_url_from_host(logged_in, store, mina_http):
    """The Hermes host must not fetch the audio URL — only Xiaomi hosts are contacted."""
    mock = mina_http()
    tools._handle_play({"url": "https://example.invalid/a.mp3", "did": "did-bedroom"})
    assert all(kind in ("device_list", "ubus") for kind, _ in mock.calls)


# -- say ------------------------------------------------------------------------------

def test_say_length_limit(logged_in, store, mina_http):
    mina_http()
    result = json.loads(tools._handle_say({"text": "x" * 1001}))
    assert "error" in result and "1000" in result["error"]


def test_say_ok(logged_in, store, mina_http):
    mock = mina_http(ubus_replies={"mibrain/text_to_speech": {"code": 0}})
    result = json.loads(tools._handle_say({"text": "你好", "did": "did-bedroom"}))
    assert result["ok"] is True
    tts = [form for kind, form in mock.calls
           if kind == "ubus" and form["method"] == "text_to_speech"]
    assert tts and json.loads(tts[0]["message"])["text"] == "你好"


# -- stop / status --------------------------------------------------------------------

def test_stop_payload_and_result(logged_in, store, mina_http):
    mock = mina_http()
    result = json.loads(tools._handle_stop({"did": "did-bedroom"}))
    assert result["ok"] is True and result["stopped"] is True
    op = [form for kind, form in mock.calls
          if kind == "ubus" and form["method"] == "player_play_operation"]
    assert op and json.loads(op[0]["message"]) == {"action": "stop"}


def test_status_result(logged_in, store, mina_http):
    mina_http(ubus_replies={
        "mediaplayer/player_get_play_status":
            {"info": json.dumps({"status": 2, "loop_type": 1, "volume": 30})},
    })
    result = json.loads(tools._handle_status({"did": "did-bedroom"}))
    assert result == {"did": "did-bedroom", "status": "paused",
                      "loop_type": 1, "volume": 30}


# -- login flows -------------------------------------------------------------------------

def test_login_already_logged_in(logged_in, store, mina_http):
    result = json.loads(tools._handle_login({}))
    assert result["status"] == "already_logged_in"


def test_login_silent_refresh_path(store, mina_http, monkeypatch):
    """Cached passToken → silent refresh → logged_in without password."""
    import xiaoai.client as client_mod
    # Persist pass/passToken but NO serviceToken: an expired session, so the
    # fast path is skipped and the silent-refresh path must run.
    store.save_auth({"userId": "123456789",
                     "pass": {"passToken": "fake-pass-token-value"}})
    monkeypatch.setattr(client_mod, "http_get_post",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network in refresh test")))
    calls = {"refresh": 0}

    def fake_refresh(auth):
        calls["refresh"] += 1
        return {"userId": "123456789", "serviceToken": "fake-refreshed-token",
                "pass": {"passToken": "fake-pass-token-value"}}

    monkeypatch.setattr(tools, "silent_refresh", fake_refresh)
    result = json.loads(tools._handle_login({}))
    assert result == {"status": "logged_in", "via": "silent_refresh"}
    assert calls["refresh"] == 1
    # The refreshed account was persisted.
    assert store.load_auth()["serviceToken"] == "fake-refreshed-token"


def test_login_password_then_otp_sent(store, mina_http, monkeypatch):
    """Password login triggers the security check → sms_code_sent, never blocks."""
    import xiaoai.client as client_mod
    monkeypatch.setattr(tools, "_secret",
                        lambda name: "fake-user@example.invalid" if name == "XIAOMI_ACCOUNT"
                        else ("fake-password" if name == "XIAOMI_PASSWORD" else ""))

    def fake_login(user, auth_user, secret, pass_cache=None, device_id=None,
                   on_otp_prepare=None):
        session = {"cookies": {"identity_session": "fake"}, "method": "Phone",
                   "flag": 4, "user_id": user, "device_id": device_id,
                   "context": "fake", "created_ts": 0}
        if on_otp_prepare:
            on_otp_prepare(session)
        raise client_mod.OtpRequired("Phone")

    monkeypatch.setattr(tools, "login_with_password", fake_login)
    result = json.loads(tools._handle_login({}))
    assert result["status"] == "sms_code_sent"
    assert "sms_code" in result["hint"] and "5 minutes" in result["hint"]
    # The pending OTP session is persisted for the follow-up call.
    assert store.load_otp().get("method") == "Phone"


def test_login_otp_completion_persists_tokens(store, mina_http, monkeypatch):
    """sms_code call → finish_otp → tokens + device_id persisted (0600)."""
    import xiaoai.client as client_mod
    store.save_otp({"cookies": {}, "method": "Phone", "flag": 4,
                    "user_id": "fake-user@example.invalid",
                    "device_id": "android_testdevice0001", "context": "fake",
                    "created_ts": 0})
    new_account = dict(ACCOUNT, serviceToken="fake-new-token")
    monkeypatch.setattr(tools, "finish_otp", lambda session, code: new_account)
    result = json.loads(tools._handle_login({"sms_code": "000000"}))
    assert result["status"] == "logged_in"
    assert store.load_auth()["serviceToken"] == "fake-new-token"
    assert not store.load_otp()  # cleared
    import os
    auth_path = store.data_dir / "auth.json"
    assert oct(os.stat(auth_path).st_mode)[-3:] == "600"


def test_login_otp_without_pending_session(store, mina_http):
    result = json.loads(tools._handle_login({"sms_code": "000000"}))
    assert "error" in result and "xiaoai_login" in result["error"]


def test_login_rate_limit_message(store, mina_http, monkeypatch):
    import xiaoai.client as client_mod
    monkeypatch.setattr(tools, "_secret", lambda name: "user" if name == "XIAOMI_ACCOUNT" else "pass")

    def fake_login(user, auth_user, secret, pass_cache=None, device_id=None,
                   on_otp_prepare=None):
        raise client_mod.RateLimited(42)

    monkeypatch.setattr(tools, "login_with_password", fake_login)
    result = json.loads(tools._handle_login({}))
    assert "error" in result and "42" in result["error"]
