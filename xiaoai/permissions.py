"""Capability-scoped permissions and per-speaker authorization.

A small explicit capability model for the plugin (no host capabilities are
requested — only Hermes tool registration and the ``pre_tool_call`` approval
hook are used, all within the public plugin API):

* every tool maps to one scope: ``read`` (devices/status), ``auth`` (login),
  ``control`` (play/say/stop);
* ``xiaoai_permissions`` (config) is a comma-separated allowlist of granted
  scopes; unset/empty means the backwards-compatible default
  ``read,auth,control``; e.g. ``read`` gives an observe-only setup;
* ``xiaoai_allowed_dids`` (config) optionally restricts every speaker
  operation to a comma-separated allowlist of speaker dids.

Enforcement happens in the tool handlers AND in the ``pre_tool_call`` approval
hook, so a missing scope / non-allowlisted speaker is refused before any
network call or approval prompt.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

SCOPES: tuple[str, ...] = ("read", "auth", "control")

TOOL_SCOPES: Dict[str, str] = {
    "xiaoai_login": "auth",
    "xiaoai_devices": "read",
    "xiaoai_play": "control",
    "xiaoai_say": "control",
    "xiaoai_stop": "control",
    "xiaoai_status": "read",
}


class PermissionDenied(PermissionError):
    """The configured permission model refuses this operation."""


def parse_permissions(raw: Any) -> set[str]:
    """Parse the configured permission string; empty means all scopes."""
    text = str(raw or "").strip()
    if not text:
        return set(SCOPES)
    granted = {part.strip().lower() for part in text.split(",") if part.strip()}
    unknown = sorted(granted - set(SCOPES))
    if unknown:
        raise PermissionDenied(
            f"unknown permission scope(s) in xiaoai_permissions: {', '.join(unknown)} "
            f"(valid: {', '.join(SCOPES)})")
    return granted


def require_permission(tool_name: str, permissions_raw: Any) -> None:
    """Raise PermissionDenied unless *tool_name*'s scope is granted."""
    scope = TOOL_SCOPES.get(tool_name)
    if scope is None:
        return
    granted = parse_permissions(permissions_raw)
    if scope not in granted:
        raise PermissionDenied(
            f"'{tool_name}' requires the '{scope}' permission scope, which is not "
            "granted in xiaoai_permissions (granted: "
            f"{', '.join(sorted(granted)) or 'none'})")


def parse_allowlist(raw: Any) -> List[str]:
    """Comma-separated allowlist of speaker dids ([] = all speakers)."""
    return [part.strip() for part in str(raw or "").split(",") if part.strip()]


def did_allowed(did: Any, allowed: Iterable[str]) -> bool:
    entries = list(allowed)
    if not entries:
        return True
    return str(did or "").strip() in entries


def require_allowed_did(did: Any, allowlist_raw: Any) -> None:
    allowed = parse_allowlist(allowlist_raw)
    if not did_allowed(did, allowed):
        raise PermissionDenied(
            f"speaker did '{did}' is not in xiaoai_allowed_dids")


def filter_allowed_devices(devices: List[Dict[str, Any]], allowlist_raw: Any) -> List[Dict[str, Any]]:
    allowed = parse_allowlist(allowlist_raw)
    if not allowed:
        return list(devices)
    return [d for d in devices if did_allowed(d.get("did"), allowed)]
