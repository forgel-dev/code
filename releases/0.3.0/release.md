# Release 0.3.0

- Tag: `v0.3.0`
- Date: 2026-11-29
- Project: `forgel-1d2bf685`
- Release train: `20261124145530795459_make-forgel-and-forgel-code-install-and-run-as-o`
- Preset: python
- Version files: `forgel_code/__init__.py`
- GitHub release: https://github.com/forgel-dev/code/releases/tag/v0.3.0

## Tasks

- Add the combined engine and client install mode (`20261124152248_add-the-combined-engine-and-client-insta`)
- Check the engine version at client startup (`20261124152248_check-the-engine-version-at-client-start`)
- Declare the minimum supported engine version in the client (`20261124152248_declare-the-minimum-supported-engine-ver`)
- Document the combined install and minimum engine version (`20261124152248_document-the-combined-install-and-minimu`)
- Release audit: `engine_present_version` runs `forgel --version --json` and reads `payload["engi (`20261128085012_release-audit-engine-present-version-run`)
- Release audit: The combined-install tests use `tests/stub_engine_install.py`, which encodes the (`20261128085012_release-audit-the-combined-install-tests`)
- Release audit: The combined installer invokes `"$ENGINE_INSTALLER" --source ... --available-ver (`20261128085012_release-audit-the-combined-installer-inv`)
- Release audit: The release's central promise — one documented command installs and runs a worki (`20261128234052_release-audit-the-release-s-central-prom`)
- Release audit: The documented one-command install producing a working client-and-engine pair is (`20261129032428_release-audit-the-documented-one-command`)
- Release audit: A user running the documented default installation must end up with a working cl (`20261129180758_release-audit-a-user-running-the-documen`)
