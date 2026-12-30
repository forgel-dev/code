# Release plan 0.16.0

- Repository: `code`
- Project: `forgel-1d2bf685`
- Release train: `20261227170300647839_make-forgel-code-and-the-engine-report-work-trut`
- Request: Make Forgel Code and the engine report work truthfully and pick up owner messages between steps: a sent message never disappears, a queued message is taken between individual steps of every agent at every stage, the screen shows a live two-line project/release/task block with real stages beneath the input plus concrete actions, code diffs and release history in the main area, and the chat agent answers any question about the current state accurately and in plain language.
- Class: minor
- Preset: python
- Version files: none
- Created: 2026-12-27T17:42:41+00:00

## What is included

- Keep a sent message visible until the work output for it appears (`20261227174240_keep-a-sent-message-visible-until-the-wo`, done)
- Show a two-line live project, release and task block below the input window (`20261227174240_show-a-two-line-live-project-release-and`, done)
- Show concrete work actions, one-page diffs with a truncation marker and release history in the main area (`20261227174240_show-concrete-work-actions-one-page-diff`, done)
- Complete a remote daemon session in Forgel Code and keep the client repository's checks green (`20261229193413_complete-a-remote-daemon-session-in-forg`, done)
- Keep an arriving answer arriving while the owner types in Forgel Code (`20261230040927_keep-an-arriving-answer-arriving-while-t`, done)
- Install Forgel Code from its source snapshot without relying on an external text-search utility (`20261230054521_install-forgel-code-from-its-source-snap`, done)

## Artifacts

- Changelog: `CHANGELOG.md`
- Release record: `releases/0.16.0/release.md`
