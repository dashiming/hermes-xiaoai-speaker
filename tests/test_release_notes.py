"""Tests for scripts/release_notes.py (release-note generator used by CI)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "release_notes", ROOT / "scripts" / "release_notes.py")
release_notes = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release_notes)


def test_classify_conventional_types():
    assert release_notes.classify("feat(tools): new thing") == ("feat", "**tools**: new thing")
    assert release_notes.classify("fix: caught bug") == ("fix", "caught bug")
    assert release_notes.classify("security: harden cookie handling")[0] == "security"
    assert release_notes.classify("ci: add matrix")[0] == "maint"
    assert release_notes.classify("chore(release): bump version")[0] == "maint"
    assert release_notes.classify("docs: readme")[0] == "docs"
    assert release_notes.classify("perf: faster")[0] == "perf"


def test_classify_breaking_variants():
    assert release_notes.classify("feat!: drop python 3.9")[0] == "breaking"
    assert release_notes.classify("refactor(core)!: rename api")[0] == "breaking"
    assert release_notes.classify(
        "fix: change default", body="BREAKING CHANGE: default flipped")[0] == "breaking"


def test_classify_untyped_goes_to_other():
    assert release_notes.classify("Initial import") == ("other", "Initial import")


def _init_repo(tmp_path: Path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True,
                       capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")

    (tmp_path / "a.txt").write_text("a\n")
    git("add", "a.txt")
    git("commit", "-q", "-m", "feat: initial feature")
    git("tag", "v0.1.0")

    (tmp_path / "a.txt").write_text("b\n")
    git("add", "a.txt")
    git("commit", "-q", "-m", "fix(api): fix the thing")
    (tmp_path / "b.txt").write_text("c\n")
    git("add", "b.txt")
    git("commit", "-q", "-m", "feat(ui): add panel")
    (tmp_path / "c.txt").write_text("d\n")
    git("add", "c.txt")
    git("commit", "-q", "-m", "ci: add workflow")
    git("tag", "v0.1.1")


def test_build_notes_groups_commits_in_a_temp_repo(tmp_path):
    _init_repo(tmp_path)

    notes = release_notes.build_notes("v0.1.1", slug="owner/repo", cwd=str(tmp_path))

    assert "### ✨ Features" in notes
    assert "### 🐛 Bug fixes" in notes
    assert "### 🧰 Maintenance" in notes
    assert "- **api**: fix the thing" in notes
    assert "- **ui**: add panel" in notes
    assert "- add workflow" in notes
    assert "- ci: add workflow" not in notes  # prefix stripped
    assert "initial feature" not in notes  # v0.1.0 commit is outside the range
    assert "**Full Changelog**: https://github.com/owner/repo/compare/v0.1.0...v0.1.1" in notes
    assert "https://github.com/owner/repo/commit/" in notes
    assert notes.index("✨ Features") < notes.index("🐛 Bug fixes") < notes.index("🧰 Maintenance")


def test_script_cli_outputs_notes(tmp_path):
    _init_repo(tmp_path)

    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "release_notes.py"), "v0.1.1",
         "--repo", "owner/repo"],
        cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    assert "### ✨ Features" in out
    assert "add panel" in out
    assert "v0.1.0...v0.1.1" in out
