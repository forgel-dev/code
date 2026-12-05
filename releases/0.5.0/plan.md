# Release plan 0.5.0

- Repository: `code`
- Project: `forgel-1d2bf685`
- Release train: `20261202180122204305_forgel-code-usable-terminal-session-and-real-ter`
- Request: The owner reports that the released Forgel Code client cannot be used in practice: almost any terminal action (scrolling, selecting text) makes the status message print again, a mouse selection immediately disappears so text cannot be copied, and typed characters appear with a visible delay of roughly half a second. The owner suspects the interactive behaviour was never exercised in a real terminal and asks for a full end-to-end verification that drives the real client in a real terminal (container-based or equivalent) through the main usage scenarios: typing text, entering commands, scrolling, selecting and copying, and the different answer formats such as diffs and markdown. The request is to make the client behave like a normal terminal application and to prove it with real-terminal end-to-end verification that fails when these basic behaviours regress.
- Class: minor
- Preset: python
- Version files: none
- Created: 2026-12-03T12:03:19+00:00

## What is included

- Forgel Code: usable terminal session and real-terminal end-to-end verification (`20261202180122_forgel-code-usable-terminal-session-and-`, cancelled)
- Keep diffs and the in-session decision readable in the terminal (`20261203111750_keep-diffs-and-the-in-session-decision-r`, cancelled)
- Leave already written output untouched so selection and copy work (`20261203111750_leave-already-written-output-untouched-s`, cancelled)
- Make typed characters appear promptly in the session (`20261203111750_make-typed-characters-appear-promptly-in`, cancelled)
- Render markdown, code and long answers correctly in the terminal (`20261203111750_render-markdown-code-and-long-answers-co`, cancelled)
- Stop re-printing the status message on scroll, selection and idle time (`20261203111750_stop-re-printing-the-status-message-on-s`, cancelled)
- Confine in-place redrawing to the line being edited (`20261203120319_confine-in-place-redrawing-to-the-line-b`, done)
- Draw answers as the constructs they are written with (`20261203120319_draw-answers-as-the-constructs-they-are-`, done)
- Echo typed characters immediately (`20261203120319_echo-typed-characters-immediately`, done)
- Write nothing while the owner is not typing (`20261203120319_write-nothing-while-the-owner-is-not-typ`, done)

## Artifacts

- Changelog: `CHANGELOG.md`
- Release record: `releases/0.5.0/release.md`
