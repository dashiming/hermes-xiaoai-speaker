"""XiaoAi speaker protocol package (ported from the field-tested mi_client.py).

Modules:
- ``client``: Xiaomi account login (password + SMS OTP), silent refresh, HTTP plumbing.
- ``mina``: MiNA ubus API (device list, mediaplayer operations, TTS).
- ``storage``: token + device_id persistence with 0700/0600 permissions.
"""

from .client import (  # noqa: F401
    LoginError,
    MinaApiError,
    MinaAuthError,
    OtpRequired,
    RateLimited,
    build_client_sign,
    error_category,
    finish_otp,
    login_with_password,
    prepare_otp,
    silent_refresh,
)
from .mina import (  # noqa: F401
    MinaClient,
    PLAY_AUDIO_ID,
    build_play_music_payload,
    parse_play_status,
    speaker_devices,
)
from .storage import (  # noqa: F401
    TokenStore,
    ensure_device_id,
)

__all__ = [
    "LoginError",
    "MinaApiError",
    "MinaAuthError",
    "error_category",
    "OtpRequired",
    "RateLimited",
    "build_client_sign",
    "finish_otp",
    "login_with_password",
    "prepare_otp",
    "silent_refresh",
    "MinaClient",
    "PLAY_AUDIO_ID",
    "build_play_music_payload",
    "parse_play_status",
    "speaker_devices",
    "TokenStore",
    "ensure_device_id",
]
