"""Append-only execution audit log (JSONL, best-effort, non-secret).

Every tool invocation records tool name, action class, target, outcome and
duration, plus **hashes** of sensitive arguments — raw device tokens, account
passwords, SMS codes, spoken text and audio URLs never enter the log. The log
lives in the plugin data dir as ``audit.jsonl`` (0600, rotated to ``.1`` at
1 MB, bounded to a single backup). Audit failures are swallowed: auditing
must never break a tool call.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

AUDIT_FILE = "audit.jsonl"
MAX_AUDIT_BYTES = 1_000_000
DIR_MODE = 0o700
FILE_MODE = 0o600


def sha256_hex(value: Any) -> str:
    """Deterministic sha256 hexdigest of a JSON-serializable value."""
    try:
        blob = json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except Exception:
        blob = repr(value)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def fingerprint(value: Any, length: int = 16) -> str:
    """Short stable fingerprint (used in audit records for arguments)."""
    return sha256_hex(value)[:length]


class AuditLog:
    """JSONL audit trail in the plugin data directory."""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)

    @property
    def path(self) -> Path:
        return self.data_dir / AUDIT_FILE

    def record(self, event: dict) -> None:
        """Append one event line; swallows every error (best-effort)."""
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.data_dir, DIR_MODE)
            except OSError:
                pass
            path = self.path
            if path.exists() and path.stat().st_size > MAX_AUDIT_BYTES:
                try:
                    os.replace(path, path.with_name(path.name + ".1"))
                except OSError:
                    pass
            entry: dict[str, Any] = {
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            for key, value in (event or {}).items():
                if value is None or isinstance(value, (str, int, float, bool, list, dict)):
                    entry[str(key)] = value
            line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"),
                              allow_nan=False) + "\n"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, FILE_MODE)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
            try:
                os.chmod(path, FILE_MODE)
            except OSError:
                pass
        except Exception:
            return

    def read_events(self, limit: int = 100) -> list[dict]:
        """Return the last *limit* parsed events (used by tests / support)."""
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        events: list[dict] = []
        for line in lines[-max(1, int(limit)):]:
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
        return events
