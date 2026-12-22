"""Token + device_id persistence for the XiaoAi speaker plugin.

The Xiaomi ``device_id`` fingerprint must be STABLE per install: a changing
fingerprint makes Xiaomi trigger a security check on every login. It is
generated once and persisted. Session tokens live next to it with 0600 file
permissions inside a 0700 directory.

Pure standard library; directory permissions are enforced with ``os.chmod``
and files are written atomically (tmp + rename).
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

DIR_MODE = 0o700
FILE_MODE = 0o600


def _new_device_id() -> str:
    return "android_" + uuid.uuid4().hex


class TokenStore:
    """JSON-file persistence for the account session and OTP state."""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)

    # -- directory -----------------------------------------------------------

    def ensure_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.data_dir, DIR_MODE)
        except OSError:
            pass
        return self.data_dir

    # -- generic json helpers --------------------------------------------------

    def _path(self, filename: str) -> Path:
        return self.data_dir / filename

    def load(self, filename: str, default=None):
        path = self._path(filename)
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return default if default is not None else {}

    def save(self, filename: str, obj: dict) -> Path:
        self.ensure_dir()
        path = self._path(filename)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(obj, handle, ensure_ascii=False, indent=1)
        os.chmod(tmp, FILE_MODE)
        os.replace(tmp, path)
        try:
            os.chmod(path, FILE_MODE)
        except OSError:
            pass
        return path

    def remove(self, filename: str) -> None:
        try:
            self._path(filename).unlink()
        except OSError:
            pass

    # -- session ------------------------------------------------------------------

    def load_auth(self) -> dict:
        return self.load("auth.json", {})

    def save_auth(self, account: dict) -> Path:
        return self.save("auth.json", account)

    def load_otp(self) -> dict:
        return self.load("otp_state.json", {})

    def save_otp(self, session: dict) -> Path:
        return self.save("otp_state.json", session)

    def clear_otp(self) -> None:
        self.remove("otp_state.json")

    # -- device fingerprint ------------------------------------------------------------

    def ensure_device_id(self) -> str:
        """Return the stable per-install device fingerprint, generating it once."""
        state = self.load("device_id.json", {})
        value = str(state.get("deviceId") or "").strip()
        if value:
            return value
        value = _new_device_id()
        self.save("device_id.json", {"deviceId": value})
        return value


def ensure_device_id(data_dir: Path | str) -> str:
    """Module-level convenience: stable device fingerprint under ``data_dir``."""
    return TokenStore(data_dir).ensure_device_id()
