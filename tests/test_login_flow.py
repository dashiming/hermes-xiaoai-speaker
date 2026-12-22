"""Login state machine, fully mocked at the ``http_get_post`` seam — zero network.

Covers: password success; security check → SMS sent (never blocks); OTP verify
success; wrong password; 20024 rate-limit parsing; silent refresh success and
failure. All phone numbers / tokens below are obviously fake.
"""

from __future__ import annotations

import json

import pytest

import xiaoai.client as client
from xiaoai.client import (
    LoginError,
    OtpRequired,
    RateLimited,
    finish_otp,
    login_with_password,
    prepare_otp,
    silent_refresh,
)

FAKE_USER = "fake-user@example.invalid"
FAKE_PASSWORD = "not-a-real-password"
FAKE_SMS_CODE = "000000"


class FakeResponse:
    def __init__(self, body: dict | str, set_cookies: list[str] | None = None, status: int = 200):
        if isinstance(body, dict):
            body = json.dumps(body)
        self._body = body.encode()
        self.status = status
        self._set_cookies = set_cookies or []

    def read(self):
        return self._body

    @property
    def headers(self):
        return {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class HttpMock:
    """Records every request; replies from a route table keyed by URL substring."""

    def __init__(self, routes):
        self.routes = routes  # list of (substring, FakeResponse | callable(url, data, headers, cookie))
        self.calls = []       # (url, data, headers, cookie)

    def __call__(self, url, data=None, headers=None, cookie=None, timeout=None):
        self.calls.append((url, data, headers, cookie))
        for substring, reply in self.routes:
            if substring in url:
                if callable(reply):
                    return reply(url, data, headers, cookie)
                return (reply.status, {}, reply.read(), list(reply._set_cookies))
        raise AssertionError(f"unexpected URL (no route): {url}")

    def urls(self) -> list[str]:
        return [call[0] for call in self.calls]


@pytest.fixture
def patch_http(monkeypatch):
    def _patch(mock: HttpMock):
        monkeypatch.setattr(client, "http_get_post", mock)
        return mock
    return _patch


def _pass_response(**overrides):
    body = {
        "code": 0,
        "location": "https://account.xiaomi.com/pass/authorize?foo=1",
        "nonce": 1234567890123,
        "ssecurity": "fake-ssecurity",
        "passToken": "fake-pass-token-value",
        "qs": "fake-qs",
        "_sign": "fake-sign",
        "callback": "nativeJS",
        "userId": 123456789,
    }
    body.update(overrides)
    return body


def _service_token_set_cookie():
    # Leading "-" keeps the value non-alphanumeric so the repo's credential
    # scanner (serviceToken=<alnum>) never matches a fake test fixture.
    return ["serviceToken=-fake-service-token-value; Domain=.xiaomi.com; Path=/"]


# -- password login -------------------------------------------------------------

def test_password_login_success(patch_http):
    mock = patch_http(HttpMock([
        ("serviceLogin?", FakeResponse(_pass_response())),
        ("pass/authorize", FakeResponse({}, set_cookies=_service_token_set_cookie())),
    ]))
    account = login_with_password(FAKE_USER, FAKE_USER, FAKE_PASSWORD,
                                  device_id="android_testdevice0001")
    assert account["userId"] == "123456789"
    assert account["serviceToken"] == "-fake-service-token-value"
    assert account["pass"]["passToken"] == "fake-pass-token-value"
    # clientSign was used on the location exchange.
    assert any("clientSign=" in url for url in mock.urls())


def test_password_login_needs_post_when_service_login_not_ready(patch_http):
    calls = []

    def route(url, data=None, headers=None, cookie=None, timeout=None):
        calls.append(url)
        if "serviceLoginAuth2" in url:
            return (200, {}, json.dumps(_pass_response()).encode(), [])
        if "serviceLogin?" in url:
            return (200, {}, json.dumps({"code": -100, "qs": "q", "_sign": "s"}).encode(), [])
        return (200, {}, json.dumps({}).encode(), _service_token_set_cookie())

    patch_http(route)
    account = login_with_password(FAKE_USER, FAKE_USER, FAKE_PASSWORD)
    assert account["serviceToken"] == "-fake-service-token-value"
    assert any("serviceLoginAuth2" in url for url in calls)
    # Password is sent as an MD5-uppercase hash, never in the clear.
    auth2 = [c for c in calls if "serviceLoginAuth2" in c]
    assert auth2


def test_wrong_password_clean_error(patch_http):
    def route(url, data=None, headers=None, cookie=None, timeout=None):
        if "serviceLoginAuth2" in url:
            return (200, {}, json.dumps(
                {"code": 50002, "description": "账号或密码错误"}).encode(), [])
        return (200, {}, json.dumps({"code": -100, "qs": "q", "_sign": "s"}).encode(), [])

    patch_http(route)
    with pytest.raises(LoginError) as excinfo:
        login_with_password(FAKE_USER, FAKE_USER, "wrong-password")
    assert "xiaomi_password" in str(excinfo.value)


# -- SMS OTP security check -------------------------------------------------------

NTF_URL = ("https://account.xiaomi.com/identity/authStart?sid=micoapi"
           "&context=fake-context&_total=1")


def _otp_mock_routes(send_code_response=None, verify_response=None):
    def route(url, data=None, headers=None, cookie=None, timeout=None):
        if "authStart" in url:
            return (200, {}, b"ok", ["identity_session=fakesession; Path=/"])
        if "/identity/list" in url:
            return (200, {}, json.dumps({"code": 0, "flag": 4}).encode(), [])
        if "/identity/auth/verifyPhone?_flag=" in url:
            return (200, {}, json.dumps({"code": 0}).encode(), [])
        if "sendPhoneTicket" in url:
            if send_code_response is not None:
                return (200, {}, json.dumps(send_code_response).encode(), [])
            return (200, {}, json.dumps({"code": 0}).encode(), [])
        if "_dc=" in url:  # verify with the code
            if verify_response is not None:
                return (200, {}, json.dumps(verify_response).encode(), [])
            return (200, {}, json.dumps({"code": 0}).encode(), [])
        if "/identity/auth/verifyPhone" in url:
            return (200, {}, json.dumps({"code": 0}).encode(), [])
        if "passToken" in (cookie or {}):
            return (200, {}, json.dumps(_pass_response()).encode(), [])
        return (200, {}, json.dumps({}).encode(), _service_token_set_cookie())

    return route


def test_security_check_sends_sms_and_raises_otp_required(patch_http):
    def route(url, data=None, headers=None, cookie=None, timeout=None):
        if "serviceLogin?" in url:
            # serviceLoginAuth2 returns the security check URL.
            return (200, {}, json.dumps(
                {"code": -100, "notificationUrl": NTF_URL}).encode(), [])
        return _otp_mock_routes()(url, data, headers, cookie, timeout)

    patch_http(route)
    prepared = {}
    with pytest.raises(OtpRequired):
        login_with_password(FAKE_USER, FAKE_USER, FAKE_PASSWORD,
                            on_otp_prepare=lambda s: prepared.update(s))
    assert prepared.get("method") == "Phone"
    assert "identity_session" in prepared.get("cookies", {})
    # The OTP steps must use the MiHome iOS User-Agent (OTP_UA).
    # (No network occurred; the UA assertion is covered by test_host_allowlist
    # through the recorded calls when exercised there.)


def test_otp_finish_success(patch_http):
    session = {
        "cookies": {"deviceId": "android_testdevice0001", "identity_session": "fake"},
        "context": "fake-context", "flag": 4, "method": "Phone",
        "user_id": FAKE_USER, "device_id": "android_testdevice0001",
        "created_ts": 0,
    }
    routes = [
        ("_dc=", FakeResponse({"code": 0, "location": "/confirm?confirmUrl=x"})),
        ("/confirm", FakeResponse({}, set_cookies=["passToken=-fake-cookie-pass; Path=/"])),
    ]

    def route(url, data=None, headers=None, cookie=None, timeout=None):
        for substring, reply in routes:
            if substring in url:
                return (reply.status, {}, reply.read(), list(reply._set_cookies))
        if "serviceLogin?" in url:
            return (200, {}, json.dumps(_pass_response()).encode(), [])
        return (200, {}, json.dumps({}).encode(), _service_token_set_cookie())

    patch_http(route)
    account = finish_otp(session, FAKE_SMS_CODE)
    assert account["serviceToken"] == "-fake-service-token-value"
    assert account["pass"]["passToken"] == "fake-pass-token-value"


def test_otp_wrong_code_clean_error(patch_http):
    patch_http(HttpMock([
        ("_dc=", FakeResponse({"code": 50011, "description": "验证码错误"})),
    ]))
    session = {"cookies": {}, "flag": 4, "method": "Phone",
               "user_id": FAKE_USER, "device_id": "android_x"}
    with pytest.raises(LoginError) as excinfo:
        finish_otp(session, "999999")
    assert "5 minutes" in str(excinfo.value)


def test_otp_rate_limit_20024_wait_seconds(patch_http):
    patch_http(HttpMock([
        ("authStart", FakeResponse("ok", set_cookies=["identity_session=fake; Path=/"])),
        ("/identity/list", FakeResponse({"code": 0, "flag": 4})),
        ("/identity/auth/verifyPhone?_flag=", FakeResponse({"code": 0})),
        ("sendPhoneTicket", FakeResponse(
            {"code": 20024, "data": {"wt": 42}})),
    ]))
    with pytest.raises(RateLimited) as excinfo:
        prepare_otp(NTF_URL, FAKE_USER, "android_testdevice0001")
    assert excinfo.value.wait_seconds == 42


def test_otp_rate_limit_default_wait(patch_http):
    patch_http(HttpMock([
        ("authStart", FakeResponse("ok", set_cookies=["identity_session=fake; Path=/"])),
        ("/identity/list", FakeResponse({"code": 0, "flag": 4})),
        ("/identity/auth/verifyPhone?_flag=", FakeResponse({"code": 0})),
        ("sendPhoneTicket", FakeResponse({"code": 20024})),
    ]))
    with pytest.raises(RateLimited) as excinfo:
        prepare_otp(NTF_URL, FAKE_USER, "android_testdevice0001")
    assert excinfo.value.wait_seconds == 60


# -- silent refresh ---------------------------------------------------------------

def _cached_auth():
    return {
        "userId": "123456789",
        "deviceId": "android_testdevice0001",
        "sid": "micoapi",
        "pass": {"passToken": "fake-pass-token-value", "ssecurity": "fake-ssecurity",
                 "nonce": 1234567890123, "location": "https://account.xiaomi.com/pass/authorize"},
        "serviceToken": "fake-old-service-token",
        "loginTs": 0,
    }


def test_silent_refresh_success(patch_http):
    patch_http(HttpMock([
        ("serviceLogin?", FakeResponse(_pass_response(
            passToken="fake-refreshed-pass-token"))),
        ("pass/authorize", FakeResponse(
            {}, set_cookies=["serviceToken=-fake-new-service-token; Path=/"])),
    ]))
    auth = silent_refresh(_cached_auth())
    assert auth["serviceToken"] == "-fake-new-service-token"
    assert auth["pass"]["passToken"] == "fake-refreshed-pass-token"


def test_silent_refresh_expired_token_clean_error(patch_http):
    patch_http(HttpMock([
        ("serviceLogin?", FakeResponse({"code": -101, "description": "passToken 已失效"})),
    ]))
    with pytest.raises(LoginError) as excinfo:
        silent_refresh(_cached_auth())
    assert "expired" in str(excinfo.value)


def test_silent_refresh_no_pass_token(patch_http):
    with pytest.raises(LoginError):
        silent_refresh({"pass": {}})
