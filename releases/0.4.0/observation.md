# Observation session with an installed Forgel Code client

- Release in progress: Forgel Code 0.4.0
- Observation sessions attempted: one
- Recorded: 2026-12-02

## Result

The observation could not be made. This record claims no behaviour of an
interactive session, and the gap the release audit reported stays open.

## Conditions

| Condition | What was found |
| --- | --- |
| Installed copy | The client was installed for ordinary use with this repository's installer into the account's user prefix (client-only, shell profile left untouched), then started from a directory unrelated to the source tree. It reported `forgel-code 0.3.0` and minimum supported engine `0.1.0`. |
| Working project | None. The engine lists no projects, and project-scoped work is refused with `no project selected`. |
| Engine answering | An installed `forgel` engine at `0.1.0` answers its version report, which satisfies the client's minimum. The engine's readiness report says `model not configured; free text disabled`, so it cannot answer a free-form request. |
| Ordinary terminal | No interactive terminal session was available to the recorder. |

## What was attempted

1. Install the client for ordinary use. Done: the installed copy reports its
   version and its minimum engine version from outside the source tree.
2. Open a working project. None exists, and the engine refuses project-scoped
   work until one is selected.
3. Obtain an engine that answers a free-form request. The installed engine
   answers its version, but reports that its model is not configured, so free
   text is disabled.
4. Hold one interactive session and observe the required behaviours. Not held:
   no working project, no engine able to answer, and no interactive terminal
   were available to the recorder.
5. Restart the client and continue the conversation. There was no conversation
   to restore.

## Required behaviours

| Behaviour | Observation |
| --- | --- |
| An answer arriving while the input line stayed usable, and a further message typed during that answer being accepted in the same session | not observed |
| The agent's actions in the order they occurred, each with what it acted on and how it ended | not observed |
| A file change shown as a diff with distinguishable additions and removals, and the decision on it taken inside the session | not observed |
| A reply rendered as marked-up text with a heading, a list, emphasis, inline code, a code block, a table and a quote | not observed |
| The earlier conversation visible after a client restart, and a new message continuing it with its earlier context | not observed |

## What this means

Nothing here is evidence of the owner-visible behaviour, and nothing here is
taken from the project's automated checks. The session still has to be held and
recorded by a person at an ordinary terminal, in a working project, with an
engine configured to answer free-form requests. This record should then be
replaced by what that session actually showed, not extended from internal
checks.

## Owner-facing instructions

The instructions for starting and using the client were read. They describe the
behaviours listed above, which this record does not confirm. They were not
changed, and nothing observed here contradicts them.
