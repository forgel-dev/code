# Release plan 0.10.0

- Repository: `code`
- Project: `forgel-1d2bf685`
- Release train: `20261214184720470682_deliver-live-uninterrupted-visibility-of-release`
- Request: Deliver live, uninterrupted visibility of release work in Forgel Code — the real actions of the models and the runtime at every stage, together with task status changes and release stage transitions, from request submission to release completion — and fix the remaining client defects: stray input-frame artifacts on window resize, unbounded history on start, a task list that dumps full requirements documents instead of a structured colour-coded view with detail shown only for a selected task, and the lack of a live indicator that a request is being processed.
- Class: minor
- Preset: python
- Version files: none
- Created: 2026-12-14T19:08:36+00:00

## What is included

- Bound the history shown on client startup (`20261214190835_bound-the-history-shown-on-client-startu`, done)
- Present the release task list as a structured colour-coded view with a structured detail view (`20261214190835_present-the-release-task-list-as-a-struc`, done)
- Redraw the input frame cleanly on terminal resize (`20261214190835_redraw-the-input-frame-cleanly-on-termin`, done)
- Render the live activity stream continuously in the client (`20261214190835_render-the-live-activity-stream-continuo`, done)
- Show a persistent live indicator of the current action while a request is in flight (`20261214190835_show-a-persistent-live-indicator-of-the-`, done)

## Artifacts

- Changelog: `CHANGELOG.md`
- Release record: `releases/0.10.0/release.md`
