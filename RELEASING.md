# Releasing & the official Hermes catalog pin

Every release must answer one question: **does the official catalog pin
(`plugin-catalog/<name>.yaml` in `NousResearch/hermes-agent`) need to move to
this release?** The catalog installs from an immutable 40-char commit `sha`
and a sha-pinned `docs_url`, so users only receive a release through
`hermes plugins install/update` after the catalog entry points at it.

## Decision rule

**Update the catalog pin** (open/refresh a PR against `NousResearch/hermes-agent`)
when the release includes any of:

- runtime code changes (`tools.py`, `__init__.py`, `xiaoai/`, `xiaomi_home/`) —
  bug fixes, security fixes, behaviour changes, new features, schema changes
  that alter how tools run;
- manifest surface changes in `plugin.yaml`: `provides_tools`,
  `provides_hooks`, `provides_middleware`, `provides_model_providers`,
  `capabilities`, `python_dependencies`, `requires_hermes`, or a new
  `config_schema` setting users need to know about;
- documentation users read through the catalog (`docs_url` is sha-pinned, so
  README fixes also go stale).

A **docs/CI-only release** (no runtime file and no manifest surface change —
e.g. CI workflow, CHANGELOG, SECURITY, release tooling) may leave the pin
unchanged; record “catalog pin unchanged — docs/CI only” in the release
notes / CHANGELOG. When in doubt, repin.

> Surface widening: Hermes will not silently widen an installed plugin. If
> the new manifest adds tools, hooks, capabilities, Python deps or a Desktop
> half compared to the pinned install, `hermes plugins update` raises
> `RepinConsentRequired` and prompts the user to confirm. Say so in the
> catalog PR description and release notes.

## Checklist

1. **Version & changelog** — bump `version` in `plugin.yaml` and
   `pyproject.toml`; move `CHANGELOG.md` Unreleased notes under the new
   version.
2. **Verify** — `python3 -m pytest -q` (and `hermes plugins validate .
   --install-deps` when Hermes is available).
3. **Commit, push `main`, tag**: `git tag -a vX.Y.Z -m "..." && git push
   origin vX.Y.Z`. The release workflow checks the tag matches
   `plugin.yaml`'s version, runs the tests and publishes a GitHub Release
   whose notes are generated from Conventional Commits by
   `scripts/release_notes.py`.
4. **Decide the catalog pin** — run:
   ```
   python3 scripts/catalog_pin_check.py            # human report (JSON)
   python3 scripts/catalog_pin_check.py --check    # exit 2 when a decision is pending
   ```
   The report compares local version/HEAD/surface with the upstream catalog
   entry and classifies changes since the pin:
   - `UP_TO_DATE` → nothing to do.
   - `REPIN_REQUIRED` → update `plugin-catalog/<name>.yaml` in a clone of
     `dashiming/hermes-agent` (branch `catalog/<name>`): set `sha` to the
     release commit (full 40 hex), `version` to the new version, update
     `docs_url` to the same sha, update `capabilities` (`provides_tools`,
     `provides_hooks`, …), `description`/`known_issues` if behaviour or
     disclosures changed. Validate with
     `python3 scripts/validate_plugin_catalog.py plugin-catalog/<name>.yaml`,
     push, and open/refresh a PR against `NousResearch/hermes-agent`.
   - `DOCS_CI_ONLY` → pin optional; record the decision in the release
     notes and CHANGELOG.
5. **After merge** — confirm upstream `plugin-catalog/<name>.yaml` on `main`
   pins the new sha, then sync this repo's `CATALOG_ENTRY.draft.yaml` with
   the merged upstream entry.

## Weekly maintenance

A read-only check (issues/PRs, CI, drift between this repo and the upstream
catalog pin) runs weekly; any release prepared between runs still follows
this checklist.
