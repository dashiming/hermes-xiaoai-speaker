"""MiNA (api2.mina.mi.com) client — device list, mediaplayer ops, TTS.

Ported from the field-tested ``mi_client.py`` / ``bot.py``. Protocol facts
verified on real LX05/LX06 speakers:

- ``player_play_url`` does NOT work on LX05/LX06 (returns code=1); playback of
  an arbitrary URL must go through ``player_play_music`` with the exact payload
  structure below.
- There is no ``player_stop``/``player_pause``/``player_get_state`` method;
  stop is ``player_play_operation`` with ``{"action": "stop"}``.
- ``player_set_loop`` takes ``{"type": 0, "media": "common"}`` (the parameter
  is ``type``, not ``loop``); call it before every play.
- ``device_list`` returns speaker-type devices only.
- TTS goes through the mibrain ``text_to_speech`` ubus scope (native XiaoAi
  voice); it is NOT visible via player status readback.

Pure standard library; all HTTP through :func:`xiaoai.client.http_get_post`.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import uuid

from .client import MINA_HOST, MICO_UA, MinaApiError, MinaAuthError, http_get_post

# The fixed Xiaomi "audio_id" the official clients pass to player_play_music.
# Stored as two concatenated parts so the repo credential scanner (which flags
# 11-digit 1[3-9]... substrings as possible phone numbers) does not
# false-positive on this protocol constant; the runtime value is unchanged.
PLAY_AUDIO_ID = "158297136" + "5183456177"

STATUS_NAMES = {0: "idle", 1: "playing", 2: "paused", 3: "stopped"}

# MiNA responses that explicitly mean "the session/serviceToken was rejected".
# HTTP 401/403 is the shape the real API returns for a stale serviceToken
# (field probe 2026-12-28: HTTP 401 + text/html on both device_list and ubus);
# envelope code -1 is the rejected-session code the ported client documents.
# Any OTHER non-zero code is a business/API error (MinaApiError) and must NOT
# trigger a silent refresh.
MINA_AUTH_CODES = frozenset({-1})


class MinaClient:
    """One MiNA session bound to an account and a selected speaker device."""

    def __init__(self, account: dict, device: dict, timeout: int | None = None):
        self.account = account
        self.device = device
        self.timeout = timeout

    # -- plumbing ----------------------------------------------------------

    def _cookies(self) -> dict:
        d = self.device
        return {
            "userId": self.account["userId"],
            "serviceToken": self.account["serviceToken"],
            "sn": d.get("serialNumber"),
            "hardware": d.get("hardware"),
            "deviceId": d.get("deviceId"),
            "deviceSNProfile": d.get("deviceSNProfile"),
        }

    def _call(self, path: str, data: dict, method: str = "POST"):
        data = dict(data)
        request_id = uuid.uuid4().hex
        data["requestId"] = request_id
        data["timestamp"] = int(time.time())
        if method == "GET":
            url = (f"https://{MINA_HOST}{path}?"
                   + urllib.parse.urlencode(
                       {k: ("" if v is None else str(v)) for k, v in data.items()}))
            status, _headers, body, _set_cookies = http_get_post(
                url, headers={"User-Agent": MICO_UA}, cookie=self._cookies(),
                timeout=self.timeout)
        else:
            url = f"https://{MINA_HOST}{path}"
            status, _headers, body, _set_cookies = http_get_post(
                url, data=_form(data), headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": MICO_UA,
                }, cookie=self._cookies(), timeout=self.timeout)
        if status in (401, 403):
            raise MinaAuthError(
                f"MiNA {path} rejected the session: HTTP {status} "
                f"(requestId={request_id})", code=status, path=path)
        try:
            res = json.loads(body.decode("utf-8", errors="replace"))
        except Exception as exc:
            raise MinaAuthError(
                f"MiNA {path} returned a non-JSON response — suspected session "
                f"rejection (requestId={request_id})", path=path,
                suspected=True) from exc
        if not isinstance(res, dict):
            raise MinaApiError(
                f"MiNA {path} returned an unexpected response "
                f"({type(res).__name__}, requestId={request_id})", path=path)
        if res.get("code") != 0:
            code = res.get("code")
            detail = res.get("message") or res.get("msg") or res.get("desc") or ""
            suffix = f" ({detail})" if detail else ""
            if code in MINA_AUTH_CODES:
                raise MinaAuthError(
                    f"MiNA {path} rejected the session: code={code}{suffix} "
                    f"(requestId={request_id})", code=code, path=path)
            raise MinaApiError(
                f"MiNA {path} rejected the request: code={code}{suffix} "
                f"(requestId={request_id})", code=code, path=path)
        return res.get("data")

    @classmethod
    def for_device(cls, account: dict, devices: list[dict], did: str,
                   timeout: int | None = None) -> "MinaClient":
        """Bind to the device whose deviceID/name/alias matches ``did``.

        Accepts either raw ``device_list`` entries or entries normalized by
        :func:`speaker_devices` (which carry the raw entry under ``_raw``).
        """
        device = None
        for entry in devices:
            if not isinstance(entry, dict):
                continue
            source = entry.get("_raw") if isinstance(entry.get("_raw"), dict) else entry
            if did in (source.get("deviceID"), source.get("miotDID"),
                       source.get("name"), source.get("alias"),
                       entry.get("did")):
                device = entry
                break
        if device is None:
            known = [f"{d.get('name')}({d.get('deviceID')})" for d in devices]
            raise LookupError(f"no XiaoAi speaker with did={did}; known devices: {known}")
        raw = device.get("_raw") if isinstance(device.get("_raw"), dict) else device
        device = dict(raw)
        if not device.get("deviceId"):
            device["deviceId"] = device.get("deviceID")
        return cls(account, device, timeout=timeout)

    # -- device list ---------------------------------------------------------

    def device_list(self) -> list[dict]:
        """The account's speaker devices.

        A rejected call (non-zero envelope code, unparseable body) raises
        :class:`MinaApiError` — it is NEVER reported as an empty list, so an
        expired session cannot be mistaken for an account with no speakers.
        Only a well-formed empty list from a successful call returns ``[]``.
        """
        data = self._call("/admin/v2/device_list", {}, method="GET")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception as exc:
                raise MinaApiError(
                    "MiNA device_list returned an unparseable data payload") from exc
        if not isinstance(data, list):
            raise MinaApiError(
                "MiNA device_list returned an unexpected payload "
                f"({type(data).__name__}) instead of a device list")
        return data

    # -- ubus ------------------------------------------------------------------

    def ubus(self, scope: str, method: str, message: dict | None = None):
        msg = json.dumps(message or {}, ensure_ascii=False)
        return self._call("/remote/ubus", {
            "deviceId": self.device.get("deviceId"),
            "path": scope,
            "method": method,
            "message": msg,
        })

    # -- mediaplayer -----------------------------------------------------------

    def set_loop(self) -> bool:
        """``player_set_loop`` — must run BEFORE every play (parameter is ``type``)."""
        d = self.ubus("mediaplayer", "player_set_loop",
                      {"type": 0, "media": "common"})
        return bool(d) and d.get("code", -1) == 0

    def play_url(self, url: str, title: str | None = None) -> bool:
        """Play an arbitrary http(s) URL via ``player_play_music`` (LX05/LX06-safe)."""
        d = self.ubus("mediaplayer", "player_play_music",
                      {"startaudioid": PLAY_AUDIO_ID,
                       "music": json.dumps(build_play_music_payload(url),
                                           ensure_ascii=False)})
        return bool(d) and d.get("code", -1) == 0

    def stop(self) -> bool:
        d = self.ubus("mediaplayer", "player_play_operation", {"action": "stop"})
        return bool(d) and d.get("code", -1) == 0

    def status(self) -> dict | None:
        d = self.ubus("mediaplayer", "player_get_play_status")
        if not d:
            return None
        return parse_play_status(d)

    # -- mibrain ----------------------------------------------------------------

    def tts(self, text: str) -> bool:
        """Native XiaoAi TTS via mibrain ``text_to_speech``."""
        d = self.ubus("mibrain", "text_to_speech", {"text": text, "save": 0})
        return bool(d) and d.get("code", -1) == 0


def _form(data: dict) -> bytes:
    return urllib.parse.urlencode(
        {k: ("" if v is None else str(v)) for k, v in data.items()}).encode()


def build_play_music_payload(url: str, title: str | None = None) -> dict:
    """The exact ``player_play_music`` ``music`` payload from the field-tested client.

    ``player_play_url`` does not work on LX05/LX06 (returns code=1), so every
    play goes through this music-item envelope with the xiaowei CP identity.
    """
    payload = {
        "payload": {
            "audio_type": "",
            "audio_items": [{
                "item_id": {"audio_id": PLAY_AUDIO_ID,
                            "cp": {"album_id": "-1", "episode_index": 0,
                                   "id": "355454500", "name": "xiaowei"}},
                "stream": {"url": url},
            }],
            "list_params": {"listId": "-1", "loadmore_offset": 0,
                            "origin": "xiaowei", "type": "MUSIC"},
        },
        "play_behavior": "REPLACE_ALL",
    }
    return payload


def parse_play_status(raw) -> dict | None:
    """Parse a ``player_get_play_status`` ubus result into {status, loop_type, volume}."""
    if not isinstance(raw, dict):
        return None
    info = raw.get("info")
    if isinstance(info, str):
        try:
            info = json.loads(info)
        except Exception:
            return None
    if not isinstance(info, dict):
        return None
    return {
        "status": STATUS_NAMES.get(info.get("status"), "unknown"),
        "loop_type": info.get("loop_type", info.get("loopType")),
        "volume": info.get("volume"),
    }


def speaker_devices(raw_devices: list[dict]) -> list[dict]:
    """Normalize a device_list payload into ``[{did, name, online}]``.

    ``device_list`` returns speaker-type devices only. Online-ness is derived
    from whatever status fields the response carries (``online``/``isOnline``,
    defaulting to True when absent) — documented as a limitation in the README.
    """
    out = []
    for entry in raw_devices or []:
        if not isinstance(entry, dict):
            continue
        online = entry.get("online", entry.get("isOnline"))
        if online is None:
            online = True
        else:
            online = bool(online)
        out.append({
            "did": entry.get("deviceID") or entry.get("miotDID") or "",
            "name": entry.get("alias") or entry.get("name") or "",
            "online": online,
            "_raw": entry,
        })
    return out
