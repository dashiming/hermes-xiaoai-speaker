"""Tests for scripts/catalog_pin_check.py (catalog-pin decision helper)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "catalog_pin_check", ROOT / "scripts" / "catalog_pin_check.py")
cpc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cpc)

MANIFEST = """name: demo
version: 0.2.0
provides_tools:
  - demo_a
  - demo_b
provides_hooks:
  - pre_tool_call
python_dependencies:
  - "dep>=1"
"""

CATALOG = """name: demo
version: "0.1.0"
sha: "abc123"
capabilities:
  provides_tools:
    - demo_a
  provides_hooks: []
"""


def test_parse_surface_reads_block_and_inline_lists():
    local = cpc.parse_surface(MANIFEST)
    assert local["provides_tools"] == ["demo_a", "demo_b"]
    assert local["provides_hooks"] == ["pre_tool_call"]
    assert local["python_dependencies"] == ["dep>=1"]

    catalog = cpc.parse_surface(CATALOG)
    assert catalog["provides_tools"] == ["demo_a"]
    assert catalog.get("provides_hooks", []) == []


def test_surface_added_flags_new_tools_and_hooks():
    local = cpc.parse_surface(MANIFEST)
    catalog = cpc.parse_surface(CATALOG)
    added = cpc.surface_added(catalog, local)
    assert added["provides_tools"] == ["demo_b"]
    assert added["provides_hooks"] == ["pre_tool_call"]
    assert added["python_dependencies"] == ["dep>=1"]


def test_classify_changed_files_separates_runtime_from_docs():
    files = ["README.md", "CHANGELOG.md", ".github/workflows/tests.yml",
             "tests/test_x.py", "scripts/release_notes.py",
             "tools.py", "xiaoai/client.py"]
    assert cpc.classify_changed_files(files) == ["tools.py", "xiaoai/client.py"]


def test_decide_up_to_date():
    d, _ = cpc.decide({"sha": "abc", "version": "0.2.0"},
                      {"sha": "abc", "version": "0.2.0"}, {}, [])
    assert d == "UP_TO_DATE"


def test_decide_repin_required_on_surface_widening():
    d, reason = cpc.decide({"sha": "new", "version": "0.2.0"},
                           {"sha": "abc", "version": "0.1.0"},
                           {"provides_hooks": ["pre_tool_call"]}, [])
    assert d == "REPIN_REQUIRED"
    assert "surface widened" in reason


def test_decide_repin_required_on_runtime_change():
    d, reason = cpc.decide({"sha": "new", "version": "0.2.0"},
                           {"sha": "abc", "version": "0.1.0"}, {},
                           ["tools.py", "README.md"])
    assert d == "REPIN_REQUIRED"
    assert "tools.py" in reason


def test_decide_docs_ci_only():
    d, _ = cpc.decide({"sha": "new", "version": "0.2.0"},
                      {"sha": "abc", "version": "0.2.0"}, {},
                      ["README.md", "CHANGELOG.md", ".github/workflows/tests.yml"])
    assert d == "DOCS_CI_ONLY"


def test_decide_unknown_pin_history_needs_manual_review():
    d, reason = cpc.decide({"sha": "new", "version": "0.2.0"},
                           {"sha": "abc", "version": "0.1.0"}, {}, None)
    assert d == "REPIN_REQUIRED"
    assert "not in local git history" in reason
