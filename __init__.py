"""xiaoai-speaker — control Xiaomi XiaoAi (小爱) smart speakers from Hermes.

Six tools in the ``xiaoai`` toolset: ``xiaoai_login``, ``xiaoai_devices``,
``xiaoai_play``, ``xiaoai_say``, ``xiaoai_stop``, ``xiaoai_status``. Registration
goes only through the public plugin API (``register(ctx)`` → ``ctx.register_tool``);
secrets are read only via ``agent.secret_scope.get_secret``.

The protocol layer (``xiaoai/``) is a port of a field-tested Xiaomi client:
account login (password + SMS OTP), silent token refresh, and the MiNA ubus
API for device listing, URL playback, TTS, stop and status. Pure standard
library — no third-party runtime dependencies.
"""

from __future__ import annotations

import logging

from .tools import register_tools

logger = logging.getLogger(__name__)

__all__ = ["register", "register_tools"]


def register(ctx) -> None:
    """Plugin entry point — called by the Hermes plugin loader."""
    register_tools(ctx)
