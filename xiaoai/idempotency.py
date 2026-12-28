"""Short-lived idempotency cache for mutating tool calls.

A caller-supplied ``idempotency_key`` makes retries safe: repeating a call
with the same key and identical arguments returns the first result without
executing the action again (default 10 minutes, bounded to 200 entries,
stored 0600 in the plugin data dir). Reusing a key for a *different* request
is refused (:class:`IdempotencyConflict`) rather than silently replayed.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Optional

FILE_NAME = "idempotency.json"
DEFAULT_TTL_SECONDS = 600.0
MAX_ENTRIES = 200
MAX_KEY_LENGTH = 128
DIR_MODE = 0o700
FILE_MODE = 0o600


class IdempotencyError(ValueError):
    """Invalid idempotency_key input."""


class IdempotencyConflict(IdempotencyError):
    """The key was already used for a different request."""


def normalize_key(raw: Any) -> str:
    """Validate a caller-supplied idempotency key ('' when absent)."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise IdempotencyError("idempotency_key must be a string")
    key = raw.strip()
    if not key:
        return ""
    if len(key) > MAX_KEY_LENGTH:
        raise IdempotencyError(
            f"idempotency_key too long (max {MAX_KEY_LENGTH} characters)")
    if any(ord(ch) < 32 for ch in key):
        raise IdempotencyError("idempotency_key must not contain control characters")
    return key


def fingerprint(args: Any, *extra: Any) -> str:
    """Stable fingerprint for a request: sha256 over canonical args (+ extra)."""
    from .audit import sha256_hex
    return sha256_hex([args, *extra])


class IdempotencyStore:
    """JSON-file idempotency cache (0600, atomic, pruned and capped)."""

    def __init__(self, data_dir: Path | str, ttl_seconds: float = DEFAULT_TTL_SECONDS,
                 max_entries: int = MAX_ENTRIES, clock: Callable[[], float] = time.time):
        self.data_dir = Path(data_dir)
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = int(max_entries)
        self._clock = clock

    @property
    def path(self) -> Path:
        return self.data_dir / FILE_NAME

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, entries: dict) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.data_dir, DIR_MODE)
        except OSError:
            pass
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(entries, handle, ensure_ascii=False, separators=(",", ":"))
        try:
            os.chmod(tmp, FILE_MODE)
        except OSError:
            pass
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, FILE_MODE)
        except OSError:
            pass

    def _prune(self, entries: dict, now: float) -> None:
        expired = [k for k, v in entries.items()
                   if not isinstance(v, dict) or float(v.get("expires_at", 0)) <= now]
        for key in expired:
            entries.pop(key, None)
        if len(entries) > self.max_entries:
            ordered = sorted(entries.items(),
                             key=lambda item: float((item[1] or {}).get("expires_at", 0)))
            for key, _ in ordered[: len(entries) - self.max_entries]:
                entries.pop(key, None)

    def lookup(self, key: str, request_fingerprint: str) -> Optional[dict]:
        """Return the cached result payload for *key*, or None.

        Raises :class:`IdempotencyConflict` when the key exists but belongs to
        a different request fingerprint.
        """
        if not key:
            return None
        entries = self._load()
        entry = entries.get(key)
        if not isinstance(entry, dict):
            return None
        if float(entry.get("expires_at", 0)) <= self._clock():
            return None
        if entry.get("fingerprint") != request_fingerprint:
            raise IdempotencyConflict(
                f"idempotency_key '{key}' was already used for a different request — "
                "use a new key for a new action")
        result = entry.get("result")
        return dict(result) if isinstance(result, dict) else None

    def remember(self, key: str, request_fingerprint: str, result: dict) -> None:
        """Store *result* for *key* (no-op without a key)."""
        if not key:
            return
        entries = self._load()
        now = self._clock()
        self._prune(entries, now)
        entries[key] = {
            "fingerprint": request_fingerprint,
            "expires_at": now + self.ttl_seconds,
            "result": dict(result) if isinstance(result, dict) else {},
        }
        self._save(entries)
