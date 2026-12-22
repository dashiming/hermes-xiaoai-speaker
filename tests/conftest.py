"""Test bootstrap: import the plugin directory as the package ``xiaoai_speaker_plugin``.

Mirrors the official homeassistant plugin's conftest: the Hermes plugin loader
imports a directory plugin as a package, so tests mirror that under a stable
alias. The repo root is removed from ``sys.path`` so this plugin's ``tools.py``
cannot shadow core's ``tools`` package, and the root is collected as a plain
directory (its ``__init__.py`` has relative imports pytest cannot resolve
standalone).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PACKAGE = "xiaoai_speaker_plugin"
_ROOT = Path(__file__).resolve().parents[1]

# ``python -m pytest`` from the repo root puts the root on sys.path, where this
# plugin's ``tools.py`` would shadow core's ``tools`` package when core is imported.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != _ROOT]


def _load_plugin_package():
    if PACKAGE in sys.modules:
        return sys.modules[PACKAGE]
    spec = importlib.util.spec_from_file_location(
        PACKAGE, _ROOT / "__init__.py", submodule_search_locations=[str(_ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
    return module


plugin = _load_plugin_package()

# Expose the plugin's ``xiaoai`` subpackage as a top-level module so tests can
# import ``xiaoai.client`` / ``xiaoai.mina`` / ``xiaoai.storage`` directly and
# monkeypatch the single transport seam (``xiaoai.client.http_get_post``).
import importlib  # noqa: E402

for _sub in ("client", "mina", "storage"):
    importlib.import_module(f"xiaoai_speaker_plugin.xiaoai.{_sub}")
sys.modules.setdefault("xiaoai", importlib.import_module("xiaoai_speaker_plugin.xiaoai"))
for _sub in ("client", "mina", "storage"):
    sys.modules.setdefault(
        f"xiaoai.{_sub}",
        importlib.import_module(f"xiaoai_speaker_plugin.xiaoai.{_sub}"))


class _RepoRootIsNotATestPackage:
    """The repo root *is* the plugin package (it has an ``__init__.py`` with relative
    imports), so pytest would collect it as a test ``Package`` and import that
    ``__init__.py`` standalone during setup, where the relative imports cannot
    resolve. Collect the root as a plain directory instead."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == _ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("xiaoai-speaker-repo-root"):
        config.pluginmanager.register(_RepoRootIsNotATestPackage(), "xiaoai-speaker-repo-root")


@pytest.fixture
def plugin_module():
    return plugin


@pytest.fixture(autouse=True)
def isolated_session():
    """Every test starts with a clean in-memory session + device cache."""
    tools = plugin.tools
    tools._set_session(None)
    tools._device_cache["devices"] = None
    tools._device_cache["fetched_at"] = 0.0
    tools.set_settings_provider(None)
    yield
    tools._set_session(None)
    tools._device_cache["devices"] = None
    tools._device_cache["fetched_at"] = 0.0
    tools.set_settings_provider(None)
