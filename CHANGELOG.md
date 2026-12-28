# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-28

### Added
- **Sensitive-operation approval**: new `pre_tool_call` hook gates `xiaoai_login`, `xiaoai_play`, `xiaoai_say`, `xiaoai_stop` through Hermes' approval gate with action-scoped `rule_key`s (account/speaker + content hash); invalid or permission-denied calls are blocked before prompting; read-only tools are not gated.
- Capability-scoped permission model (`xiaoai_permissions`: `read`,`auth`,`control`; default all three) enforced in handlers and the hook; unknown scopes fail closed.
- Fine-grained speaker authorization via `xiaoai_allowed_dids` (did allowlist across listing, explicit/default/auto did resolution, and the approval hook).
- Tool-call idempotency for the mutating tools (`idempotency_key`, 10-minute replay window, errors not cached, conflict refused, approval skipped for cached replays).
- Execution audit log (`xiaoai_audit_log`, default on): `audit.jsonl` JSONL with tool/action/target/outcome/duration and hashed text/URL/idempotency keys only; 1 MB rotation.
- Configurable HTTP timeout `xiaoai_timeout_seconds` (5–120 s, default 30) applied to every Xiaomi request (login flow and MiNA calls).
- `RELEASING.md` + `scripts/catalog_pin_check.py`: release checklist and automated check for whether the official catalog commit pin must move.

### Changed
- `plugin.yaml` now declares `provides_hooks: [pre_tool_call]` and the new settings; `xiaoai_play`/`xiaoai_say`/`xiaoai_stop`/`xiaoai_login` schemas gain the optional `idempotency_key`.
- **Catalog surface change**: adding the `pre_tool_call` hook widens the plugin surface — users update with consent (Hermes `RepinConsentRequired`).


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

[Unreleased]: https://github.com/dashiming/hermes-xiaoai-speaker/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/dashiming/hermes-xiaoai-speaker/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/dashiming/hermes-xiaoai-speaker/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/dashiming/hermes-xiaoai-speaker/releases/tag/v0.1.0
