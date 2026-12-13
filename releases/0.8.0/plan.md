# Release plan 0.8.0

- Repository: `code`
- Project: `forgel-1d2bf685`
- Release train: `20261210101346434206_make-the-forgel-code-terminal-client-redraw-clea`
- Request: Make the Forgel Code terminal client redraw cleanly after a window resize, paste multi-line text without sending it, let agents that need a decision ask the owner structured single- and multi-select questions rendered like Claude Code, keep exactly two project modes (an explicitly set project or none, with engine inheritance removed), and reach the engine's commands through a slash suggestion list that leaves hand-typing and ordinary arrow and Enter behaviour intact — all proven by real-terminal end-to-end verification that fails on regression.
- Class: minor
- Preset: python
- Version files: none
- Created: 2026-12-10T10:36:31+00:00

## What is included

- Apply exactly two project modes in the client (`20261210103630_apply-exactly-two-project-modes-in-the-c`, done)
- Insert pasted multi-line text without sending it (`20261210103630_insert-pasted-multi-line-text-without-se`, done)
- Offer slash-command suggestions in the client (`20261210103630_offer-slash-command-suggestions-in-the-c`, done)
- Redraw the client screen cleanly after a terminal resize (`20261210103630_redraw-the-client-screen-cleanly-after-a`, done)
- Render agent questions and return the owner's answer in the client (`20261210103630_render-agent-questions-and-return-the-ow`, done)
- Show and answer agent questions, and show every daemon message when no project is set (`20261210193348_show-and-answer-agent-questions-and-show`, done)
- Deliver the agent question surface and the unfiltered no-project mode in the client (`20261210193515_deliver-the-agent-question-surface-and-t`, done)
- Make the installed client's bounded stop reliable (`20261212203809_make-the-installed-client-s-bounded-stop`, done)
- Land the escalated test-harness edits from the bounded-stop and client work (`20261213000211_land-the-escalated-test-harness-edits-fr`, done)

## Artifacts

- Changelog: `CHANGELOG.md`
- Release record: `releases/0.8.0/release.md`
