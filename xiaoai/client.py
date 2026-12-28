"""Xiaomi account login client — ported from the field-tested ``mi_client.py``.

Implements the same protocol the official XiaoAi / Xiaomi Home apps speak:

- ``account.xiaomi.com/pass/serviceLogin`` (SID ``micoapi``) as the entry point
- ``serviceLoginAuth2`` password submission (MD5-uppercase password hash)
- ``location`` + ``clientSign = base64(sha1("nonce=<n>&<ssecurity>"))`` exchange
  for a ``serviceToken``
- Silent refresh: a cached ``passToken`` buys a fresh ``serviceToken`` (the
  normal daily path); full password login is the fallback
- SMS/email OTP security check (MiHome iOS User-Agent): prepare the session,
  send the code, never block — the caller comes back with the code

Pure standard library. Every HTTP request goes through :func:`http_get_post`,
the single transport seam (connect timeout 15s, read timeout 30s, one attempt,
no redirects beyond what the Xiaomi flow itself follows). Session cookies are
sent ONLY to Xiaomi hosts over HTTPS: every request URL — including each redirect
hop and every address returned inside a server response — is checked against the
Xiaomi allowlist (:data:`XIAOMI_HOST_EXACT` / :data:`XIAOMI_HOST_SUFFIXES`)
before anything is sent.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

LOGIN_API = "https://account.xiaomi.com/pass"
ACCOUNT_HOST = "account.xiaomi.com"
MINA_HOST = "api2.mina.mi.com"
SID = "micoapi"

# Session cookies (serviceToken, passToken, userId, ...) may ONLY be sent to
# Xiaomi hosts over HTTPS. XIAOMI_HOST_EXACT lists the exact hosts the ported
# protocol code actually requests (account.xiaomi.com for login/OTP/token
# exchange, api2.mina.mi.com for MiNA); XIAOMI_HOST_SUFFIXES adds the Xiaomi
# Cloud families those hosts belong to. To allow a new host, add it to the
# exact set (a single new host) or extend the suffixes (a whole family).
XIAOMI_HOST_EXACT = frozenset({ACCOUNT_HOST, MINA_HOST})
XIAOMI_HOST_SUFFIXES = (
    ".xiaomi.com",   # account.xiaomi.com + Xiaomi account / cloud endpoints
    ".mi.com",       # api2.mina.mi.com + Mi Home / Mi Account endpoints
)

# User-Agent strings used by the official Xiaomi/MiHome clients.
MICO_UA = "MICO/AndroidApp/@SHIP.TO.2A2FE0D7@/2.4.40"
MIHOME_APP_UA = "APP/com.xiaomi.mihome APPV/6.0.103"
# The OTP endpoints only accept the MiHome iOS UA. The real-app string carries
# a device id and user id; those are instance-specific, so the port keeps the
# rest of the string and drops those two tokens.
OTP_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Mobile/15E148 iOS/26.3.1 MiHome/11.3.203 iPhone/iPhone17,2 "
          "APP/com.xiaomi.mihome APPV/11.3.203 Platform/iPhone Region/CN "
          "/xiaomi/miuibrowser/4.3/smartHome/ios/iPhone17,2/11.3.203 "
          "APP/com.xiaomi.mihome APPV/11.3.203 iosPassportSDK/4.2.50 iOS/26.3.1 L/zh_CN")

CONNECT_TIMEOUT = 15
READ_TIMEOUT = 30
_DEFAULT_TIMEOUT = READ_TIMEOUT
_MIN_TIMEOUT = 5
_MAX_TIMEOUT = 120


def set_http_timeout(seconds) -> None:
    """Set the default per-request timeout (seconds, clamped 5–120)."""
    global _DEFAULT_TIMEOUT
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return
    if value <= 0:
        return
    _DEFAULT_TIMEOUT = int(max(_MIN_TIMEOUT, min(_MAX_TIMEOUT, value)))


def get_http_timeout() -> int:
    """Current default HTTP timeout in seconds."""
    return int(_DEFAULT_TIMEOUT)


class LoginError(Exception):
    """Any Xiaomi account-flow failure with a clean, user-facing message."""


class OtpRequired(LoginError):
    """Xiaomi demanded an SMS/email verification code; the code was sent."""

    def __init__(self, method: str, wait_hint: str = ""):
        super().__init__(f"sms code sent via {method}" + (f" ({wait_hint})" if wait_hint else ""))
        self.method = method


class RateLimited(LoginError):
    """Xiaomi rate-limited the OTP resend (error 20024)."""

    def __init__(self, wait_seconds: int):
        super().__init__(f"XiaoAi rate limit: wait {wait_seconds}s before requesting another SMS code")
        self.wait_seconds = wait_seconds


class MinaApiError(Exception):
    """A MiNA (api2.mina.mi.com) call failed.

    Carries the API ``code`` and request ``path`` when the failure came from a
    MiNA envelope (``code != 0``), so callers can diagnose it without parsing
    the message text. Handlers that fail on a nested ubus result raise it
    without a code. A plain MinaApiError is an API/business failure: it is
    reported as-is and NEVER triggers a session refresh.

    ``category`` records the recovery semantics (see :func:`error_category`):
    ``api_business`` for this class; :class:`MinaAuthError` sets
    ``auth_confirmed`` / ``auth_suspected``; transport failures carry
    ``transport_failure``; other login failures ``login_failure``.
    """

    def __init__(self, message: str, *, code: Any = None, path: str = ""):
        super().__init__(message)
        self.code = code
        self.path = path
        self.category = "api_business"


class MinaAuthError(MinaApiError):
    """MiNA rejected the session (authentication failure) — refresh once and retry.

    ``suspected`` is False when the rejection is explicit (HTTP 401/403 from
    MiNA, or a known auth-rejection envelope code) and True when the response
    only suggests an expired session (a non-JSON / HTML response body). Both
    allow the single controlled silent-refresh recovery; the flag keeps the
    distinction visible in logs and tools.
    """

    def __init__(self, message: str, *, code: Any = None, path: str = "",
                 suspected: bool = False):
        super().__init__(message, code=code, path=path)
        self.suspected = suspected
        self.category = "auth_suspected" if suspected else "auth_confirmed"


def error_category(exc: BaseException) -> str:
    """Recovery category of an exception from the xiaoai package.

    One of: ``auth_confirmed`` / ``auth_suspected`` (MinaAuthError),
    ``api_business`` (MinaApiError), ``transport_failure`` (network error
    while contacting Xiaomi), ``login_failure`` (other account-flow errors),
    or ``unknown``. Kept as data on the exception rather than four classes so
    the recovery policy stays in one place.
    """
    category = getattr(exc, "category", None)
    if category:
        return str(category)
    if isinstance(exc, MinaAuthError):
        return "auth_suspected" if exc.suspected else "auth_confirmed"
    if isinstance(exc, MinaApiError):
        return "api_business"
    if isinstance(exc, LoginError):
        return "login_failure"
    return "unknown"


def is_xiaomi_url(url: str) -> bool:
    """True only for an ``https://`` URL whose host is on the Xiaomi allowlist."""
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return False
    if parts.scheme.lower() != "https":
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    if host in XIAOMI_HOST_EXACT:
        return True
    return any(host.endswith(suffix) for suffix in XIAOMI_HOST_SUFFIXES)


def ensure_xiaomi_url(url: str) -> None:
    """Raise :class:`LoginError` unless ``url`` is HTTPS and on a Xiaomi host.

    The guard runs before EVERY request — including each redirect hop — so a
    session cookie is never sent to a non-Xiaomi address, not even via a
    ``Location`` header the server returned.
    """
    if not is_xiaomi_url(url):
        host = urllib.parse.urlsplit(url or "").hostname or "(none)"
        raise LoginError(
            f"refusing to contact non-Xiaomi host {host!r} with the session "
            "cookie (https + Xiaomi hosts only)")


def guard_server_url(url: str) -> str:
    """Validate a URL that arrived in a server response (``location``,
    ``confirmUrl``, ``notificationUrl``) against the Xiaomi allowlist.

    Protocol responses may hand back relative paths (``/confirm?confirmUrl=...``)
    or absolute URLs. Relative paths are resolved against the protocol's account
    host; everything else must already be HTTPS + Xiaomi or it is refused here —
    before the value is ever passed to a request, so a compromised response can
    never point a cookie-bearing request at a non-Xiaomi address.
    """
    url = str(url or "").strip()
    if not url:
        raise LoginError("Xiaomi response contained no URL to continue to")
    if not url.startswith(("http://", "https://")):
        url = f"https://{ACCOUNT_HOST}/" + url.lstrip("/")
    ensure_xiaomi_url(url)
    return url


def _md5_upper(value: str) -> str:
    return hashlib.md5(value.encode()).hexdigest().upper()


def build_client_sign(nonce, ssecurity: str) -> str:
    """``base64(sha1("nonce=<n>&<ssecurity>"))`` — the exact Xiaomi clientSign formula."""
    raw = f"nonce={nonce}&{ssecurity}"
    return base64.b64encode(hashlib.sha1(raw.encode()).digest()).decode()


def _form(data: dict) -> bytes:
    return urllib.parse.urlencode(
        {k: ("" if v is None else str(v)) for k, v in data.items()}).encode()


def parse_pass_response(raw) -> dict:
    """Parse a serviceLogin-family body: strip ``&&&START&&&`` and quote 9+ digit numbers."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        raw = raw.replace("&&&START&&&", "")
        raw = re.sub(r":(\d{9,})", r':"\1"', raw)
        return json.loads(raw)
    except Exception:
        return {}


class _XiaomiRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that re-checks EVERY hop against the Xiaomi allowlist.

    urllib's default handler copies the ``Cookie`` header to the redirect target
    before validating anything, so an off-allowlist ``Location`` would leak the
    session cookie. This handler is the single choke point for every hop:
    ``newurl`` must be HTTPS + Xiaomi, otherwise a :class:`LoginError` is raised
    and no request is sent to the off-allowlist address.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_xiaomi_url(newurl):
            # Refuse the hop: close the redirect response, then raise. The
            # cookie set on ``req`` is never sent to ``newurl``.
            try:
                fp.close()
            except Exception:
                pass
            host = urllib.parse.urlsplit(newurl or "").hostname or "(none)"
            raise LoginError(
                f"refusing to follow a redirect to non-Xiaomi host {host!r} "
                "with the session cookie (https + Xiaomi hosts only)")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_get_post(url: str, data: bytes | None = None, headers: dict | None = None,
                  cookie: dict | None = None, timeout: int | None = None):
    """The single HTTP transport seam. Returns ``(status, headers, body, set_cookie_list)``.

    ``set_cookie_list`` is a LIST of raw Set-Cookie header strings (a dict would
    silently drop cookies that arrive in multiple headers). One attempt only —
    the callers decide about retries.

    The request URL is checked against the Xiaomi allowlist before anything is
    sent, and every redirect hop is re-checked (:class:`_XiaomiRedirectHandler`),
    so session cookies never leave Xiaomi hosts.
    """
    ensure_xiaomi_url(url)
    if timeout is None:
        timeout = _DEFAULT_TIMEOUT
    hdrs = dict(headers or {})
    if cookie:
        hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookie.items())
    req = urllib.request.Request(url, data=data, headers=hdrs,
                                 method="POST" if data else "GET")
    opener = urllib.request.build_opener(_XiaomiRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            return (resp.status, dict(resp.headers), resp.read(),
                    list(resp.headers.get_all("Set-Cookie") or []))
    except urllib.error.HTTPError as exc:
        return (exc.code, dict(exc.headers), exc.read(),
                list(exc.headers.get_all("Set-Cookie") or []))
    except LoginError:
        raise
    except (urllib.error.URLError, OSError) as exc:
        err = LoginError(f"network error contacting Xiaomi: {exc}")
        err.category = "transport_failure"
        raise err from exc


def _absorb_set_cookies(set_cookie_list, cookie: dict) -> None:
    """Accumulate response Set-Cookie headers into a session cookie dict."""
    for entry in set_cookie_list or []:
        if not isinstance(entry, str) or "=" not in entry:
            continue
        key, value = entry.split("=", 1)
        key = key.strip()
        if key:
            cookie[key] = value.split(";")[0].strip()


def _extract_service_token(set_cookie_list) -> str | None:
    for entry in set_cookie_list or []:
        if "serviceToken=" in entry:
            return entry.split("serviceToken=")[1].split(";")[0].strip()
    return None


def _get_service_token(location: str, ssecurity: str, nonce, cookie: dict) -> str | None:
    """GET ``location`` (with clientSign) to obtain a serviceToken; fall back to a bare GET."""
    location = guard_server_url(location)
    headers = {"User-Agent": MIHOME_APP_UA}
    if ssecurity and nonce:
        sep = "&" if "?" in location else "?"
        qs = urllib.parse.urlencode(
            {"clientSign": build_client_sign(nonce, ssecurity)})
        _status, _headers, _body, set_cookies = http_get_post(
            location + sep + qs, headers=headers, cookie=cookie)
        token = _extract_service_token(set_cookies)
        if token:
            return token
    _status, _headers, _body, set_cookies = http_get_post(
        location, headers=headers, cookie=cookie)
    return _extract_service_token(set_cookies)


def _new_device_id() -> str:
    return "android_" + uuid.uuid4().hex


def _account_from_pass(user_id: str, device_id: str, pass_d: dict, service_token: str) -> dict:
    return {
        "userId": str(user_id),
        "deviceId": device_id,
        "sid": SID,
        "pass": {k: pass_d.get(k) for k in
                 ("qs", "_sign", "callback", "location", "ssecurity",
                  "passToken", "nonce", "userId", "cUserId")},
        "serviceToken": service_token,
        "loginTs": int(time.time()),
    }


def login_with_password(user_id: str, auth_user: str, auth_secret: str,
                        pass_cache: dict | None = None,
                        device_id: str | None = None,
                        on_otp_prepare=None) -> dict:
    """Full password login. Returns the account dict.

    ``on_otp_prepare(session)`` is called with the prepared OTP session right
    before :class:`OtpRequired` is raised, so the caller can persist it for the
    follow-up ``finish_otp`` call (the login never blocks on the code).

    Raises :class:`OtpRequired` when Xiaomi triggers the security check (the SMS
    code has already been dispatched — the caller calls back with the code) and
    :class:`LoginError` on wrong credentials or any other failure.
    """
    device_id = device_id or _new_device_id()
    cookie = {"userId": user_id, "deviceId": device_id}
    if pass_cache and (pass_cache.get("pass") or {}).get("passToken"):
        cookie["passToken"] = pass_cache["pass"]["passToken"]

    service_login_url = f"{LOGIN_API}/serviceLogin?sid={SID}&_json=true&_locale=zh_CN"
    _status, _headers, body, _set_cookies = http_get_post(
        service_login_url, headers={
            "User-Agent": MICO_UA,
            "Referer": f"https://{ACCOUNT_HOST}/",
        }, cookie=cookie)
    pass_d = parse_pass_response(body)

    notification_url = pass_d.get("notificationUrl") or pass_d.get("captchaUrl")
    if notification_url:
        # Security check before even submitting the password (same as mi_client).
        session = prepare_otp(notification_url, user_id, device_id)
        if on_otp_prepare is not None:
            on_otp_prepare(session)
        raise OtpRequired(session["method"])

    if pass_d.get("code") != 0:
        data = {
            "_json": "true",
            "qs": pass_d.get("qs", ""),
            "sid": SID,
            "_sign": pass_d.get("_sign", ""),
            "callback": pass_d.get("callback", "nativeJS"),
            "user": auth_user or user_id,
            "hash": _md5_upper(auth_secret),
        }
        _status, _headers, body, _set_cookies = http_get_post(
            f"{LOGIN_API}/serviceLoginAuth2",
            data=_form(data),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": MICO_UA,
                "Referer": service_login_url,
                "Origin": f"https://{ACCOUNT_HOST}",
            }, cookie=cookie)
        pass_d = parse_pass_response(body)

    notification_url = pass_d.get("notificationUrl") or pass_d.get("captchaUrl")
    if notification_url:
        # Security check after password submission: send the SMS code.
        session = prepare_otp(notification_url, user_id, device_id)
        if on_otp_prepare is not None:
            on_otp_prepare(session)
        raise OtpRequired(session["method"])

    if not pass_d.get("location") or not pass_d.get("nonce") or not pass_d.get("passToken"):
        description = pass_d.get("description", "")
        if str(description) or pass_d.get("code") in (-1, 50002, 50010, 50011, 50012, 50013):
            raise LoginError(
                "Xiaomi rejected the credentials — check the xiaomi_account and "
                f"xiaomi_password secrets (code={pass_d.get('code')})")
        raise LoginError(
            f"Xiaomi login failed: code={pass_d.get('code')} desc={description}")

    service_token = _get_service_token(
        pass_d["location"], pass_d.get("ssecurity", ""),
        pass_d.get("nonce", 0), cookie)
    if not service_token:
        raise LoginError("Xiaomi login failed: could not obtain serviceToken (clientSign invalid?)")

    # Prefer the numeric userId from the response (the MiNA cookies want it),
    # falling back to the account string the user configured.
    return _account_from_pass(pass_d.get("userId") or user_id, device_id,
                              pass_d, service_token)


def prepare_otp(notification_url: str, user_id: str, device_id: str) -> dict:
    """Establish the OTP session from the security-check URL and dispatch the code.

    Returns a persistable session dict (``cookies``, ``context``, ``flag``,
    ``method``, ``user_id``, ``device_id``, ``created_ts``). Never waits for the
    code: :func:`finish_otp` runs in a later call.
    """
    notification_url = guard_server_url(notification_url)
    cookies = {"deviceId": device_id}
    headers = {"User-Agent": OTP_UA}

    status, _headers, body, set_cookies = http_get_post(
        notification_url, headers=headers, cookie=cookies)
    _absorb_set_cookies(set_cookies, cookies)
    if status != 200:
        raise LoginError(f"XiaoAi OTP session could not be established (HTTP {status})")

    query = urllib.parse.parse_qs(urllib.parse.urlparse(notification_url).query)
    context = (query.get("context") or [""])[0]
    sid_param = (query.get("sid") or [SID])[0]
    list_url = (f"https://{ACCOUNT_HOST}/identity/list?sid={sid_param}"
                f"&supportedMask=0&_locale=zh_CN&context={context}")
    _status, _headers, body, set_cookies = http_get_post(
        list_url, headers=headers, cookie=cookies)
    _absorb_set_cookies(set_cookies, cookies)
    idata = parse_pass_response(body)
    flag = idata.get("flag", 4)
    method = "Email" if flag == 8 else "Phone"

    _status, _headers, body, set_cookies = http_get_post(
        f"https://{ACCOUNT_HOST}/identity/auth/verify{method}?_flag={flag}&_json=true",
        headers=headers, cookie=cookies)
    _absorb_set_cookies(set_cookies, cookies)
    tresp = parse_pass_response(body)
    if tresp.get("code") not in (0, None):
        _raise_for_otp_error(tresp, method)

    if method == "Phone":
        _status, _headers, body, set_cookies = http_get_post(
            f"https://{ACCOUNT_HOST}/identity/auth/sendPhoneTicket",
            data=_form({"retry": "0", "icode": "", "_json": "true"}),
            headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
            cookie=cookies)
        _absorb_set_cookies(set_cookies, cookies)
        sresp = parse_pass_response(body)
        if sresp.get("code") not in (0, None):
            _raise_for_otp_error(sresp, method)

    return {"cookies": cookies, "context": context, "flag": flag,
            "method": method, "user_id": user_id, "device_id": device_id,
            "created_ts": int(time.time())}


def _raise_for_otp_error(response: dict, method: str) -> None:
    code = response.get("code")
    if code == 20024:
        data = response.get("data")
        wait = 60
        if isinstance(data, dict) and data.get("wt"):
            try:
                wait = int(data["wt"])
            except (TypeError, ValueError):
                wait = 60
        raise RateLimited(wait)
    raise LoginError(f"Xiaomi could not send the {method} verification code: {response}")


def finish_otp(session: dict, code: str) -> dict:
    """Submit the OTP code, follow the location chain, re-run serviceLogin, return the account."""
    cookies = dict(session.get("cookies") or {})
    device_id = session.get("device_id") or ""
    user_id = session.get("user_id") or ""
    method = session.get("method", "Phone")
    flag = session.get("flag", 4)
    headers = {"User-Agent": OTP_UA}

    _status, _headers, body, set_cookies = http_get_post(
        f"https://{ACCOUNT_HOST}/identity/auth/verify{method}"
        f"?_dc={int(time.time() * 1000)}",
        data=_form({"_flag": str(flag), "ticket": code.strip(),
                    "trust": "false", "_json": "true"}),
        headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
        cookie=cookies)
    _absorb_set_cookies(set_cookies, cookies)
    vresp = parse_pass_response(body)
    location = vresp.get("location")
    if not location:
        raise LoginError("The XiaoAi SMS code is wrong or expired — call xiaoai_login "
                         "again to get a fresh code (codes are valid for 5 minutes)")
    location = guard_server_url(location)

    _status, _headers, _body, set_cookies = http_get_post(
        location, headers=headers, cookie=cookies)
    _absorb_set_cookies(set_cookies, cookies)

    confirm_query = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
    if confirm_query.get("confirmUrl"):
        confirm_url = guard_server_url(confirm_query["confirmUrl"][0])
        _status, _headers, _body, set_cookies = http_get_post(
            confirm_url, headers=headers, cookie=cookies)
        _absorb_set_cookies(set_cookies, cookies)

    lc = {"sdkVersion": "3.9", "deviceId": device_id}
    if cookies.get("passToken"):
        lc["userId"] = user_id
        lc["passToken"] = cookies["passToken"]
    _status, _headers, _body, _set = http_get_post(
        f"{LOGIN_API}/serviceLogin?sid={SID}&_json=true&_locale=zh_CN",
        headers={"User-Agent": MIHOME_APP_UA},
        cookie=lc)
    resp = parse_pass_response(_body)
    if resp.get("code") == 0 and resp.get("location") and resp.get("passToken"):
        service_token = _get_service_token(
            resp["location"], resp.get("ssecurity", ""),
            resp.get("nonce", 0), lc)
        if not service_token:
            raise LoginError("XiaoAi OTP verified but serviceToken exchange failed")
        return _account_from_pass(resp.get("userId") or user_id, device_id,
                                  resp, service_token)
    raise LoginError(f"login after XiaoAi OTP verification failed: code={resp.get('code')}")


def silent_refresh(auth: dict) -> dict:
    """Exchange a cached passToken for a fresh serviceToken. Raises LoginError on failure."""
    p = auth.get("pass") or {}
    if not p.get("passToken"):
        raise LoginError("no cached passToken — cannot silently refresh")
    cookie = {"userId": auth.get("userId", ""),
              "deviceId": auth.get("deviceId", ""),
              "passToken": p["passToken"],
              "sdkVersion": "3.9",
              "pass_o": p.get("pass_o", ""),
              "uLocale": "zh_CN"}
    _status, _headers, body, _set_cookies = http_get_post(
        f"{LOGIN_API}/serviceLogin?sid={SID}&_json=true&_locale=zh_CN",
        headers={"User-Agent": MIHOME_APP_UA},
        cookie=cookie)
    d = parse_pass_response(body)
    if d.get("code") != 0 or not d.get("location"):
        raise LoginError(f"cached passToken expired (code={d.get('code')}) — "
                         "call xiaoai_login to sign in again")
    ssecurity = d.get("ssecurity") or p.get("ssecurity") or ""
    nonce = d.get("nonce") or p.get("nonce") or 0
    if isinstance(nonce, str):
        nonce = int(nonce)
    service_token = _get_service_token(d["location"], ssecurity, nonce, cookie)
    if not service_token:
        raise LoginError("silent refresh did not yield a serviceToken")
    new = dict(auth)
    new_pass = dict(p)
    new_pass.update({k: d.get(k) for k in
                     ("passToken", "ssecurity", "nonce", "location")
                     if d.get(k)})
    new["pass"] = new_pass
    new["serviceToken"] = service_token
    new["loginTs"] = int(time.time())
    return new
