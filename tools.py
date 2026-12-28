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
    MinaAuthError,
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


class DataDirUnavailable(Exception):
    """The plugin data directory is not available — refusing to store tokens elsewhere."""


def _data_dir() -> Any:
    """Plugin data dir via the public API.

    When the data dir is unavailable the plugin must NOT fall back to a
    temporary folder: session tokens written there would vanish on restart and
    leak the wrong lifetime expectations. Callers catch :class:`DataDirUnavailable`
    and surface a clean error instead.
    """
    try:
        from plugins.plugin_storage import plugin_data_dir
        return plugin_data_dir("xiaoai-speaker")
    except Exception as exc:
        raise DataDirUnavailable(
            f"plugin data directory unavailable: {exc}") from exc


def _store() -> TokenStore:
    return TokenStore(_data_dir())


# -- session state (module-level; in-memory only, no disk beyond TokenStore) ----

_session: dict = {"account": None, "retried": False, "refresh_exhausted": False}
_device_cache: dict = {"devices": None, "fetched_at": 0.0}


def _set_session(account: Optional[dict]) -> None:
    _session["account"] = account
    _session["retried"] = False
    _session["refresh_exhausted"] = False
    if account is None:
        _device_cache["devices"] = None


def _mark_refresh_exhausted() -> None:
    """Record that the cached passToken can no longer buy a fresh serviceToken.

    The session is presumed dead from here on: the gate drops the gated tools
    (``_is_logged_in`` returns False) and every handler skips the silent
    refresh, so ``xiaoai_login`` — which stays ungated — is where the recovery
    chain runs again. The stored auth is kept untouched.
    """
    _session["retried"] = True
    _session["refresh_exhausted"] = True
    _device_cache["devices"] = None


def _active_account() -> Optional[dict]:
    """The cached session account, when one exists.

    Memory first, then the data dir. Note this answers only "do we have a
    session?" — whether it is still accepted is what the recovery chain and
    the refresh-exhausted flag are for.
    """
    if _session["account"]:
        return _session["account"]
    auth = _store().load_auth()
    if auth.get("serviceToken"):
        _session["account"] = auth
        return auth
    return None


def _is_logged_in() -> bool:
    """check_fn body: True when a session exists that Xiaomi is expected to accept.

    Once the silent refresh has failed for the current session (``refresh_
    exhausted``) the session is presumed dead: the gate drops the gated tools
    so the model calls ``xiaoai_login``, which then runs the recovery chain
    (silent refresh once → password login). A session is never reported
    logged-in after its refresh has been exhausted — that false "already
    logged in" state is what used to make ``xiaoai_login`` skip recovery.
    """
    if _session.get("refresh_exhausted"):
        return False
    try:
        if _active_account():
            return True
        auth = _store().load_auth()
    except DataDirUnavailable:
        return False
    return bool((auth.get("pass") or {}).get("passToken"))


def tool_error(message: str) -> str:
    """Tool error envelope (same JSON shape as core's ``tools.registry.tool_error``)."""
    return json.dumps({"error": str(message)}, ensure_ascii=False)


def tool_ok(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _storage_error(exc: Exception) -> str:
    """Clean error when the plugin data dir is unavailable.

    Tokens are NEVER written to a temporary folder: they would silently vanish
    on restart and misreport session lifetime. Fix the storage, then retry.
    """
    return tool_error(
        "XiaoAi plugin data directory is unavailable — session tokens are not "
        f"written to a temporary folder ({exc}). Restore the plugin data dir "
        "and call xiaoai_login again")


# -- account plumbing -----------------------------------------------------------


def _try_silent_refresh() -> Optional[dict]:
    """Silent refresh with at most one attempt; returns the new account or None.

    On success the session is stored and every per-session flag (including
    ``refresh_exhausted``) is cleared, so a recovered session behaves like a
    fresh one.
    """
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
    """Active account, refreshing silently once when the token is stale.

    The refresh is attempted at most once per rejection: once the refresh has
    failed (``refresh_exhausted``), handlers surface the error instead of
    hammering the refresh — ``xiaoai_login`` is where recovery runs again.
    """
    if _session.get("refresh_exhausted"):
        return _active_account()
    account = _active_account()
    if account:
        return account
    account = _try_silent_refresh()
    if account:
        return account
    return None


def _run_with_refresh(operation: Callable[[dict], Any]) -> Any:
    """Run ``operation(account)``; on a rejected session refresh once and retry.

    Only a CONFIRMED or SUSPECTED session rejection retries after one silent
    token refresh:

    - ``MinaAuthError`` — MiNA rejected the session (HTTP 401/403, the
      rejected-session envelope code, or a non-JSON body marked
      ``suspected=True``); includes a rejected ``device_list`` discovery.
    - ``LoginError`` — client-side account/token failure.

    A plain ``MinaApiError`` (business/API error code, malformed payload) is
    reported as-is and NEVER spends the silent refresh, and a ``LookupError``
    (unknown did in a VALID list, or a valid list with no online speaker) is
    not a session problem either. Discovery is part of the retried operation,
    so a selected/default speaker whose lookup was rejected recovers too. When
    the refresh fails the flag is set so no further handler tries it, and the
    next ``xiaoai_login`` call runs the full recovery chain (refresh once →
    password login).
    """
    account = _ensure_account()
    if not account:
        raise LoginError(NOT_LOGGED_IN_ERROR)
    try:
        return operation(account)
    except LookupError:
        raise
    except (MinaAuthError, LoginError):
        if _session["retried"] or _session.get("refresh_exhausted"):
            raise
        _session["retried"] = True
        refreshed = _try_silent_refresh()
        if not refreshed:
            _mark_refresh_exhausted()
            raise
        return operation(refreshed)


def _password_login() -> tuple[Optional[dict], Optional[str]]:
    """Full password login via the configured secrets.

    Returns ``(account, None)`` on success, or ``(None, outcome)`` where
    ``outcome`` is the tool JSON envelope to return to the model — an error,
    or the ``sms_code_sent`` status when the security check dispatched a code
    (the caller comes back with ``sms_code``).
    """
    user = _secret("XIAOMI_ACCOUNT")
    password = _secret("XIAOMI_PASSWORD")
    if not user or not password:
        return None, tool_error(NOT_LOGGED_IN_ERROR)
    store = _store()
    try:
        account = login_with_password(user, user, password,
                                      pass_cache=store.load_auth(),
                                      device_id=store.ensure_device_id(),
                                      on_otp_prepare=store.save_otp)
    except OtpRequired:
        pending = store.load_otp()
        if not pending:
            return None, tool_error(
                "XiaoAi sent an SMS verification code but the pending session was lost — "
                "call xiaoai_login again")
        return None, tool_ok({
            "status": "sms_code_sent",
            "via": pending.get("method", "Phone").lower(),
            "hint": "call xiaoai_login again with sms_code within 5 minutes",
        })
    except RateLimited as exc:
        return None, tool_error(str(exc))
    except LoginError as exc:
        return None, tool_error(str(exc))
    store.save_auth(account)
    _set_session(account)
    return account, None


def _recover_session() -> tuple[Optional[dict], Optional[str]]:
    """Recover from a rejected/expired session: refresh the token ONCE, then password login.

    This is the exact order the review asked for: the session was rejected →
    try the silent refresh once → refresh fails → password login. The refresh
    runs EXACTLY once per recovery: when ``_try_silent_refresh`` fails the
    ``refresh_exhausted`` flag is set before falling through to the password
    login, so neither this chain nor any handler will attempt the refresh
    again until a successful login clears it (via :func:`_set_session`).

    Returns ``(account, via)`` when a fresh session exists (``via`` is
    ``"silent_refresh"`` or ``"password"``), or ``(None, outcome)`` where
    ``outcome`` is the tool JSON envelope to return — an error, or the
    ``sms_code_sent`` status from the password login's security check.
    """
    refreshed = _try_silent_refresh()
    if refreshed:
        return refreshed, "silent_refresh"
    _mark_refresh_exhausted()  # the refresh is spent; don't try it again per-call
    account, outcome = _password_login()
    if account:
        return account, "password"
    return None, outcome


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


class NoSpeakersError(LookupError):
    """A VALID device list exists but has no online XiaoAi speaker.

    Not a session problem: the refresh retry must not be spent on it.
    """


def _device_list(account: dict) -> list[dict]:
    """The account's normalized speaker list (memory cache, ~5 minutes).

    Only a SUCCESSFUL ``device_list`` call writes the cache — including a
    genuine empty list, which is a valid server answer. A discovery FAILURE
    (``MinaAuthError`` / ``MinaApiError``) raises and leaves the cache
    untouched, so the next attempt re-requests the real device list instead
    of reading a failure off the cache.
    """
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
        raise NoSpeakersError(
            "no online XiaoAi speakers found — check xiaoai_devices")
    return str(online[0]["did"])


def _mina_for(account: dict, did: str) -> MinaClient:
    devices = _device_list(account)
    return MinaClient.for_device(account, devices, did)


# -- handlers -------------------------------------------------------------------


def _handle_login(args: dict, **kwargs) -> str:
    try:
        return _handle_login_inner(args)
    except DataDirUnavailable as exc:
        return _storage_error(exc)


def _handle_login_inner(args: dict, **kwargs) -> str:
    store = _store()
    sms_code = str(args.get("sms_code") or "").strip()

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

    # Fast path: already logged in with a session Xiaomi has not rejected.
    # A cached session whose silent refresh was already spent (``refresh_
    # exhausted``) is one Xiaomi rejected — never report it as usable.
    if _active_account() and not _session.get("refresh_exhausted"):
        return tool_ok({"status": "already_logged_in"})

    # Session expired or was rejected: try the silent refresh ONCE, then fall
    # back to the password login. Never report "already logged in" for a
    # session Xiaomi will not accept.
    account, outcome = _recover_session()
    if account:
        return tool_ok({"status": "logged_in", "via": outcome})
    return outcome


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
    except DataDirUnavailable as exc:
        return _storage_error(exc)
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
    except DataDirUnavailable as exc:
        return _storage_error(exc)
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
    except DataDirUnavailable as exc:
        return _storage_error(exc)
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
    except DataDirUnavailable as exc:
        return _storage_error(exc)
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
    except DataDirUnavailable as exc:
        return _storage_error(exc)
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
    "parameters": {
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
    "parameters": {"type": "object", "properties": {}, "required": []},
}

XIAOAI_PLAY_SCHEMA: Dict[str, Any] = {
    "name": "xiaoai_play",
    "description": (
        "Play an audio URL on a XiaoAi speaker (播放音频URL). The URL is "
        "fetched by the SPEAKER device, not this machine — it must be "
        "directly reachable by the speaker (HTTP 200, no redirect chains). "
        "http/https only."),
    "parameters": {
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
    "parameters": {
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
    "parameters": {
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
    "parameters": {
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
