#!/usr/bin/env python3
"""Decide whether a release needs an official Hermes catalog pin update.

Reads the local ``plugin.yaml`` + git HEAD and the upstream catalog entry
(``plugin-catalog/<name>.yaml`` in NousResearch/hermes-agent) and prints:

* local version / HEAD sha vs catalog version / pinned sha;
* the manifest surface (tools, hooks, python deps, host capabilities) local
  vs catalog, with any additions flagged;
* files changed between the catalog pin and HEAD when the pin commit is in
  the local history, and whether the change is runtime-affecting;
* a decision hint per ``RELEASING.md``:
    UP_TO_DATE        catalog already pins this version + commit
    REPIN_REQUIRED    runtime code or manifest surface changed (or pinned
                      commit unknown) — update the catalog pin
    DOCS_CI_ONLY      only docs/tests/CI/scripts changed since the pin —
                      catalog update optional; record the decision
    CATALOG_AHEAD     catalog pins a newer version than this checkout

Usage:
    python3 scripts/catalog_pin_check.py [--catalog-file PATH]
                                         [--repo OWNER/NAME] [--check]

``--check`` exits 2 when a decision is pending (REPIN_REQUIRED /
DOCS_CI_ONLY / CATALOG_AHEAD / UP_TO_DATE-mismatch). Standard library only.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

UPSTREAM_CATALOG_URL = (
    "https://raw.githubusercontent.com/NousResearch/hermes-agent/main/"
    "plugin-catalog/{name}.yaml")
DEFAULT_REPO = "https://github.com/dashiming/{name}"

# Files whose change never alters plugin runtime behaviour.
NON_RUNTIME_PREFIXES = (
    ".github/", "tests/", "scripts/", "docs/",
)
NON_RUNTIME_FILES = {
    "README.md", "CHANGELOG.md", "SECURITY.md", "RELEASING.md", "LICENSE",
    "LICENCE", "CATALOG_ENTRY.draft.yaml", ".gitignore", "pytest.ini",
}

SURFACE_KEYS = ("provides_tools", "provides_hooks", "provides_middleware",
                "provides_model_providers", "capabilities",
                "python_dependencies", "requires_auth", "oauth", "desktop")


def _scalar(text: str, key: str) -> str:
    match = re.search(rf"(?m)^[ \t]*{re.escape(key)}:[ \t]*(.*?)[ \t]*(?:#.*)?$", text)
    if not match:
        return ""
    return match.group(1).strip().strip('"').strip("'")


def _list(text: str, key: str) -> list[str]:
    """Read a YAML list value: inline ``[a, b]`` or an indented ``- item`` block."""
    match = re.search(rf"(?m)^(?P<indent>[ \t]*){re.escape(key)}:[ \t]*(?P<rest>.*)$", text)
    if not match:
        return []
    rest = match.group("rest").strip()
    if rest.startswith("["):
        inner = rest.strip("[]").strip()
        items = [part.strip().strip('"').strip("'") for part in inner.split(",")]
        return [item for item in items if item]
    if rest:
        return []  # scalar value, not a list
    base = len(match.group("indent"))
    out: list[str] = []
    for line in text[match.end():].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= base:
            break
        stripped = line.strip()
        if stripped.startswith("- "):
            value = stripped[2:].strip().strip('"').strip("'")
            if value:
                out.append(value)
        else:
            break
    return out


def parse_surface(text: str) -> dict[str, list[str]]:
    """Extract the manifest/catalog surface fields we track from YAML text."""
    surface: dict[str, list[str]] = {}
    for key in SURFACE_KEYS:
        if key == "python_dependencies":
            values = _list(text, key)
        else:
            values = _list(text, key)
        if values:
            surface[key] = sorted(dict.fromkeys(values))
    return surface


def surface_added(old: dict[str, list[str]], new: dict[str, list[str]]) -> dict[str, list[str]]:
    added: dict[str, list[str]] = {}
    for key in sorted(set(old) | set(new)):
        was = set(old.get(key, []))
        new_items = sorted(set(new.get(key, [])) - was)
        if new_items:
            added[key] = new_items
    return added


def _git(*args: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", *args], text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return None


def classify_changed_files(files: list[str]) -> list[str]:
    """Return the runtime-affecting files from *files*."""
    runtime = []
    for path in files:
        if path in NON_RUNTIME_FILES:
            continue
        if any(path.startswith(prefix) for prefix in NON_RUNTIME_PREFIXES):
            continue
        runtime.append(path)
    return runtime


def decide(local: dict[str, Any], catalog: dict[str, Any],
           surface_delta: dict[str, list[str]],
           changed_files: list[str] | None) -> tuple[str, str]:
    """Return (decision, explanation) for one release."""
    if local["sha"] == catalog["sha"] and local["version"] == catalog["version"]:
        return "UP_TO_DATE", "catalog pins this exact commit and version"
    if surface_delta:
        details = "; ".join(f"{k}: +{', '.join(v)}" for k, v in surface_delta.items())
        return ("REPIN_REQUIRED",
                f"manifest surface widened ({details}) — Hermes will ask users to "
                "consent on update")
    if changed_files is None:
        return ("REPIN_REQUIRED",
                "catalog pin is stale and the pinned commit is not in local git "
                "history — cannot classify the diff")
    runtime = classify_changed_files(changed_files)
    if runtime:
        shown = ", ".join(runtime[:8]) + ("…" if len(runtime) > 8 else "")
        return ("REPIN_REQUIRED", f"runtime files changed since the pin: {shown}")
    return ("DOCS_CI_ONLY",
            "only docs/tests/CI/scripts changed since the pin — catalog update "
            "optional; record the decision in the release notes")


def _strip_version_lines(text: str) -> str:
    """Manifest/pyproject text without version bump lines (for change checks)."""
    return "\n".join(
        line for line in text.splitlines()
        if not re.match(r"^\s*(version\s*[:=]|\")", line))


def _fetch_catalog(name: str, catalog_file: str | None) -> str:
    if catalog_file:
        return Path(catalog_file).read_text(encoding="utf-8")
    url = UPSTREAM_CATALOG_URL.format(name=name)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "catalog-pin-check"})
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.read().decode("utf-8")
    except Exception as err:  # offline / blocked egress: fall back to `gh api`
        try:
            out = subprocess.check_output(
                ["gh", "api",
                 f"repos/NousResearch/hermes-agent/contents/plugin-catalog/{name}.yaml",
                 "--jq", ".content"],
                text=True, timeout=30, stderr=subprocess.DEVNULL)
            return base64.b64decode(out.strip()).decode("utf-8")
        except Exception:
            raise SystemExit(
                f"could not fetch upstream catalog entry ({err}); pass --catalog-file "
                "PATH or authenticate gh")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--catalog-file", help="local copy of the upstream catalog entry")
    parser.add_argument("--repo", help="owner/name (default: parsed from git remote)")
    parser.add_argument("--check", action="store_true",
                        help="exit 2 when a catalog decision is pending")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parent.parent
    manifest_text = (root / "plugin.yaml").read_text(encoding="utf-8")
    name = _scalar(manifest_text, "name") or root.name
    local_version = _scalar(manifest_text, "version")
    local_sha = _git("rev-parse", "HEAD") or "unknown"
    catalog_text = _fetch_catalog(name, args.catalog_file)
    catalog_version = _scalar(catalog_text, "version")
    catalog_sha = _scalar(catalog_text, "sha")
    local_surface = parse_surface(manifest_text)
    catalog_surface = parse_surface(catalog_text)

    changed: list[str] | None = None
    pin_known = bool(
        catalog_sha and _git("cat-file", "-e", f"{catalog_sha}^{{commit}}") is not None)
    if pin_known:
        # Most accurate: compare the manifest at the pinned commit with local HEAD.
        pinned_manifest = _git("show", f"{catalog_sha}:plugin.yaml") or ""
        delta = surface_added(parse_surface(pinned_manifest), local_surface)
        raw = _git("diff", "--name-only", f"{catalog_sha}..HEAD")
        changed = [line for line in (raw or "").splitlines() if line.strip()]
        # Version bumps alone do not make a manifest/version file runtime-relevant.
        if "plugin.yaml" in changed:
            if _strip_version_lines(pinned_manifest) == _strip_version_lines(manifest_text):
                changed.remove("plugin.yaml")
        if "pyproject.toml" in changed:
            pinned_py = _git("show", f"{catalog_sha}:pyproject.toml") or ""
            local_py = (root / "pyproject.toml").read_text(encoding="utf-8")
            if _strip_version_lines(pinned_py) == _strip_version_lines(local_py):
                changed.remove("pyproject.toml")
    else:
        # The catalog entry only declares a subset of surface fields; compare
        # those it does declare (tools/hooks/capabilities in the entry).
        delta = {k: v for k, v in surface_added(catalog_surface, local_surface).items()
                 if k in catalog_surface}

    decision, reason = decide(
        {"sha": local_sha, "version": local_version},
        {"sha": catalog_sha, "version": catalog_version},
        delta, changed)

    report = {
        "plugin": name,
        "local": {"version": local_version, "sha": local_sha},
        "catalog": {"version": catalog_version, "sha": catalog_sha},
        "surface_local": local_surface,
        "surface_catalog": catalog_surface,
        "surface_added_vs_catalog": delta,
        "changed_files_since_pin": changed,
        "decision": decision,
        "reason": reason,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.check and decision != "UP_TO_DATE":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
