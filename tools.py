"""The six XiaoAi speaker tools, registered through the public plugin API.

``xiaoai_login``, ``xiaoai_devices``, ``xiaoai_play``, ``xiaoai_say``,
``xiaoai_stop``, ``xiaoai_status`` — all in the ``xiaoai`` toolset.

Credentials are read ONLY through ``agent.secret_scope.get_secret`` (catalog
admission rule 11): the Xiaomi account and password are config secrets; the
session tokens and the device fingerprint live in the plugin data dir via
``plugins.plugin_storage.plugin_data_dir``.

Every handler returns a JSON string and never raises. Every network call goes
through the ``xiaoai.client`` transport seam with explicit timeouts and at
most one silent-refresh retry — no infinite retries, no background threads.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Dict, Optional

from .xiaoai.client import (
    LoginError,
    MinaApiError,
    OtpRequired,
    RateLimited,
    finish_otp,
    login_with_password,
    silent_refresh,
)
from .xiaoai.mina import MinaClient, speaker_devices
from .xiaoai.storage import TokenStore

TOOLSET = "xiaoai"

NOT_LOGGED_IN_ERROR = (
    "XiaoAi not logged in — configure xiaomi_account/xiaomi_password secrets "
    "and call xiaoai_login")

DEVICE_CACHE_TTL_SECONDS = 300  # ~5 minutes, memory only

MAX_PLAY_URL_LENGTH = 2048
MAX_TTS_TEXT_LENGTH = 1000

# -- secrets access (public API only) -----------------------------------------


def _secret(name: str) -> str:
    try:
        from agent.secret_scope import get_secret
        return (get_secret(name, "") or "").strip()
    except Exception:
        return ""


def _data_dir() -> Any:
    """Plugin data dir via the public API; a temp dir keeps capability probes offline."""
    try:
        from plugins.plugin_storage import plugin_data_dir
        return plugin_data_dir("xiaoai-speaker")
    except Exception:
        import tempfile
        return tempfile.mkdtemp(prefix="xiaoai-speaker-probe-")


def _store() -> TokenStore:
    return TokenStore(_data_dir())


# -- session state (module-level; in-memory only, no disk beyond TokenStore) ----

_session: dict = {"account": None, "retried": False}
_device_cache: dict = {"devices": None, "fetched_at": 0.0}


def _set_session(account: Optional[dict]) -> None:
    _session["account"] = account
    _session["retried"] = False
    if account is None:
        _device_cache["devices"] = None


def _active_account() -> Optional[dict]:
    if _session["account"]:
        return _session["account"]
    auth = _store().load_auth()
    if auth.get("serviceToken"):
        _session["account"] = auth
        return auth
    return None


def _is_logged_in() -> bool:
    """check_fn body: True when a session exists or silent refresh can produce one."""
    if _active_account():
        return True
    auth = _store().load_auth()
    return bool((auth.get("pass") or {}).get("passToken"))


def tool_error(message: str) -> str:
    """Tool error envelope (same JSON shape as core's ``tools.registry.tool_error``)."""
    return json.dumps({"error": str(message)}, ensure_ascii=False)


def tool_ok(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


# -- account plumbing -----------------------------------------------------------


def _try_silent_refresh() -> Optional[dict]:
    """Silent refresh with at most one attempt; returns the new account or None."""
    auth = _store().load_auth()
    if not (auth.get("pass") or {}).get("passToken"):
        return None
    try:
        account = silent_refresh(auth)
    except LoginError:
        return None
    _store().save_auth(account)
    _set_session(account)
    return account


def _ensure_account() -> Optional[dict]:
    """Active account, refreshing silently once when the token is stale."""
    account = _active_account()
    if account:
        return account
    account = _try_silent_refresh()
    if account:
        return account
    return None


def _run_with_refresh(operation: Callable[[dict], Any]) -> Any:
    """Run ``operation(account)``; on a Mina API failure retry once after silent refresh."""
    account = _ensure_account()
    if not account:
        raise LoginError(NOT_LOGGED_IN_ERROR)
    try:
        return operation(account)
    except (MinaApiError, LookupError):
        raise
    except Exception:
        if _session["retried"]:
            raise
        _session["retried"] = True
        refreshed = _try_silent_refresh()
        if not refreshed:
            raise
        return operation(refreshed)


# -- device resolution -----------------------------------------------------------


def _default_did() -> str:
    """The configured ``xiaoai_default_did`` setting, or "" when unset."""
    return _plugin_setting("xiaoai_default_did")


def _plugin_setting(key: str) -> str:
    """Read a non-secret plugin setting (config_schema key) if reachable."""
    if _settings_provider is None:
        return ""
    try:
        got = _settings_provider(key)
        if got is not None:
            return str(got or "").strip()
    except Exception:
        pass
    return ""


_settings_provider: Optional[Callable[[str], Any]] = None


def set_settings_provider(provider: Optional[Callable[[str], Any]]) -> None:
    """Inject the plugin-settings reader (wired from ``register`` for testability)."""
    global _settings_provider
    _settings_provider = provider


def _device_list(account: dict) -> list[dict]:
    now = time.time()
    if (_device_cache["devices"] is not None
            and now - _device_cache["fetched_at"] < DEVICE_CACHE_TTL_SECONDS):
        return _device_cache["devices"]
    devices = speaker_devices(MinaClient(account, {}).device_list())
    _device_cache["devices"] = devices
    _device_cache["fetched_at"] = now
    return devices


def resolve_did(account: dict, did: Optional[str]) -> str:
    """explicit did → config ``xiaoai_default_did`` → first online speaker."""
    if did and str(did).strip():
        return str(did).strip()
    configured = _default_did()
    if configured:
        return configured
    devices = _device_list(account)
    online = [d for d in devices if d.get("online")]
    if not online:
        raise MinaApiError("no online XiaoAi speakers found — check xiaoai_devices")
    return str(online[0]["did"])


def _mina_for(account: dict, did: str) -> MinaClient:
    devices = _device_list(account)
    return MinaClient.for_device(account, devices, did)


# -- handlers -------------------------------------------------------------------


def _handle_login(args: dict, **kwargs) -> str:
    store = _store()
    sms_code = str(args.get("sms_code") or "").strip()
    device_id = store.ensure_device_id()

    if sms_code:
        session = store.load_otp()
        if not session:
            return tool_error("No pending XiaoAi SMS verification — call xiaoai_login "
                              "first (without sms_code), then call it again with the code")
        try:
            account = finish_otp(session, sms_code)
        except RateLimited as exc:
            return tool_error(str(exc))
        except LoginError as exc:
            return tool_error(str(exc))
        store.save_auth(account)
        store.clear_otp()
        _set_session(account)
        return tool_ok({"status": "logged_in",
                        "hint": "XiaoAi speaker controls are now available"})

    # Fast path: already logged in.
    if _active_account():
        return tool_ok({"status": "already_logged_in"})

    # Silent refresh first — the normal daily path.
    account = _try_silent_refresh()
    if account:
        return tool_ok({"status": "logged_in", "via": "silent_refresh"})

    user = _secret("XIAOMI_ACCOUNT")
    password = _secret("XIAOMI_PASSWORD")
    if not user or not password:
        return tool_error(NOT_LOGGED_IN_ERROR)

    try:
        account = login_with_password(user, user, password,
                                      pass_cache=store.load_auth(),
                                      device_id=device_id,
                                      on_otp_prepare=store.save_otp)
    except OtpRequired:
        # Xiaomi sent the SMS code during the security check. The session was
        # persisted inside login_with_password's OTP prepare step; surface the
        # next step instead of blocking.
        pending = store.load_otp()
        if not pending:
            return tool_error(
                "XiaoAi sent an SMS verification code but the pending session was lost — "
                "call xiaoai_login again")
        return tool_ok({
            "status": "sms_code_sent",
            "via": pending.get("method", "Phone").lower(),
            "hint": "call xiaoai_login again with sms_code within 5 minutes",
        })
    except RateLimited as exc:
        return tool_error(str(exc))
    except LoginError as exc:
        return tool_error(str(exc))

    store.save_auth(account)
    _set_session(account)
    return tool_ok({"status": "logged_in", "via": "password"})


def _handle_devices(args: dict, **kwargs) -> str:
    try:
        account = _ensure_account()
        if not account:
            return tool_error(NOT_LOGGED_IN_ERROR)

        def op(acct):
            _device_cache["devices"] = None  # explicit refresh
            return _device_list(acct)

        devices = _run_with_refresh(op)
        # Strip the internal ``_raw`` mirror before handing the list to the model.
        public = [{k: v for k, v in d.items() if not k.startswith("_")}
                  for d in devices]
        return tool_ok({"devices": public})
    except (LoginError, MinaApiError, LookupError) as exc:
        return tool_error(str(exc))
    except Exception as exc:
        return tool_error(f"xiaoai_devices failed: {exc}")


def _validate_play_url(url: str) -> Optional[str]:
    if not url or not str(url).strip():
        return "url is required"
    url = str(url).strip()
    if len(url) > MAX_PLAY_URL_LENGTH:
        return f"url too long (max {MAX_PLAY_URL_LENGTH} characters)"
    lowered = url.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return "url must start with http:// or https://"
    return None


def _handle_play(args: dict, **kwargs) -> str:
    url = str(args.get("url") or "").strip()
    problem = _validate_play_url(url)
    if problem:
        return tool_error(problem)
    title = args.get("title")
    try:
        account = _ensure_account()
        if not account:
            return tool_error(NOT_LOGGED_IN_ERROR)

        def op(acct):
            did = resolve_did(acct, args.get("did"))
            mina = _mina_for(acct, did)
            mina.set_loop()  # before every play, per protocol facts
            played = mina.play_url(url, title)
            if not played:
                raise MinaApiError(
                    "XiaoAi refused the play command — verify the speaker can reach "
                    "the URL directly (HTTP 200, no redirect chains)")
            status = mina.status() or {}
            return {"ok": True, "did": did, "status": status, "url": url, "title": title}

        result = _run_with_refresh(op)
        return tool_ok(result)
    except (LoginError, MinaApiError, LookupError) as exc:
        return tool_error(str(exc))
    except Exception as exc:
        return tool_error(f"xiaoai_play failed: {exc}")


def _handle_say(args: dict, **kwargs) -> str:
    text = args.get("text")
    if text is None or not str(text).strip():
        return tool_error("text is required")
    text = str(text)
    if len(text) > MAX_TTS_TEXT_LENGTH:
        return tool_error(f"text too long: {len(text)} characters (max {MAX_TTS_TEXT_LENGTH})")
    try:
        account = _ensure_account()
        if not account:
            return tool_error(NOT_LOGGED_IN_ERROR)

        def op(acct):
            did = resolve_did(acct, args.get("did"))
            mina = _mina_for(acct, did)
            if not mina.tts(text):
                raise MinaApiError("XiaoAi TTS command failed")
            return {"ok": True, "did": did, "speaking": True,
                    "note": "TTS playback is not visible via xiaoai_status"}

        result = _run_with_refresh(op)
        return tool_ok(result)
    except (LoginError, MinaApiError, LookupError) as exc:
        return tool_error(str(exc))
    except Exception as exc:
        return tool_error(f"xiaoai_say failed: {exc}")


def _handle_stop(args: dict, **kwargs) -> str:
    try:
        account = _ensure_account()
        if not account:
            return tool_error(NOT_LOGGED_IN_ERROR)

        def op(acct):
            did = resolve_did(acct, args.get("did"))
            mina = _mina_for(acct, did)
            if not mina.stop():
                raise MinaApiError("XiaoAi stop command failed")
            return {"ok": True, "did": did, "stopped": True}

        result = _run_with_refresh(op)
        return tool_ok(result)
    except (LoginError, MinaApiError, LookupError) as exc:
        return tool_error(str(exc))
    except Exception as exc:
        return tool_error(f"xiaoai_stop failed: {exc}")


def _handle_status(args: dict, **kwargs) -> str:
    try:
        account = _ensure_account()
        if not account:
            return tool_error(NOT_LOGGED_IN_ERROR)

        def op(acct):
            did = resolve_did(acct, args.get("did"))
            mina = _mina_for(acct, did)
            state = mina.status()
            if state is None:
                raise MinaApiError("could not read playback status from the speaker")
            return {"did": did, **state}

        result = _run_with_refresh(op)
        return tool_ok(result)
    except (LoginError, MinaApiError, LookupError) as exc:
        return tool_error(str(exc))
    except Exception as exc:
        return tool_error(f"xiaoai_status failed: {exc}")


# -- schemas -----------------------------------------------------------------------

DID_PROPERTY = {
    "type": "string",
    "description": "Speaker device id (did). Optional: falls back to the "
                   "xiaoai_default_did setting, then the first online speaker.",
}

XIAOAI_LOGIN_SCHEMA: Dict[str, Any] = {
    "name": "xiaoai_login",
    "description": (
        "Log in to the Xiaomi/XiaoAi account (登录小爱音箱账号). Uses the "
        "xiaomi_account/xiaomi_password config secrets; tries a silent token "
        "refresh first. If Xiaomi triggers an SMS security check, a code is "
        "sent to the bound phone — call this tool again with sms_code within "
        "5 minutes (codes are never blocked on)."),
    "input_schema": {
        "type": "object",
        "properties": {
            "sms_code": {
                "type": "string",
                "description": "SMS verification code from Xiaomi (only needed "
                               "when the login triggered a security check).",
            },
        },
        "required": [],
    },
}

XIAOAI_DEVICES_SCHEMA: Dict[str, Any] = {
    "name": "xiaoai_devices",
    "description": (
        "List the XiaoAi speakers on the Xiaomi account (列出小爱音箱). "
        "Speaker-type devices only; each entry has did, name, online."),
    "input_schema": {"type": "object", "properties": {}, "required": []},
}

XIAOAI_PLAY_SCHEMA: Dict[str, Any] = {
    "name": "xiaoai_play",
    "description": (
        "Play an audio URL on a XiaoAi speaker (播放音频URL). The URL is "
        "fetched by the SPEAKER device, not this machine — it must be "
        "directly reachable by the speaker (HTTP 200, no redirect chains). "
        "http/https only."),
    "input_schema": {
        "type": "object",
        "properties": {
            "url": {"type": "string",
                    "description": "Direct http(s) URL of the audio file."},
            "did": DID_PROPERTY,
            "title": {"type": "string",
                      "description": "Optional display title for the track."},
        },
        "required": ["url"],
    },
}

XIAOAI_SAY_SCHEMA: Dict[str, Any] = {
    "name": "xiaoai_say",
    "description": (
        "Speak text on a XiaoAi speaker with the native XiaoAi voice (小爱TTS播报). "
        "Note: TTS playback is NOT visible via xiaoai_status. Max 1000 characters."),
    "input_schema": {
        "type": "object",
        "properties": {
            "text": {"type": "string",
                     "description": "Text to speak (max 1000 characters)."},
            "did": DID_PROPERTY,
        },
        "required": ["text"],
    },
}

XIAOAI_STOP_SCHEMA: Dict[str, Any] = {
    "name": "xiaoai_stop",
    "description": (
        "Stop playback on a XiaoAi speaker (停止播放). Stop is the reliable "
        "method — pause behaviour is model-dependent and has no dedicated tool."),
    "input_schema": {
        "type": "object",
        "properties": {"did": DID_PROPERTY},
        "required": [],
    },
}

XIAOAI_STATUS_SCHEMA: Dict[str, Any] = {
    "name": "xiaoai_status",
    "description": (
        "Read the playback status of a XiaoAi speaker (查询播放状态): "
        "status (idle/playing/paused/stopped), loop_type, volume."),
    "input_schema": {
        "type": "object",
        "properties": {"did": DID_PROPERTY},
        "required": [],
    },
}


TOOLS = (
    (XIAOAI_LOGIN_SCHEMA, _handle_login),
    (XIAOAI_DEVICES_SCHEMA, _handle_devices),
    (XIAOAI_PLAY_SCHEMA, _handle_play),
    (XIAOAI_SAY_SCHEMA, _handle_say),
    (XIAOAI_STOP_SCHEMA, _handle_stop),
    (XIAOAI_STATUS_SCHEMA, _handle_status),
)


def check_xiaoai_ready() -> bool:
    """Gate: available when a session exists or silent refresh can produce one.

    ``xiaoai_login`` is the one exception — it must stay callable when logged
    out (that is how the user logs in), so it registers without this gate.
    """
    try:
        return _is_logged_in()
    except Exception:
        return False


def register_tools(ctx) -> None:
    """Register the six XiaoAi tools in the ``xiaoai`` toolset via the plugin API."""
    try:
        set_settings_provider(lambda key: ctx.get_config(key, default=""))
    except Exception:
        pass
    for schema, handler in TOOLS:
        gate = None if schema["name"] == "xiaoai_login" else check_xiaoai_ready
        ctx.register_tool(
            name=schema["name"], toolset=TOOLSET, schema=schema, handler=handler,
            check_fn=gate, emoji="🔊")
