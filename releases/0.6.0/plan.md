# Release plan 0.6.0

- Repository: `code`
- Project: `forgel-1d2bf685`
- Release train: `20261205174207213401_rework-the-forgel-code-terminal-client-s-screen-`
- Request: Rework the Forgel Code terminal client's screen so that it opens with an ASCII logo together with the engine version and the Forgel Code version, shows a compact working-state section of at most two rows for the selected project — the task in progress, the last completed task with a count of completed tasks and the next queued task with a count of tasks still queued, or a plain statement that no project is selected — instead of printing the entire completed-task history, and gives the current project, the task list, the current work and the input window visually distinct colours with a border around the input window; all of it proven by the client's real-terminal end-to-end verification, which must still fail on repeated status output, a vanishing selection or a delayed keystroke.
- Class: minor
- Preset: python
- Version files: none
- Created: 2026-12-05T19:08:06+00:00

## What is included

- Jedem Bildschirmbereich eine eigene Farbe geben und das Eingabefenster umranden (`20261205175634_jedem-bildschirmbereich-eine-eigene-farb`, cancelled)
- Kompakte Arbeitszustands-Sektion statt Aufgabenhistorie anzeigen (`20261205175634_kompakte-arbeitszustands-sektion-statt-a`, cancelled)
- Sitzung mit Logo und beiden Versionen eröffnen (`20261205175634_sitzung-mit-logo-und-beiden-versionen-er`, cancelled)
- Give each screen region its own colour and border the input window (`20261205190805_give-each-screen-region-its-own-colour-a`, done)
- Open the session with an ASCII logo and both product versions (`20261205190805_open-the-session-with-an-ascii-logo-and-`, done)
- Show a compact project-scoped work state instead of the task history (`20261205190805_show-a-compact-project-scoped-work-state`, done)
- Release audit: After the owner selects a project, the client's resume command reports 'invalid (`20261206133321_release-audit-after-the-owner-selects-a-`, done)

## Artifacts

- Changelog: `CHANGELOG.md`
- Release record: `releases/0.6.0/release.md`
