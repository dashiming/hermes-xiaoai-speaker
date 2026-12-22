"""MiNA payloads: play_music exactness, set_loop-before-play ordering, stop,
status parsing, device_list parsing — all mocked, zero network."""

from __future__ import annotations

import json

import pytest

import xiaoai.mina as mina_mod
from xiaoai.mina import (
    PLAY_AUDIO_ID,
    MinaClient,
    build_play_music_payload,
    parse_play_status,
    speaker_devices,
)

ACCOUNT = {
    "userId": "123456789",
    "deviceId": "android_testdevice0001",
    "serviceToken": "fake-service-token-value",
    "pass": {"passToken": "fake-pass-token-value"},
}
DEVICES = [
    {"deviceID": "did-bedroom", "alias": "Bedroom Speaker", "name": "LX06",
     "serialNumber": "SN0001", "hardware": "lx06", "deviceSNProfile": "prof1"},
    {"deviceID": "did-living", "alias": "Living Room", "name": "LX05",
     "serialNumber": "SN0002", "hardware": "lx05"},
]


class UbusMock:
    """Records (scope, method, message) calls and replies canned results."""

    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    def __call__(self, scope, method, message=None):
        self.calls.append((scope, method, message))
        key = f"{scope}/{method}"
        if key in self.replies:
            return self.replies[key]
        return {"code": 0}


def _client(monkeypatch, replies=None):
    client = MinaClient(ACCOUNT, dict(DEVICES[0], deviceId=DEVICES[0]["deviceID"]))
    mock = UbusMock(replies)
    monkeypatch.setattr(client, "ubus", mock)
    return client, mock


# -- play payload ---------------------------------------------------------------

def test_play_music_payload_structurally_exact():
    payload = build_play_music_payload("https://example.invalid/a.mp3")
    expected = {
        "payload": {
            "audio_type": "",
            "audio_items": [{
                "item_id": {"audio_id": PLAY_AUDIO_ID,
                            "cp": {"album_id": "-1", "episode_index": 0,
                                   "id": "355454500", "name": "xiaowei"}},
                "stream": {"url": "https://example.invalid/a.mp3"},
            }],
            "list_params": {"listId": "-1", "loadmore_offset": 0,
                            "origin": "xiaowei", "type": "MUSIC"},
        },
        "play_behavior": "REPLACE_ALL",
    }
    assert payload == expected
    assert PLAY_AUDIO_ID == "158297136" + "5183456177"


def test_play_music_ubus_call_shape(monkeypatch):
    client, mock = _client(monkeypatch)
    client.play_url("https://example.invalid/a.mp3")
    assert len(mock.calls) == 1
    scope, method, message = mock.calls[0]
    assert scope == "mediaplayer"
    assert method == "player_play_music"
    assert message["startaudioid"] == PLAY_AUDIO_ID
    music = json.loads(message["music"])
    assert music["payload"]["audio_items"][0]["stream"]["url"] == "https://example.invalid/a.mp3"
    assert music["play_behavior"] == "REPLACE_ALL"


def test_set_loop_before_play(monkeypatch):
    """Protocol fact: player_set_loop {type:0, media:common} runs BEFORE every play."""
    client, mock = _client(monkeypatch)
    client.set_loop()
    assert mock.calls[-1] == ("mediaplayer", "player_set_loop",
                              {"type": 0, "media": "common"})
    # The play handler in tools.py enforces ordering; here assert the loop
    # payload parameter is ``type`` (not ``loop``).
    params = mock.calls[-1][2]
    assert "type" in params and "loop" not in params


def test_full_play_sequence_order(monkeypatch):
    """set_loop then play_music, in that order, as the tools layer issues them."""
    order = []

    class SeqMock(UbusMock):
        def __call__(self, scope, method, message=None):
            order.append(method)
            return {"code": 0}

    client = MinaClient(ACCOUNT, dict(DEVICES[0], deviceId=DEVICES[0]["deviceID"]))
    monkeypatch.setattr(client, "ubus", SeqMock())
    client.set_loop()
    client.play_url("https://example.invalid/a.mp3")
    assert order == ["player_set_loop", "player_play_music"]


# -- stop -------------------------------------------------------------------------

def test_stop_operation_payload(monkeypatch):
    client, mock = _client(monkeypatch, {"mediaplayer/player_play_operation": {"code": 0}})
    assert client.stop() is True
    scope, method, message = mock.calls[0]
    assert scope == "mediaplayer"
    assert method == "player_play_operation"
    assert message == {"action": "stop"}


def test_stop_failure_returns_false(monkeypatch):
    client, mock = _client(monkeypatch, {"mediaplayer/player_play_operation": None})
    assert client.stop() is False


# -- status -----------------------------------------------------------------------

def test_status_parsing_and_mapping(monkeypatch):
    client, mock = _client(monkeypatch, {
        "mediaplayer/player_get_play_status":
            {"code": 0, "info": json.dumps({"status": 1, "loop_type": 0, "volume": 55})},
    })
    state = client.status()
    assert state == {"status": "playing", "loop_type": 0, "volume": 55}


def test_status_dict_info():
    parsed = parse_play_status({"info": {"status": 3, "loop_type": 1, "volume": 20}})
    assert parsed == {"status": "stopped", "loop_type": 1, "volume": 20}


def test_status_unknown_code_maps_unknown():
    parsed = parse_play_status({"info": {"status": 99, "volume": 10}})
    assert parsed["status"] == "unknown"


def test_status_garbage_returns_none():
    assert parse_play_status({"info": "not-json"}) is None
    assert parse_play_status(None) is None
    assert parse_play_status({"info": 5}) is None


# -- device list --------------------------------------------------------------------

def test_speaker_devices_normalization():
    devices = speaker_devices(DEVICES)
    assert devices == [
        {"did": "did-bedroom", "name": "Bedroom Speaker", "online": True,
         "_raw": DEVICES[0]},
        {"did": "did-living", "name": "Living Room", "online": True,
         "_raw": DEVICES[1]},
    ]


def test_speaker_devices_online_flag_respected():
    devices = speaker_devices([
        {"deviceID": "d1", "alias": "a", "online": False},
        {"deviceID": "d2", "name": "b", "isOnline": True},
    ])
    assert devices[0]["online"] is False
    assert devices[1]["online"] is True


def test_for_device_binds_matching_did():
    client = MinaClient.for_device(ACCOUNT, DEVICES, "did-living")
    assert client.device["deviceId"] == "did-living"


def test_for_device_unknown_did_raises(monkeypatch):
    with pytest.raises(LookupError):
        MinaClient.for_device(ACCOUNT, DEVICES, "did-nope")


def test_ubus_request_envelope(monkeypatch):
    """The ubus wire call carries deviceId/path/method/message plus requestId/timestamp."""
    captured = {}

    # Intercept at the HTTP seam: requestId/timestamp are added by _call.
    def fake_http(url, data=None, headers=None, cookie=None, timeout=None):
        captured["url"] = url
        captured["form"] = data
        return (200, {}, json.dumps({"code": 0, "data": {}}).encode(), [])

    monkeypatch.setattr(mina_mod, "http_get_post", fake_http)
    client = MinaClient(ACCOUNT, dict(DEVICES[0], deviceId=DEVICES[0]["deviceID"]))
    client.ubus("mediaplayer", "player_get_play_status")
    assert captured["url"] == "https://api2.mina.mi.com/remote/ubus"
    from urllib.parse import parse_qs
    data = {k: v[0] for k, v in parse_qs(captured["form"].decode()).items()}
    assert data["path"] == "mediaplayer"
    assert data["method"] == "player_get_play_status"
    assert data["deviceId"] == DEVICES[0]["deviceID"]
    assert json.loads(data["message"]) == {}
    assert data["requestId"] and data["timestamp"]


def test_tts_payload(monkeypatch):
    client, mock = _client(monkeypatch, {"mibrain/text_to_speech": {"code": 0}})
    assert client.tts("你好") is True
    scope, method, message = mock.calls[0]
    assert scope == "mibrain"
    assert method == "text_to_speech"
    assert message == {"text": "你好", "save": 0}
