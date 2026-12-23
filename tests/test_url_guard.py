"""Cookie-exit guards: allowlist validation, redirect hops, server-returned URLs.

Covers the review's security fix (the most important one): session cookies may
ONLY leave toward Xiaomi hosts over HTTPS. Three exit points are exercised:

1. the request URL itself (:func:`ensure_xiaomi_url` via ``http_get_post``),
2. every redirect hop (:class:`_XiaomiRedirectHandler.redirect_request`),
3. addresses returned inside server replies (``guard_server_url``).

All mocked / local-only — no external network.
"""

from __future__ import annotations

import json
import threading
import http.server

import pytest

import xiaoai.client as client_mod
from xiaoai.client import (
    LoginError,
    _XiaomiRedirectHandler,
    ensure_xiaomi_url,
    guard_server_url,
    http_get_post,
    is_xiaomi_url,
)


# -- is_xiaomi_url / ensure_xiaomi_url -------------------------------------------

def test_https_xiaomi_hosts_allowed():
    assert is_xiaomi_url("https://account.xiaomi.com/pass/serviceLogin")
    assert is_xiaomi_url("https://api2.mina.mi.com/admin/v2/device_list")
    # A new host inside an allowed family is fine (the lists are extensible).
    assert is_xiaomi_url("https://anything.xiaomi.com/x")
    assert is_xiaomi_url("https://sub.mi.com/x")


def test_http_protocol_refused():
    """Even a Xiaomi host over plain HTTP is refused — cookies never ride cleartext."""
    assert not is_xiaomi_url("http://account.xiaomi.com/pass/serviceLogin")
    with pytest.raises(LoginError):
        ensure_xiaomi_url("http://account.xiaomi.com/pass/serviceLogin")


def test_non_xiaomi_domain_refused():
    assert not is_xiaomi_url("https://evil.example.com/steal")
    with pytest.raises(LoginError):
        ensure_xiaomi_url("https://evil.example.com/steal")


def test_lookalike_hosts_refused():
    """Suffix matching must not accept lookalikes like xiaomi.com.evil.com."""
    for url in ("https://xiaomi.com.evil.com/",
                "https://account.xiaomi.com.evil.com/",
                "https://notxiaomi.com/",
                "https://mi.com.evil.net/"):
        assert not is_xiaomi_url(url), url
        with pytest.raises(LoginError):
            ensure_xiaomi_url(url)


def test_garbage_and_empty_urls_refused():
    for url in ("", "not a url", "file:///etc/passwd", "ftp://account.xiaomi.com/"):
        assert not is_xiaomi_url(url), url


def test_http_get_post_refuses_before_any_request(monkeypatch):
    """A refused URL must raise before the transport is touched at all."""
    sent = []
    monkeypatch.setattr(client_mod.urllib.request, "build_opener",
                        lambda *a, **k: sent.append(a) or (_ for _ in ()).throw(
                            AssertionError("no request must be built")))
    with pytest.raises(LoginError):
        http_get_post("https://evil.example.com/", cookie={"serviceToken": "SECRET"})
    with pytest.raises(LoginError):
        http_get_post("http://account.xiaomi.com/", cookie={"serviceToken": "SECRET"})
    assert not sent


# -- redirect hops ------------------------------------------------------------------

def test_redirect_handler_refuses_off_allowlist_hop():
    """The single choke point: an off-allowlist Location raises, cookie never sent."""
    handler = _XiaomiRedirectHandler()
    req = client_mod.urllib.request.Request("https://account.xiaomi.com/pass/x")
    req.add_header("Cookie", "serviceToken=SECRET")

    class FakeFP:
        closed = False

        def close(self):
            FakeFP.closed = True

    with pytest.raises(LoginError) as excinfo:
        handler.redirect_request(req, FakeFP(), 302, "Found", {},
                                 "https://evil.example.com/collect")
    assert "evil.example.com" in str(excinfo.value)
    assert FakeFP.closed  # the redirect response is closed, not followed


def test_redirect_handler_allows_xiaomi_hop():
    handler = _XiaomiRedirectHandler()
    req = client_mod.urllib.request.Request("https://account.xiaomi.com/pass/x")
    req.add_header("Cookie", "serviceToken=SECRET")
    newurl = handler.redirect_request(
        req, None, 302, "Found", {}, "https://account.xiaomi.com/pass/next")
    assert newurl is not None
    assert newurl.full_url == "https://account.xiaomi.com/pass/next"


class _RecordingRedirectServer(http.server.HTTPServer):
    """Local stand-in for a Xiaomi endpoint: 302s to a fixed Location and records
    every request it receives (path + Cookie header), proving whether a cookie
    ever arrived. Loopback only."""

    allow_reuse_address = True
    location = ""  # the Location header to send with the 302

    def __init__(self, location=""):
        self.location = location
        self.seen = []
        super().__init__(("127.0.0.1", 0), _RecordingRedirectHandler)

    def serve_threaded(self):
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()


class _RecordingRedirectHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output clean
        pass

    def do_GET(self):
        server: _RecordingRedirectServer = self.server
        server.seen.append((self.path, self.headers.get("Cookie")))
        self.send_response(302)
        self.send_header("Location", server.location)
        self.end_headers()


def test_live_redirect_to_off_allowlist_host_never_receives_cookie():
    """End-to-end: a real 302 to an off-allowlist host must not carry the cookie.

    urllib's DEFAULT redirect handler copies the Cookie header to the redirect
    target before validating anything (the leak the review flagged — confirmed
    empirically: the target server sees the cookie). Our handler is the single
    choke point: it raises before the follow-up request is made, so the
    off-allowlist server is never reached and records nothing.
    """
    # Off-allowlist "attacker" server: records anything that arrives.
    attacker = _RecordingRedirectServer()
    attacker.serve_threaded()
    attacker_url = f"http://127.0.0.1:{attacker.server_port}/stolen"
    # Origin server: 302s to the attacker (what a misconfigured/compromised
    # Location header would produce).
    origin = _RecordingRedirectServer(location=attacker_url)
    origin.serve_threaded()
    try:
        # Drive the handler the way http_get_post does: a real opener whose
        # first request 302s to the off-allowlist target.
        opener = client_mod.urllib.request.build_opener(_XiaomiRedirectHandler())
        req = client_mod.urllib.request.Request(f"http://127.0.0.1:{origin.server_port}/start")
        req.add_header("Cookie", "serviceToken=SECRET")
        with pytest.raises(LoginError) as excinfo:
            opener.open(req, timeout=5)
        assert "127.0.0.1" in str(excinfo.value)
        # The origin was contacted (it issued the 302), but the off-allowlist
        # target never was — no cookie ever left for the attacker.
        assert origin.seen and origin.seen[0][0] == "/start"
        assert attacker.seen == []
    finally:
        origin.stop()
        attacker.stop()


def test_default_handler_would_have_leaked_cookie():
    """Control: urllib's stock handler DOES copy the cookie to the redirect target.

    This documents the vulnerability the guard exists to close. Both servers are
    loopback-only; if the environment forbids binding sockets this test skips.
    """
    try:
        attacker = _RecordingRedirectServer()
        attacker.serve_threaded()
    except OSError as exc:  # no loopback binding allowed in this environment
        pytest.skip(f"loopback server unavailable: {exc}")
    attacker_url = f"http://127.0.0.1:{attacker.server_port}/stolen"
    origin = _RecordingRedirectServer(location=attacker_url)
    origin.serve_threaded()
    try:
        opener = client_mod.urllib.request.build_opener()  # STOCK handler
        req = client_mod.urllib.request.Request(f"http://127.0.0.1:{origin.server_port}/start")
        req.add_header("Cookie", "serviceToken=SECRET")
        try:
            opener.open(req, timeout=5).read()
        except Exception:
            pass
        # The stock handler copied the cookie: the attacker saw it. This is the
        # leak _XiaomiRedirectHandler exists to prevent.
        assert any(cookie and "serviceToken=SECRET" in cookie
                   for _path, cookie in attacker.seen)
    finally:
        origin.stop()
        attacker.stop()


# -- server-returned URLs -----------------------------------------------------------

def test_guard_server_url_rejects_off_allowlist_location():
    with pytest.raises(LoginError):
        guard_server_url("https://evil.example.com/collect")
    with pytest.raises(LoginError):
        guard_server_url("http://account.xiaomi.com/pass/authorize")


def test_guard_server_url_rejects_http_scheme_location():
    with pytest.raises(LoginError):
        guard_server_url("http://evil.example.com/")


def test_guard_server_url_resolves_relative_paths_on_account_host():
    got = guard_server_url("/confirm?confirmUrl=x")
    assert got == "https://account.xiaomi.com/confirm?confirmUrl=x"
    assert is_xiaomi_url(got)


def test_guard_server_url_empty_raises():
    with pytest.raises(LoginError):
        guard_server_url("")


def test_guard_server_url_allows_xiaomi_absolute():
    got = guard_server_url("https://api2.mina.mi.com/next")
    assert got == "https://api2.mina.mi.com/next"