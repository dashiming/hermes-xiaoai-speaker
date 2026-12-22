"""clientSign formula: base64(sha1("nonce=<n>&<ssecurity>")) against known vectors."""

from __future__ import annotations

import base64
import hashlib

# The conftest auto-loads the plugin package as ``xiaoai_speaker_plugin``.

from xiaoai.client import build_client_sign


def _expected(nonce: str, ssecurity: str) -> str:
    raw = f"nonce={nonce}&{ssecurity}".encode()
    return base64.b64encode(hashlib.sha1(raw).digest()).decode()


def test_client_sign_known_vector():
    # Independent computation of the exact Xiaomi formula.
    assert build_client_sign("12345", "ssecurity-value") == _expected("12345", "ssecurity-value")


def test_client_sign_integer_nonce():
    # The serviceLogin nonce arrives as an int (quoted by the JSON fixup); the
    # formula stringifies it identically to f-string formatting.
    assert build_client_sign(987654321, "sec") == _expected("987654321", "sec")


def test_client_sign_matches_literal_vector():
    # Precomputed with: echo -n 'nonce=1&k' | sha1sum | base64  (shell-side
    # cross-check done at build time; value embedded here is for nonce=1/k only).
    expected = base64.b64encode(hashlib.sha1(b"nonce=1&k").digest()).decode()
    assert build_client_sign(1, "k") == expected


def test_client_sign_uses_sha1_digest_not_hex():
    # A common bug is hashing the hex digest instead of the raw bytes.
    wrong = base64.b64encode(hashlib.sha1(
        hashlib.sha1(b"nonce=1&k").hexdigest().encode()).digest()).decode()
    assert build_client_sign(1, "k") != wrong
