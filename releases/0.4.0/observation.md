# Observation session with an installed Forgel Code client

- Release in progress: Forgel Code 0.4.0
- Installed version under observation: `0.4.0-alpha.1`, the internal version of
  this release, which the release itself is recorded as `0.4.0`
- Observation sessions attempted: one
- Recorded: 2026-12-02

## Result

The installed copy's version identity was observed: installed from this
release's own source, it reports exactly the version that source declares. No
interactive session was held with an engine able to answer a free-form request,
so this record confirms nothing about the interactive behaviour of the release.
It carries nothing over from the earlier observation of a `0.3.0` copy, which is
an older release and is not evidence for this one.

## Conditions

| Condition | What was found |
| --- | --- |
| Installed copy | The client was installed for ordinary use with this repository's installer, from this release's source, into a user prefix, then started from a directory unrelated to the source tree with no engine present, no project chosen and the sources then removed. It reported `forgel-code 0.4.0-alpha.1` together with minimum supported engine `0.1.0`. |
| Working project | None. The engine lists no projects, and project-scoped work is refused with `no project selected`. |
| Engine answering | Not observed. No engine able to answer a free-form request was available to the recorder, so neither the sufficient pairing nor the reduced-readiness pairing was observed with the released engine. |
| Ordinary terminal | No interactive terminal session was available to the recorder. |

## What was attempted

1. Install the client for ordinary use from this release's source. Done: the
   installed copy reports `forgel-code 0.4.0-alpha.1` and its minimum supported
   engine version `0.1.0` from outside the source tree, and still does after the
   sources are removed.
2. Open a working project. None exists, and the engine refuses project-scoped
   work until one is selected.
3. Obtain an engine that answers a free-form request. Not obtained: no engine
   with a configured model was available to the recorder.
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

The installed copy is confirmed to report the version of the source it was
installed from, which is `0.4.0-alpha.1` for this release. The release itself is
recorded as `0.4.0`, and the copy a reader installs reports the version its own
source declares. Nothing here is evidence of the owner-visible interactive
behaviour: that session still has to be held and recorded by a person at an
ordinary terminal, in a working project, with an engine configured to answer
free-form requests. This record should then be replaced by what that session
actually showed, not extended from internal checks.

## Owner-facing instructions

The instructions for installing, updating and starting the client were read.
They describe one path for a released client and name no version of their own.
The interactive behaviours listed above remain unconfirmed by this record.
