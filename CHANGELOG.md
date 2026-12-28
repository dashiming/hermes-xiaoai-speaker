# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.1] - 2026-12-28

### Added
- CI workflow (`.github/workflows/tests.yml`): pytest on Ubuntu with Python 3.10–3.13 (pure standard library — no runtime dependencies).
- Release workflow (`.github/workflows/release.yml`): on a `v*` tag, checks that the tag matches `plugin.yaml`'s version, re-runs the test suite, and publishes a GitHub Release with notes generated from the commit history by `scripts/release_notes.py` (Conventional Commit categories).
- `CHANGELOG.md`, `SECURITY.md`, and private vulnerability reporting enabled for the repository.
- `CATALOG_ENTRY.draft.yaml` synced with the merged upstream `plugin-catalog/xiaoai-speaker.yaml`.

### Changed
- No runtime behaviour changes in this release; it is a maintenance/CI release.

## [0.1.0] - 2026-12-28

Initial public release, admitted to the official Hermes plugin catalog (see the catalog PR merged 2026-12-28) and tagged at the catalog-pinned commit. See the [v0.1.0 release notes](https://github.com/dashiming/hermes-xiaoai-speaker/releases/tag/v0.1.0) for the full feature list.

### Added
- Control XiaoAi smart speakers: `xiaoai_login`, `xiaoai_devices`, `xiaoai_play`, `xiaoai_say`, `xiaoai_stop`, `xiaoai_status` (standard library only).
- Session recovery: rejected discovery is an error (never an empty list, never cached) and triggers one silent refresh; errors carry recovery categories (`auth_confirmed` / `auth_suspected` / `api_business` / `transport_failure` / `login_failure`).
- Cookie host allowlist with redirect validation; 126 tests; live-verified against LX05/LX06.
- Canonical Apache-2.0 `LICENSE`; recovery/approval hardening and live-verified behaviour documented in the README.

[Unreleased]: https://github.com/dashiming/hermes-xiaoai-speaker/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/dashiming/hermes-xiaoai-speaker/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/dashiming/hermes-xiaoai-speaker/releases/tag/v0.1.0
