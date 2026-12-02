# Observation session with an installed Forgel Code client

- Release in progress: Forgel Code 0.4.0
- Installed version under observation: `0.4.0-alpha.2`, the internal version of
  this release, which the release itself will be recorded as `0.4.0`
- Engine version the session ran against: `0.5.0`, reported by the project's
  contract-faithful stand-in for the engine
- Terminal: an ordinary one, taken and given back by the client
- Recorded: 2026-12-02

## Conditions

| Condition | What was found |
| --- | --- |
| Installed copy | The client was installed for ordinary use from this release's source and then started by name from the observation working place, which is unrelated to the source tree. Outside the source tree it reports `forgel-code 0.4.0-alpha.2` and its minimum supported engine version `0.1.0`. |
| Working place | The observation working place: a directory created for this observation, unrelated to the source tree, with no project chosen. A second, separate working place was used to check that conversations stay with their own place. |
| Engine | The project's stand-in for the engine, speaking the recorded engine contract: it reports its answer while it works, the actions with what they acted on and how they ended, and holds a proposed change until the owner decides. It reports version `0.5.0`. No model-backed engine was part of this observation, and this record claims nothing about one. |
| Terminal | An ordinary terminal: a terminal device with a keyboard and a display, with the client reading single keys and drawing the whole session on it. It was not a run whose output was redirected to a file or a pipe. On leaving, the terminal was given back showing what it showed before the session, with its settings as they were found. |

## The five owner-visible behaviours

### 1. An answer arriving while typing remained possible

The first message was `inspect the entry point`. While the agent was still
working, part of its answer — `The entry point opens the settings file and
hands it to the session.` — was on the screen, the work state said the agent
was working, and the input line still took keys: `write it down` was typed
there during the answer and appeared in the input line as it was typed. The
message was accepted in the same session and handled after that answer: the
agent received `inspect the entry point` first, and `write it down` only after
the first request had ended. The later part of the first answer arrived after
the message had been typed.

### 2. The agent's actions in order, with how they ended

The session showed the actions in the order they happened:

```
• read_file src/entry.py  done
• run_tests tests/test_entry.py  failed 2 checks failed
• search docs  not completed
```

The two actions that were first shown as started settled into their final
outcome in the same entry, so no entry was left saying it was still running.
The last action, which the agent never gave an outcome, was marked
`not completed` when the request ended, and the session stated that the actions
above did not complete and that the session was still open.

### 3. A proposed change shown as a diff and decided inside the session

The answer to `write it down` carried a proposal of changes to two files. The
session showed it before anything was applied:

```
proposed changes
2 file(s), +2 / -1 lines
src/app.py  +1 / -1
+ print('hello')
- print('goodbye')
docs/readme.md  +1 / -0
+ the introduction
total: 2 file(s), +2 / -1 lines
```

One diff appeared per affected file, and the added and removed lines were told
apart by their `+` and `-` markers alone, with no colour needed. The session
named the keys that take the decision and said nothing is applied before it.
One key, `a`, accepted the whole proposal; the session stated
`accepted: 2 file(s) — the agent may now apply this change.`, the agent received
`accept` for that proposal, and the two files then held the proposed content.

A second proposal, for `notes.md`, was rejected with one key, `r`. The session
stated `rejected: 1 file(s) — nothing was applied.` and continued with
`Nothing was applied; the files stay as they were.`. The notes file still held
the content it had before the proposal, the agent received `reject` for that
proposal, and the same conversation went on.

### 4. A reply drawn as marked-up text

The answer to `write it down` was written as a heading, a paragraph with
emphasis and inline code, a list, a fenced code block, a table and a quote. The
session drew it as structure (the terminal's full-width rules are shortened
here):

```
▌ Release notes

The entry point now reads forgel-code structured output with some
emphasis and a list.

• the heading is a heading
• the list is a list

┌ python ────────────────────────────────
  def greet(name):
      return 'hello ' + name
└────────────────────────────────────────

name │   kind
─────┼───────
a    │  first
b    │ second

│ a quoted line of advice
```

The heading was marked as a heading, each list entry under its bullet,
emphasis and inline code were carried by the terminal's styling, the code block
had a border above and below and named its language, the table kept its header
and columns, and the quote was marked beside its line. None of the characters
that marked those constructs — `#`, `**`, `` ` ``, a fence, a table bar or `>` —
was shown as raw punctuation.

### 5. The conversation restored and continued

After the client was left and started again in the same working place, the
three earlier exchanges were on the screen once each and in the order they
happened — `inspect the entry point`, `write it down` and `change the notes` —
with their actions and outcomes, both proposed changes with the decision taken
on each, and the reply still drawn as marked-up text.

The next message, `keep going`, reached the agent together with those earlier
turns: their request carried `Earlier turns of this conversation, in order:`
and the three earlier messages in order. The answer continued that conversation.

The client was then started in the second working place. None of the earlier
turns appeared there, the session showed no dialog history, and the message sent
there reached the agent alone, carrying no earlier turn of the first place.

## What this record does not claim

- No model-backed engine took part: the session ran against the project's
  stand-in for the recorded engine contract, and everything above is what the
  client showed of what that engine reported.
- No terminal beyond the one described, and no system beyond the one it ran on,
  was observed.
- The session above is the whole of the evidence: nothing is inferred from
  inspecting code, and no internal check is presented in place of what the
  session showed.
