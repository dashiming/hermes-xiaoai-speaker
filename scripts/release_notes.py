#!/usr/bin/env python3
"""Generate categorized Markdown release notes from git history.

Used by ``.github/workflows/release.yml``. Groups non-merge commits between the
previous ``v*`` tag and the given tag by Conventional Commit type
(``feat`` / ``fix`` / ``docs`` / ``ci`` / ``chore`` / ``security`` / ...),
with breaking changes (``!`` marker or a ``BREAKING CHANGE:`` footer) listed
first. Commits without a Conventional prefix land under "Other changes".

Usage:
    python3 scripts/release_notes.py [TAG] [--previous TAG] [--repo OWNER/NAME]

TAG defaults to the latest tag reachable from HEAD. Prints Markdown to stdout.
"""
from __future__ import annotations

import re
import subprocess
import sys
from collections import defaultdict

SECTIONS: list[tuple[str, str]] = [
    ("breaking", "⚠️ Breaking changes"),
    ("feat", "✨ Features"),
    ("fix", "🐛 Bug fixes"),
    ("security", "🔒 Security"),
    ("perf", "⚡ Performance"),
    ("docs", "📚 Documentation"),
    ("maint", "🧰 Maintenance"),
    ("other", "📦 Other changes"),
]

TYPE_TO_SECTION = {
    "feat": "feat",
    "feature": "feat",
    "fix": "fix",
    "bugfix": "fix",
    "hotfix": "fix",
    "security": "security",
    "sec": "security",
    "perf": "perf",
    "performance": "perf",
    "docs": "docs",
    "doc": "docs",
    "ci": "maint",
    "chore": "maint",
    "build": "maint",
    "refactor": "maint",
    "test": "maint",
    "tests": "maint",
    "style": "maint",
    "deps": "maint",
    "dependencies": "maint",
    "release": "maint",
}

CONVENTIONAL = re.compile(
    r"^(?P<type>[A-Za-z]+)(?:\((?P<scope>[^)]+)\))?(?P<bang>!)?:\s*(?P<summary>.+)$")
BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE:\s*", re.MULTILINE)


def _git(*args: str, cwd: str | None = None) -> str:
    return subprocess.check_output(["git", *args], text=True, cwd=cwd).strip()


def classify(subject: str, body: str = "") -> tuple[str, str]:
    """Map one commit to (section_key, markdown_text)."""
    match = CONVENTIONAL.match(subject)
    if match is None:
        return "other", subject.strip()
    section = TYPE_TO_SECTION.get(match.group("type").lower(), "other")
    if match.group("bang") or BREAKING_FOOTER.search(body or ""):
        section = "breaking"
    summary = match.group("summary").strip()
    scope = match.group("scope")
    if scope:
        summary = f"**{scope}**: {summary}"
    return section, summary


def previous_tag(tag: str, cwd: str | None = None) -> str | None:
    """Highest older version tag that is an ancestor of *tag* (or None)."""
    try:
        out = _git("tag", "--list", "v*", "--merged", tag, "--sort=-v:refname", cwd=cwd)
    except subprocess.CalledProcessError:
        return None
    older = [t for t in out.splitlines() if t and t != tag]
    return older[0] if older else None


def repo_slug(cwd: str | None = None) -> str:
    try:
        url = _git("remote", "get-url", "origin", cwd=cwd)
    except subprocess.CalledProcessError:
        return ""
    match = re.search(r"github\.com[:/](?P<slug>[^/\s]+/[^/\s]+?)(?:\.git)?$", url)
    return match.group("slug") if match else ""


def collect(tag: str, previous: str | None, cwd: str | None = None) -> list[tuple[str, str, str]]:
    rev_range = f"{previous}..{tag}" if previous else tag
    raw = _git("log", "--no-merges", "--format=%H%x1f%s%x1f%b%x1e", rev_range, cwd=cwd)
    commits: list[tuple[str, str]] = []
    for record in raw.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        parts = record.split("\x1f")
        if len(parts) < 2:
            continue
        sha, subject = parts[0], parts[1]
        body = parts[2] if len(parts) > 2 else ""
        commits.append((sha, subject, body))
    return commits


def build_notes(tag: str, previous: str | None = None, slug: str | None = None,
                cwd: str | None = None) -> str:
    previous = previous_tag(tag, cwd=cwd) if previous is None else previous
    slug = repo_slug(cwd=cwd) if slug is None else slug
    grouped: dict[str, list[str]] = defaultdict(list)
    for sha, subject, body in collect(tag, previous, cwd=cwd):
        section, text = classify(subject, body)
        link = (f" ([{sha[:7]}](https://github.com/{slug}/commit/{sha}))"
                if slug else f" ({sha[:7]})")
        grouped[section].append(f"- {text}{link}")
    lines: list[str] = []
    for key, title in SECTIONS:
        if not grouped.get(key):
            continue
        lines.append(f"### {title}")
        lines.extend(grouped[key])
        lines.append("")
    if previous and slug:
        lines.append(f"**Full Changelog**: https://github.com/{slug}/compare/{previous}...{tag}")
    if not lines:
        lines.append(f"Release {tag}")
    return "\n".join(lines).strip() + "\n"


def main(argv: list[str]) -> int:
    args = list(argv[1:])
    previous: str | None = None
    slug: str | None = None
    if "--previous" in args:
        i = args.index("--previous")
        previous = args[i + 1]
        del args[i:i + 2]
    if "--repo" in args:
        i = args.index("--repo")
        slug = args[i + 1]
        del args[i:i + 2]
    if args:
        tag = args[0]
    else:
        tag = _git("describe", "--tags", "--abbrev=0")
    sys.stdout.write(build_notes(tag, previous=previous, slug=slug))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
