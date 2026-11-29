# Release plan 0.3.0

- Repository: `code`
- Project: `forgel-1d2bf685`
- Release train: `20261124145530795459_make-forgel-and-forgel-code-install-and-run-as-o`
- Request: Make Forgel and Forgel Code install and run as one working pair: give the engine `forgel` its own installer, add a mode of the Forgel Code installer that installs both binaries together (offered by default in the README, idempotent — when the engine is already present it compares versions and installs only a strictly newer one), and introduce a declared minimum supported engine version for Forgel Code, checked at startup, so a missing or too-old engine produces a clear actionable message instead of `engine forgel: executable not found: forgel`.
- Class: minor
- Preset: python
- Version files: `forgel_code/__init__.py`
- Created: 2026-11-24T15:22:48+00:00

## What is included

- Add the combined engine and client install mode (`20261124152248_add-the-combined-engine-and-client-insta`, done)
- Check the engine version at client startup (`20261124152248_check-the-engine-version-at-client-start`, done)
- Declare the minimum supported engine version in the client (`20261124152248_declare-the-minimum-supported-engine-ver`, done)
- Document the combined install and minimum engine version (`20261124152248_document-the-combined-install-and-minimu`, done)
- Release audit: `engine_present_version` runs `forgel --version --json` and reads `payload["engi (`20261128085012_release-audit-engine-present-version-run`, done)
- Release audit: The combined-install tests use `tests/stub_engine_install.py`, which encodes the (`20261128085012_release-audit-the-combined-install-tests`, cancelled)
- Release audit: The combined installer invokes `"$ENGINE_INSTALLER" --source ... --available-ver (`20261128085012_release-audit-the-combined-installer-inv`, cancelled)
- Release audit: The release's central promise — one documented command installs and runs a worki (`20261128234052_release-audit-the-release-s-central-prom`, done)
- Release audit: The documented one-command install producing a working client-and-engine pair is (`20261129032428_release-audit-the-documented-one-command`, done)
- Release audit: A user running the documented default installation must end up with a working cl (`20261129180758_release-audit-a-user-running-the-documen`, done)

## Artifacts

- Changelog: `CHANGELOG.md`
- Release record: `releases/0.3.0/release.md`
