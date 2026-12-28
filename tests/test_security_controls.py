"""Security controls: capability permissions, did allowlist, approval hook,
tool-call idempotency, timeout config, and the execution audit log."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

import pytest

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


class HttpMock:
    def __init__(self, devices=None):
        self.devices = devices if devices is not None else DEVICES
        self.calls = []

    def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
        if "device_list" in url:
            self.calls.append(("device_list", None, timeout))
            body = {"code": 0, "data": json.dumps(self.devices)}
            return (200, {}, json.dumps(body).encode(), [])
        form = {k: v[0] for k, v in parse_qs((data or b"").decode()).items()}
        self.calls.append(("ubus", form, timeout))
        return (200, {}, json.dumps({"code": 0, "data": {"code": 0}}).encode(), [])

    def ubus_calls(self, method_prefix: str):
        return [c for c in self.calls if c[0] == "ubus"
                and f"{c[1].get('path')}/{c[1].get('method')}".startswith(method_prefix)]


class RecordingContext:
    def __init__(self, settings=None):
        self.registered = []
        self.hooks = []
        self.settings = settings if settings is not None else {}

    def register_tool(self, name, toolset=None, schema=None, handler=None,
                      check_fn=None, emoji=None):
        self.registered.append({"name": name, "handler": handler, "schema": schema})

    def register_hook(self, hook_name, callback, **kwargs):
        self.hooks.append((hook_name, callback))

    def get_config(self, key, default=""):
        return self.settings.get(key, default)


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = tools.TokenStore(tmp_path)
    store.save_auth(ACCOUNT)
    tools._set_session(ACCOUNT)
    monkeypatch.setattr(tools, "_store", lambda: store)
    monkeypatch.setattr(tools, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(
        tools, "_secret",
        lambda name: {"XIAOMI_ACCOUNT": "13800000000",
                      "XIAOMI_PASSWORD": "fake-pass"}.get(name, ""))
    settings: dict = {}

    def provider(key: str):
        return str(settings.get(key, "") or "")

    monkeypatch.setattr(tools, "_settings_provider", provider)
    http = HttpMock()
    monkeypatch.setattr(mina_mod, "http_get_post", http)
    return {"settings": settings, "http": http, "store": store, "tmp": tmp_path}


def _registered_handlers(ctx):
    return {entry["name"]: entry["handler"] for entry in ctx.registered}


# -- capability permissions ------------------------------------------------------


def test_read_only_permissions_block_mutating_tools_and_hook(env):
    env["settings"]["xiaoai_permissions"] = "read"
    for tool_name, args in (
            ("xiaoai_play", {"url": "https://example.invalid/a.mp3"}),
            ("xiaoai_say", {"text": "hello"}),
            ("xiaoai_stop", {}),
            ("xiaoai_login", {})):
        result = getattr(tools, f"_handle_{tool_name.split('_')[1]}")(args)
        assert "permission scope" in json.loads(result)["error"], tool_name
        hook = tools._on_pre_tool_call(tool_name, args)
        assert hook["action"] == "block", tool_name
        assert "permission scope" in hook["message"], tool_name
    # read-only tools still work
    listed = json.loads(tools._handle_devices({}))
    assert "error" not in listed
    assert len(listed["devices"]) == 2


def test_unknown_permission_scope_fails_closed(env):
    env["settings"]["xiaoai_permissions"] = "read,root"
    result = json.loads(tools._handle_devices({}))
    assert "unknown permission scope" in result["error"]


def test_control_scope_without_read_cannot_list_devices(env):
    env["settings"]["xiaoai_permissions"] = "control"
    result = json.loads(tools._handle_devices({}))
    assert "requires the 'read' permission scope" in result["error"]


# -- did allowlist -----------------------------------------------------------------


def test_allowlist_filters_devices_and_blocks_other_speakers(env):
    env["settings"]["xiaoai_allowed_dids"] = "did-bedroom"
    listed = json.loads(tools._handle_devices({}))
    assert [d["did"] for d in listed["devices"]] == ["did-bedroom"]
    assert listed["allowlist_filtered"] is True

    blocked = json.loads(tools._handle_say({"text": "hi", "did": "did-living"}))
    assert "not in xiaoai_allowed_dids" in blocked["error"]
    hook = tools._on_pre_tool_call("xiaoai_say", {"text": "hi", "did": "did-living"})
    assert hook["action"] == "block"
    assert "not in xiaoai_allowed_dids" in hook["message"]

    # auto selection only picks within the allowlist
    said = json.loads(tools._handle_say({"text": "hi"}))
    assert said["did"] == "did-bedroom"


def test_allowlist_blocks_default_did(env):
    env["settings"]["xiaoai_allowed_dids"] = "did-bedroom"
    env["settings"]["xiaoai_default_did"] = "did-living"
    result = json.loads(tools._handle_say({"text": "hi"}))
    assert "not in xiaoai_allowed_dids" in result["error"]


def test_allowlist_with_no_allowed_online_speaker_reports_clear_error(env):
    env["settings"]["xiaoai_allowed_dids"] = "did-missing"
    result = json.loads(tools._handle_say({"text": "hi"}))
    assert "within xiaoai_allowed_dids" in result["error"]


# -- sensitive operation approval ---------------------------------------------------


def test_read_only_tools_are_not_gated(env):
    assert tools._on_pre_tool_call("xiaoai_devices", {}) is None
    assert tools._on_pre_tool_call("xiaoai_status", {"did": "did-bedroom"}) is None


def test_say_hook_approves_with_content_scoped_rule_key(env):
    hook = tools._on_pre_tool_call("xiaoai_say", {"text": "你好", "did": "did-bedroom"})
    assert hook["action"] == "approve"
    assert "你好" in hook["message"]
    assert "did-bedroom" in hook["message"]
    assert hook["rule_key"].startswith("xiaoai_say:did-bedroom:")
    other = tools._on_pre_tool_call("xiaoai_say", {"text": "再见", "did": "did-bedroom"})
    assert other["rule_key"] != hook["rule_key"]
    same = tools._on_pre_tool_call("xiaoai_say", {"text": "你好", "did": "did-bedroom"})
    assert same["rule_key"] == hook["rule_key"]


def test_play_hook_validates_url_and_scopes_rule_key(env):
    bad = tools._on_pre_tool_call("xiaoai_play", {"url": "ftp://x/a.mp3"})
    assert bad["action"] == "block"
    assert "http" in bad["message"]

    ok = tools._on_pre_tool_call("xiaoai_play", {"url": "https://example.invalid/a.mp3"})
    assert ok["action"] == "approve"
    assert "example.invalid" in ok["message"]
    assert ok["rule_key"].startswith("xiaoai_play:(auto):")

    other = tools._on_pre_tool_call("xiaoai_play", {"url": "https://example.invalid/b.mp3"})
    assert other["rule_key"] != ok["rule_key"]


def test_stop_hook_approves_scoped_to_speaker(env):
    hook = tools._on_pre_tool_call("xiaoai_stop", {"did": "did-bedroom"})
    assert hook["action"] == "approve"
    assert hook["rule_key"] == "xiaoai_stop:did-bedroom"


def test_login_hook_approves_without_leaking_account(env):
    hook = tools._on_pre_tool_call("xiaoai_login", {})
    assert hook["action"] == "approve"
    assert hook["rule_key"].startswith("xiaoai_login:")
    assert "13800000000" not in hook["rule_key"]
    assert "13800000000" not in hook["message"]


def test_say_hook_blocks_empty_text(env):
    hook = tools._on_pre_tool_call("xiaoai_say", {"text": "   "})
    assert hook["action"] == "block"
    assert "text is required" in hook["message"]


# -- idempotency --------------------------------------------------------------------


def test_say_idempotency_replays_without_calling_the_speaker_again(env):
    ctx = RecordingContext(settings=env["settings"])
    from xiaoai_speaker_plugin import register
    register(ctx)
    handlers = _registered_handlers(ctx)
    args = {"text": "hello", "idempotency_key": "say-1"}

    first = json.loads(handlers["xiaoai_say"](args))
    assert first.get("ok") is True
    assert len(env["http"].ubus_calls("mibrain/text_to_speech")) == 1

    second = json.loads(handlers["xiaoai_say"](dict(args)))
    assert second.get("idempotent_replay") is True
    assert len(env["http"].ubus_calls("mibrain/text_to_speech")) == 1

    # hook passes through for a cached replay (no repeated approval prompt)
    assert tools._on_pre_tool_call("xiaoai_say", dict(args)) is None


def test_same_idempotency_key_with_different_text_is_refused(env):
    ctx = RecordingContext(settings=env["settings"])
    from xiaoai_speaker_plugin import register
    register(ctx)
    handlers = _registered_handlers(ctx)

    first = json.loads(handlers["xiaoai_say"](
        {"text": "hello", "idempotency_key": "same"}))
    assert first.get("ok") is True
    conflict = json.loads(handlers["xiaoai_say"](
        {"text": "different", "idempotency_key": "same"}))
    assert "already used for a different request" in conflict["error"]
    hook = tools._on_pre_tool_call("xiaoai_say",
                                   {"text": "different", "idempotency_key": "same"})
    assert hook["action"] == "block"


def test_error_results_are_not_cached_for_idempotency(env):
    ctx = RecordingContext(settings=env["settings"])
    from xiaoai_speaker_plugin import register
    register(ctx)
    handlers = _registered_handlers(ctx)
    bad = json.loads(handlers["xiaoai_play"](
        {"url": "ftp://x/a.mp3", "idempotency_key": "p1"}))
    assert "error" in bad
    again = json.loads(handlers["xiaoai_play"](
        {"url": "ftp://x/a.mp3", "idempotency_key": "p1"}))
    assert "error" in again
    assert again.get("idempotent_replay") is None


# -- timeout configuration ----------------------------------------------------------


def test_configured_timeout_reaches_mina_client(env):
    env["settings"]["xiaoai_timeout_seconds"] = "42"
    assert tools._timeout_seconds() == 42
    said = json.loads(tools._handle_say({"text": "hi", "did": "did-bedroom"}))
    assert said.get("ok") is True
    ubus = env["http"].ubus_calls("mibrain/text_to_speech")
    assert ubus and ubus[0][2] == 42  # timeout passed to http_get_post


def test_timeout_setting_is_clamped(env):
    env["settings"]["xiaoai_timeout_seconds"] = "999"
    assert tools._timeout_seconds() == 120
    env["settings"]["xiaoai_timeout_seconds"] = "1"
    assert tools._timeout_seconds() == 5
    env["settings"]["xiaoai_timeout_seconds"] = "nope"
    assert tools._timeout_seconds() == 30


# -- execution audit ----------------------------------------------------------------


def test_audit_log_records_tool_calls_without_text_or_secrets(env):
    ctx = RecordingContext(settings=env["settings"])
    from xiaoai_speaker_plugin import register
    register(ctx)
    handlers = _registered_handlers(ctx)
    tools._on_pre_tool_call("xiaoai_say", {"text": "secret spoken sentence"})
    handlers["xiaoai_say"]({"text": "secret spoken sentence", "did": "did-bedroom"})

    log_path = Path(env["tmp"]) / "audit.jsonl"
    assert log_path.exists()
    text = log_path.read_text(encoding="utf-8")
    assert "secret spoken sentence" not in text
    assert "fake-service-token-value" not in text
    assert "fake-pass-token-value" not in text
    events = [json.loads(line) for line in text.splitlines()]
    say_ev = next(e for e in events
                  if e.get("event") == "tool_call" and e.get("tool") == "xiaoai_say")
    assert say_ev["action"] == "control"
    assert say_ev["outcome"] == "ok"
    assert say_ev["target"] == "did-bedroom"
    assert say_ev["text_len"] == len("secret spoken sentence")
    assert len(say_ev["text_sha256"]) == 64
    assert "duration_ms" in say_ev

    approval_ev = next(e for e in events if e.get("event") == "approval")
    assert approval_ev["action"] == "request"
    assert approval_ev["rule_key"].startswith("xiaoai_say:(auto):")


def test_audit_log_can_be_disabled(env):
    env["settings"]["xiaoai_audit_log"] = "false"
    ctx = RecordingContext(settings=env["settings"])
    from xiaoai_speaker_plugin import register
    register(ctx)
    handlers = _registered_handlers(ctx)
    handlers["xiaoai_devices"]({})
    assert not (Path(env["tmp"]) / "audit.jsonl").exists()
