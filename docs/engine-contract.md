# Engine contract

Forgel Code depends on the interfaces below and on no other. This file is their
single record. It is derived from the engine side this project publishes — the
documentation published with the engine source for installing the engine,
confirming an installation and answering which version a target would install
— not from the client's own assumptions. Every part of the client, and the
stand-in engine used to exercise it without a real one, expresses only what is
written here.

The engine's published install documentation is the source of this record: its
sections on installing the engine for one user, confirming the installation
with `forgel version --json`, answering which version a target would install
with `--resolve`, and removing the installation. The engine's own installer is
the source for the modes, inputs and the forms it accepts while reading a
version report. The engine's published command surface is the source for the
options each client-facing command declares, and its published project state is
the source for the release and the release stage that state reports.

## 1. Obtaining the engine's own installation

The engine publishes its installer as `install.sh` beside its source. A local
engine source is used as it is. A remote engine source is read at the release
it publishes: the source names its release at `/releases/latest`, and that
release's source archive (`/archive/refs/tags/<tag>.tar.gz`) carries
`install.sh`. The source's default branch is never read, so an unreleased
engine is never offered or installed.

Guaranteed by the engine side: the engine source and the release it publishes
carry `install.sh`, and the released source declares the version its installer
installs.

Not part of the interface: where inside the unpacked tree the installer sits.
The run locates it.

## 2. The engine installer's modes and inputs

`sh install.sh` installs the target its inputs select. `sh install.sh --resolve`
answers which version the same inputs would install and changes nothing.
`sh install.sh --uninstall` removes the installation. The client uses the first
two and never the removal mode.

Inputs are read from the environment and never prompted for:

| Input | Default | Meaning |
| --- | --- | --- |
| `FORGEL_SOURCE` | the official distribution channel (PyPI) | the engine source tree, or a channel address |
| `FORGEL_REF` | the latest stable release | a release version, or `latest` |
| `FORGEL_PYTHON` | a supported interpreter already on `PATH` | the runtime interpreter used to create the installation's dependency environment |
| `FORGEL_INSTALL_ROOT` | `~/.local/share/forgel` | the install location |
| `FORGEL_BIN_DIR` | `~/.local/bin` | the directory that holds the `forgel` command |

Guaranteed: both modes read the same inputs, so resolving a target and then
installing with the same inputs installs exactly the resolved version.
Standard output carries exactly one plain value — the engine version for a
plain run and for `--resolve`, the outcome line for `--uninstall`. Progress
and every failure message go to standard error. A failure exits non-zero,
names the cause and the next action, and prints no version.

Not guaranteed: the wording of progress and failure text; the client never
reads it.

## 2a. The engine installation's dependency environment

Every engine installation and update creates and owns a dedicated dependency
environment and places in it the engine's runtime dependencies, including its
repository-hosting integration and its token and cost accounting. The engine
installation reaches that environment at `venv` inside `FORGEL_INSTALL_ROOT`,
and its interpreter is `venv/bin/python` there. The installed engine and its
background worker start only from that environment and never from the runtime
that carried out the installation or from packages installed elsewhere on the
machine.

Guaranteed by the engine side: after a successful engine installation the
dependency environment the installation created is reached at
`<FORGEL_INSTALL_ROOT>/venv`, its interpreter is `<FORGEL_INSTALL_ROOT>/venv/bin/python`,
and that interpreter belongs to the environment the engine runs from. A client
installed together with the engine shares that same environment: it places
itself in the environment the engine installation created, and its launcher runs
that environment's interpreter, so every installed entry point and launcher
starts from that one dependency set. When the engine installation is kept
rather than installed, the environment it created earlier stays the one reached
at that location.

Not guaranteed: any other entry of the engine installation; the client relies
only on the interpreter reached at `venv/bin/python` inside `FORGEL_INSTALL_ROOT`.
The client installation adds its own package to that environment and never
reads, changes or removes the engine's own files there.

## 3. Asking which version a target would install

`sh install.sh --resolve`, with the same inputs a plain run would receive:

- prints one line on standard output: the version the same inputs would
  install;
- installs nothing, edits no startup setting and leaves an installed engine at
  its version;
- exits non-zero, names the cause and the next action on standard error, and
  prints no version at all when the target cannot be determined.

The engine does not compare versions for the caller. The caller reads the
resolved version, reads the version of the engine already in place, and
applies the strictly-newer rule itself.

## 4. The installed engine's version report

`forgel version --json` is the supported way for another program to judge
engine compatibility. It needs no project, no stored configuration, no
credential and no network, and it writes nothing.

Guaranteed form: exactly one JSON object on standard output, exit status 0,
with `"ok": true` and the installed engine version as a string in the
top-level `"version"` field:

```json
{"ok": true, "kind": "version", "text": "0.4.0", "error": "", "version": "0.4.0"}
```

The `version` value is `major.minor.patch`: three dot-separated numeric
components with no leading marker. Other fields of the engine's envelope may
accompany it; the client reads `ok` and `version` only.

Permitted, not guaranteed — the client accepts these, the engine does not
promise to produce them:

- one leading `v` or `V` before the version (`v0.4.0`), as the engine's own
  installer reads this report;
- trailing zero components omitted or added (`0.4`, `0.4.0.0`), which the
  project's numeric ordering treats as the same version;
- an internal pre-release suffix in the semver form (`0.4.0-alpha.1`,
  `0.4.0-beta.2`, `0.4.0-rc.1`) or the PEP 440 form (`0.4.0a1`, `0.4.0b2`,
  `0.4.0rc1`). A pre-release sorts below the final version with the same
  components; alpha sorts below beta, and beta below rc. The client accepts an
  internal pre-release above its declared minimum, because the engine reports
  one while a release is being built;
- the object preceded or followed by other lines of engine output, which the
  engine's own installer tolerates while reading this report.

Not permitted — an answer carrying any of these has no usable version:

- the version nested inside another object, or in any field other than the
  top-level `version`;
- a value that is not a string, or is empty;
- a value that is not a version, such as `banana`.

A refused report is a failure: non-zero exit status, `"ok": false`, and no
usable version in the answer.

## 5. How the engine is identified when started

The engine publishes one command name: `forgel`. The engine's installer places
it in `FORGEL_BIN_DIR` (default `~/.local/bin`) and makes that directory
reachable by name in newly started terminal sessions. When the name does not
resolve in the session at hand, `$FORGEL_BIN_DIR/forgel` reaches the same
engine.

The client starts that entry point as one child process as
`forgel <command> --json`; it never imports the engine and reads the JSON
objects it prints, the last of which closes the request. It chooses the
executable from its own documented configuration — `--engine`, then
`$FORGEL_ENGINE`, then the `forgel` command the session resolves — and never
invents an engine command the engine does not publish.

For the engine already in place, the combined installation identifies it the
same way. When the session running the installation does not resolve `forgel`
by name yet, it reads the published entry point `$FORGEL_BIN_DIR/forgel`
instead of mistaking the engine an earlier run placed for an absent one.

## 6. The project a request acts on

A request that acts on one project names its key as `--project <key>`. The
engine accepts that option for `say`, `status`, `tasks`, `task`, `plan`,
`session` and `answer`; `use` takes the selected key as its own positional
argument.

The commands that act on the installation rather than on a project — `resume`,
`pause`, `history`, `projects`, `active`, `project-for` and `daemon` — take no
project key. The engine
refuses an option a command does not declare as a usage error: a non-zero exit
status, a message on standard error and no answer object. The client therefore
sends a project key only to the commands that take one, and a request that
cannot be honoured reaches the owner as a stated failure rather than as work
done for another project.

## 7. The project a working place is on

The engine answers two project questions independently of each other: which
project owns a working place, and which project holds the engine's current work.
Reading either answer selects nothing and changes nothing.

A project owns a working place when one of the repositories attached to it
contains that folder — the folder itself or any folder below it. Where several
attached repositories contain the same folder, the innermost one decides. A
place no attached repository contains belongs to none. The answer depends only
on the repositories attached to projects: a project selected earlier in a
session, in a place or through another channel never decides it, and asking
about a place selects nothing and changes nothing.

`forgel project-for <folder> --json` asks which project owns a working place,
which the client names by the startup folder's absolute path. Its answer is the
usual envelope with the project in the top-level `project` field: `null` when no
attached repository contains the folder, and otherwise an object carrying at
least the project key in `id` and its name in `name`. The top-level `folder`
field repeats the folder asked about.

```json
{"ok": true, "kind": "project_for", "text": "Folder /work/acme belongs to acme (acme-1).", "error": "", "folder": "/work/acme", "project": {"id": "acme-1", "name": "acme"}}
```

A folder that is missing or cannot be read is a failure: non-zero exit status and
an answer carrying `"ok": false` with the reason in its top-level `error`, or the
reason on standard error. It is never reported as a folder no project owns.

`forgel active --json` asks which project holds the engine's current work. Its
answer carries the same top-level `project` field: `null` when no project is
active, and otherwise the project object.

```json
{"ok": true, "kind": "active", "text": "The engine is working on acme (acme-1).", "error": "", "project": {"id": "acme-1", "name": "acme"}}
```

`forgel use <key> [--session <name>]` selects the project in that session, shared
with the other channels the owner uses, and answers with the same two fields. A
key the engine does not know is a failure carrying the engine's own error object,
and nothing is selected. A selection made this way never decides the project of a
working place.

Both reports are provided from engine version 0.5.0-alpha.1 on. An engine
without them fails both questions, and the session then reports that the project
could not be determined instead of using a project remembered from anywhere.

Guaranteed by the engine side: the folder a query names is the one it answered
for, the project reported for a folder is the project that owns it independently
of any earlier selection, and the project reported without a folder is the one
whose work the engine is currently advancing. Not guaranteed: the text of the
answer, or the fields the project object carries beyond its key and its name.

`forgel projects --json` asks what the daemon holds without naming any project.
Its answer carries the projects it holds in the top-level `projects` field, each
at least its key in `id` and its name in `name`, and names them in its `text` as
well. Reading it selects nothing and changes nothing. The work each of those
projects is in is the state that project itself reports when it is asked with
its own key, so the work of a project is never read from another project or from
the engine's current one, and a session on no project shows the work and the
messages of every project the report names, unfiltered.

`forgel session --json` reports the owner's session: the project it selects and
the questions the engine still waits for. Reading that answer without a project
key changes nothing; naming a project with `--project` selects it, so the client
reads the session state without one.

## 8. The events of one request

A request is answered while the engine works, not only when it ends. Along the
same channel the engine prints JSON objects for what happens during the
request, and the object carrying `ok` closes it. The client reads every object
before that closing answer as one event, in the order printed.

An event names its kind in `kind`, or in `type`.

- **Project.** A message may name the project it belongs to in the top-level
  `project` field, as the project key or as the project object carrying its key
  in `id` and its name in `name`, exactly as the folder and active answers name
  a project. The client reads that name to place the message and nothing else
  of it: reading it selects nothing, changes nothing and never decides the
  project a request acts on. A message that names no project is not placed: with
  a project set it is never shown, because it cannot belong to the active
  project, and with no project set it is shown as it was given.

- **Text.** A text event carries the agent's answer text in `text`, or in
  `delta`, `chunk`, `content` or `reply`. The text is appended to the answer as
  it arrives, so a request whose answer arrives as one object is shown the same
  way, whole.
- **Action.** An action event reports one action the agent performs. The engine
  reports an action when it starts and again when it ends, the two reports tied
  by one identifier, and may report an action once only, in which case that
  report is its final outcome. The client reads:
  - the action itself from `tool`, `tool_name`, `action`, `name` or
    `operation`;
  - what it acts on from `target`, `path`, `file`, `input`, `argument`,
    `arguments` or `subject`;
  - the state from `state`, `status`, `phase` or `outcome`: a started state is
    `start`, `started`, `starting`, `run`, `running`, `in_progress`,
    `in-progress`, `pending` or `calling`; a failing one is `fail`, `failed`,
    `failure`, `error`, `errored`, `refused`, `refuse`, `rejected`, `denied`,
    `blocked`, `timeout` or `timed_out`; any other state, and a report naming
    no state, is the action's final outcome;
  - the reason a failing action gives from `reason`, `error`, `message`,
    `detail` or `explanation`;
  - the identifier from `id`, `call_id`, `tool_call_id`, `action_id` or
    `step_id`.

The client shows the action, its target and the reason as the engine reported
them; the wording of their states is the session's own. The order in which the
action events arrive is the order in which the actions happened.

Not guaranteed: that the engine names a started action and its outcome with
every field above, or that it reports actions for every kind of work. The
client shows what it is told and never invents an action the engine did not
report.

- **Proposal.** A proposal event reports that the agent proposes changes to
  files and is waiting for the owner's answer before any of them is applied. The
  engine prints it during the request whose answer carries that proposal, names
  it with the kind `proposal` (or `file_changes`, `file-changes`, `changes`,
  `patch` or `diff`), and keeps the request open until the answer arrives. The
  client reads:
  - the identifier from `id`, `proposal_id`, `call_id`, `tool_call_id`,
    `action_id` or `step_id`;
  - the files from `files`, `changes`, `edits`, `patch` or `diff`, as a list in
    the order the agent presented them, or as a mapping from file name to that
    file's change;
  - per file, the name from `file`, `path`, `name`, `filename` or `target`;
  - per file, the lines it adds from `added`, `additions`, `add` or
    `insertions`, and the lines it removes from `removed`, `deletions`, `delete`
    or `removals`, each as a list of lines or as one text whose lines are the
    lines;
  - per file, instead of those two, a unified diff of the change in `diff`,
    `patch`, `unified` or `hunks`;
  - per file, the reason its content is unavailable from `reason`, `error`,
    `message`, `detail` or `explanation`.

The lines, the file names and their order are the agent's own. A file entry that
names no lines the client can read is reported to the owner as a part of the
proposal that could not be displayed, never as a complete change. A proposal
carrying no file is no proposal: the client shows no diff and asks nothing.

- **Question.** A question event reports that the agent needs a decision from the
  owner and is waiting for the answer before it continues. The engine prints it
  during the request whose answer depends on it, names it with the kind
  `question` (or `ask`, `questions`, `input_request` or `elicit`), and keeps the
  request open until the answer arrives. The client reads:
  - the identifier from `id`, `question_id`, `call_id`, `tool_call_id`,
    `action_id` or `step_id`;
  - the question's own text from `question`, `prompt`, `ask`, `text`, `message`
    or `title`;
  - the ready-made options from `options`, `choices`, `answers` or `variants`,
    as a list in the order the agent offered them;
  - per option, the answer it stands for from `id`, `key` or `value`, the label
    the owner reads from `label`, `title`, `name`, `text`, `option` or `value`,
    and its short description from `description`, `detail`, `hint`, `help` or
    `note`;
  - whether several answers are accepted at once from `multiple`, `multi`,
    `multi_select`, `multiselect` or `several`;
  - the state from `state`, `status`, `phase` or `outcome`: `pending`, `ask`,
    `asked`, `open`, `waiting`, or a report naming no state, is a question that
    still waits for the owner; `answered`, `answer`, `taken`, `accepted`,
    `resolved`, `done` or `completed` means the owner's answer was taken; any
    other state is a withdrawal.

  The client displays a question while the engine reports it as pending and
  stops displaying it as soon as it reports it answered or withdrawn. The engine
  also keeps the questions it waits for in the state it reports, so a question
  asked while no request runs is read from that state and shown the same way. A
  question the owner never answered keeps its place and keeps waiting, even once
  the request that asked it has ended, so nothing the agent asked leaves the
  screen without a decision. Every question is offered with a free-text answer
  beside its ready-made options. A question that names neither its own text nor
  any option is no question: the client shows nothing and asks nothing. The order
  in which the question events arrive is the order in which the questions were
  asked.

  Permitted, not guaranteed — the client accepts these, the engine does not
  promise to produce them:

  - the question's own report as one object in `question`, `ask` or `prompt`,
    with the fields above inside it, while an identifier or a state the outer
    report names still applies to it;
  - several questions asked together in `questions`, `asks` or `items`, as a
    list in the order they were asked; the client shows them as one ordered
    list, and a state the report names applies to each question of the list
    that names none of its own.

  A question is told apart by the identifier it carries together with its own
  text and its ready-made answers. An identifier that several questions share —
  as a call that asks them all may give — does not make them one question: each
  keeps its own place in the list and waits for its own answer, and each answer
  the owner gives is delivered to the question it was given for.

## 9. The release the project state reports

`forgel status --json` answers the state of the project's work, and carries the
release that work belongs to in the top-level `release` field as an object with
at least the release's version and its state. While a release runs, the answer
also names the stage the release has reached, in `stage` or in `step`:

```json
{"ok": true, "kind": "status", "text": "The release 0.4.0 is being audited.", "release": {"version": "0.4.0", "state": "running", "stage": "audit"}}
```

Guaranteed by the engine side: a stage named in an answer is the stage the
release had reached when the answer was given, and an answer that names no stage
carries no stage the caller may read. Not guaranteed: the wording of a stage, or
any field of the release beyond its version, its state and its stage.

The client reads that stage and nothing else of it: it states the stage in its
working-state section while the release runs, shows each stage the release
moves to as an activity entry of the session, and holds no stage the engine did
not report.

## 10. Answering a proposal

The answer travels on the input of the same request that reported the proposal:
the client writes exactly one JSON object on one line to the request's standard
input, and the engine reads it as the answer to that proposal and continues the
same request.

```json
{"proposal": "p-1", "decision": "accept"}
```

- `proposal` repeats the identifier the proposal carried, and is the empty
  string when it carried none;
- `decision` is `accept` or `reject`; no other value is sent.

The client writes nothing else on that input, sends no answer to a request that
is no longer running, and treats a write that cannot be delivered as a failure:
the proposal stays unaccepted and the session says what failed and what to do
next. Leaving the proposal undecided sends no answer at all — the client stops
the request instead, so the change is never applied.

## 11. Answering a question

A question is answered on the input of the same request that reported it: the
client writes one JSON object on one line for each question the owner answers,
and the engine reads it as the answer to that question and continues the same
request.

```json
{"question": "q-1", "selected": ["postgres"], "text": ""}
```

- `question` repeats the identifier the question carried, and is the empty
  string when it carried none;
- `selected` lists the options the owner chose by the identifier each option
  carried, in the order they were shown: one option for a question that accepts
  one answer, every checked option for one that accepts several, and no option
  when the owner typed an answer instead;
- `text` is the owner's typed answer, and is the empty string when none was
  typed. A question that accepts several answers carries the typed answer
  beside the checked options; a question that accepts one answer carries the
  typed answer instead of an option, so exactly one of the two is sent.

An answer with nothing selected and no typed answer is never sent: the client
states that a choice or a typed answer is required. The client writes nothing
else on that input, sends no answer to a request that is no longer running, and
treats a write that cannot be delivered as a failure: the answer is not
reported as taken and the session says what failed and what to do next. A
question whose answer could not be delivered keeps its place and keeps waiting,
with the answer given to it so far, so no decision is ever recorded against a
question that did not ask it. A request that printed its closing answer may
still be reading its input for a question it asked: that request is not over
while its question waits, so the client neither ends it nor stops reading it and
the decision reaches it as it would have before the closing answer. Leaving a
question unanswered sends no answer at all — the client stops the request
instead.

A question the engine keeps in its own state after the request that asked it has
ended is answered with the engine's own answer command, which records the
decision against the question it names and continues the work that waits for it:

```sh
forgel answer --project <key> --question <id> --option <option> --text <words>
```

- `--question` repeats the identifier the question carried; an answer is only
  recorded against a question the engine still reports as pending, and an
  identifier the engine does not wait for is refused;
- `--project` names the project the question belongs to, when the question names
  one, and otherwise the project the session that reported it names, so the
  decision reaches the work that waits for it; it is absent when neither names a
  project;
- `--option` is given once for each option the owner chose, by the identifier
  the option carried, and is absent when the owner typed an answer instead of
  choosing one;
- `--text` is the owner's typed answer, and is absent when none was typed;
- the answer is the usual envelope: `ok` true when the decision was recorded,
  and `ok` false with the engine's reason when it was not.

The client never invents a question and never answers one on the owner's
behalf: an answer is recorded only from the owner's own pick or typed words, and
a question the engine does not report as pending any more stops being shown.

## 12. The engine's background worker

The engine's background worker is identified and managed only through the
engine's own `daemon` command. The combined installation asks the installed
engine about its worker once the engine and the client are both in place, ends
any worker that was running and starts one from the engine copy now installed.

`forgel daemon --status --json` reports whether a worker runs. The answer is the
usual envelope with `ok` true and a top-level `running` boolean. When a worker
is running the answer also carries the top-level fields `pid` (a positive
integer), `engine` (the engine copy the worker was started from) and `version`
(the engine version that copy reports):

```json
{"ok": true, "kind": "daemon", "text": "The background worker is running.", "error": "", "running": true, "pid": 4321, "engine": "/home/me/.local/bin/forgel", "version": "0.4.0"}
```

When no worker is running the answer carries `"running": false` and no worker
fields. A failure exits non-zero or answers with `"ok": false`, names the cause
and reports no worker state.

`forgel daemon --stop --json` ends the worker the engine identifies as its own.
It asks the worker to stop and ends it forcibly when it does not stop, returns
success only once no worker runs, and fails with a non-zero status or
`"ok": false` naming the cause when the worker cannot be ended. It terminates
no unrelated process and discards or edits no engine state.

`forgel daemon --ensure --json` starts a worker from the engine copy that runs
the command when none is running, and leaves one worker running when one is
already running. It succeeds only when a worker runs from that engine copy and
fails with a non-zero status or `"ok": false` naming the cause otherwise.

Guaranteed by the engine side: a status answer names the worker the engine owns
and the engine copy it runs, a successful stop leaves no worker of the engine
running, and a successful ensure leaves one worker started from the engine copy
that answered. Not guaranteed: the wording of the answers.

## 13. Nothing else

No other engine interface, mode, input, field or report form is used or
assumed anywhere in the client or in the project's stand-ins for the engine.
