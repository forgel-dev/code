# code

Forgel Code — thin terminal client for Forgel over the daemon's API through its
SDK.

The client performs every one of its operations through the SDK over the Forgel
daemon's documented API. The model, sandbox, independent QA, review and release
approval stay in the engine behind the daemon: the client never calls a model,
never reads project files and never runs checks itself. The client contains no
engine code and imports nothing from the engine.

The engine's command line remains the engine's own interface. The client uses it
only for the local daemon's life cycle — starting a local daemon when none is
running, stopping it and reporting its state — and for the engine's own version
report it shows; every other client operation goes through the SDK over the
daemon's API.

The client declares the SDK as its one new runtime requirement and adds no other
third-party runtime requirement.

## Install

Forgel Code installs with one command, and that command installs the `forgel`
engine and the SDK the client uses as well: one action leaves a working
client-and-engine pair, with no second program or dependency to find, install or
version-match. Running it exactly as shown needs no option, flag or follow-up
step. It needs Python 3.9 or newer with the `pip` module it ships.

```sh
curl -fsSL https://raw.githubusercontent.com/forgel-dev/code/main/install.sh | sh
```

That command installs the newest published Forgel Code release: the installer
takes the released source of the client and installs it, so the client you get
is a published release and `forgel-code --version` names the version that
release declares.

The installer creates and uses a dependency environment of its own for the
installation and places in it the client, the SDK the client uses and every
runtime dependency the installed products need. The installation owns that
environment: the installed client, the SDK and every launcher the installation
places start from it and never from a runtime or a package collection supplied
elsewhere on the machine, so the client keeps working when those outside
locations are unavailable. The SDK does not bring the engine; the engine comes
from the run's engine step, and the engine's command line remains the engine's
own interface. No dependency, environment, activation or configuration step is
needed before or after the installation — the client is usable at once,
including from a terminal you start afterwards, with nothing to prepare by hand.

The `forgel-code` launcher goes into `~/.local/bin`, and that directory is
added to `PATH` through one marked block in the profile your login shell reads.
The same command run again replaces the installation instead of duplicating
anything and leaves one installation with one block; installing a newer version
replaces both the previous installation and its environment and leaves no older
copy selected.

When the environment or a required dependency cannot be prepared, the run ends
unsuccessfully, names the failed step and the next action, and reports no
installed version. A previously working installation still works at its
previous version and no partial or competing environment becomes selected.

The SDK the client uses is placed in that same dependency environment from a
released source that satisfies the version requirement the client declares. A
successful run states the SDK version it placed. When the SDK cannot be obtained
or does not satisfy that requirement, the run ends unsuccessfully naming the
required version, the version found or offered and the next action, and a
previously working installation keeps working at its previous versions.

| Login shell | Profile file that receives the block |
| --- | --- |
| zsh | `~/.zshrc` |
| bash | the first existing of `~/.bash_profile`, `~/.bash_login`, `~/.profile`; `~/.bash_profile` is created when none of them exists |
| other POSIX `sh` | `~/.profile`, with a warning on stderr that names the file and the detected shell |

The login shell comes from `$SHELL`. When that is unset, empty or names a shell
the installer does not handle, it reads the shell of the invoking process and
then the account login shell — the macOS Directory Service entry, otherwise the
passwd entry — and only then falls back to `~/.profile`. The block is never
written to `~/.bashrc` alone, because a login bash shell does not read that
file. A profile file that does not exist yet is created.

The block carries a `case "$PATH:"` guard and prepends the launcher directory
only when it is not already there, so sourcing it again, or sourcing several
profiles that carry it, leaves exactly one entry. There is no unguarded
`export PATH=...` line.

After writing the block the installer checks it: it starts the detected login
shell as a login interactive shell from a cleared environment, under a bounded
time limit enforced without GNU `timeout`, waits for that shell to answer and
requires `command -v forgel-code` to resolve to the launcher it just wrote. A
shell that needs a while is waited for and judged by its own answer. On success
it prints the detected shell, the edited profile file, the path that fresh shell
resolved and a statement that the installation succeeded. If the check fails, or
the shell does not answer within the limit, the run never claims success: it
exits non-zero and prints on stderr the configuration change it made, where the
client was placed, the exact block it wrote, the shell it checked, the `PATH`
that shell saw, what `forgel-code` resolved to there — a location, or a plain
statement that it was not found — and the next step to take. A shell that does
not answer is reported as such, and a shell that answered with its own failure is
reported with that outcome instead of as a timeout, so a profile your login shell
never reads is never reported as active. Reaching the limit ends the check at
once with a stop the shell cannot refuse, so the run is over at its limit and
not after it, and nothing the checked shell started outlives the check: its own
session and whatever it left running are stopped whether it answered, failed or
reached the limit, and no working area of the check is left behind. Re-running
keeps exactly one marked block and leaves the rest of the file as it was.

### The engine

The engine interfaces this run and the client rely on are recorded once, from
the engine side this project publishes, in
[`docs/engine-contract.md`](docs/engine-contract.md).

The same run settles the engine the client runs. It learns which engine
version the configured engine source offers, without installing anything, and
which version of an engine is already in place. Then it decides:

| Engine in place | Offered version | Result |
| --- | --- | --- |
| none | at or above the declared minimum | that version is installed |
| at or above the minimum, and the offered version is not strictly newer | any | the engine is kept and nothing about it is changed |
| below the offered version | supported and strictly newer | the strictly newer version replaces the engine in place |

A version equal to, or older than, the one in place is never installed. The
engine versions are ordered numerically, component by component; one leading
version prefix and trailing zero components do not change the comparison, and a
version that cannot be ordered never counts as supported. The engine left in
place always satisfies the client's declared minimum supported engine version;
when that cannot be reached the run ends as a failure instead of reporting the
pair as installed: the offered version is below the minimum and no suitable
engine is present, the engine source cannot be read, or installing the engine
fails. The failure message names the required minimum, the engine version found
or offered, and what you can do next. A successful run states the engine version
in place and how it was obtained: installed, kept or replaced.

Running the same documented install again therefore replaces the client and
compares the engine already in place with the engine that run would provide: the
engine is installed when it is missing or strictly older, and an equal or newer
engine is left exactly as it is, so an existing newer engine is never taken
backwards. A run started in the same terminal before the engine's start-up
setting is active still finds the engine where the engine's installer placed it.

The engine installation creates and owns a dependency environment of its own and
places in it every runtime dependency the engine needs, including its publishing
integration and its usage accounting. A client installed together with the
engine shares that same environment, and the run places the client and the SDK
the client uses in it, so the installed `forgel` command, the `forgel-code`
command and every launcher the installation places start from that one
dependency set and never from a runtime or package collection supplied elsewhere
on the machine. The SDK does not bring the engine.

Once the engine and the client are in place, the same run also takes care of
the engine's background worker. When a worker was already running before the
run, the run ends it and starts one from the engine copy it installed, including
a combined run that only changes the client and keeps the engine version; the
running background service therefore moves onto the newly installed copy, so
later work is served by that copy, and it runs from the dependency environment
created for the installation. When no worker was running, the run starts none. A
successful run states whether a running worker was replaced on the installed
engine version or that no worker was running, together with that engine version.
Repeated runs are safe and leave exactly one worker on the installed engine copy.
When a running worker cannot be ended or the installed engine cannot start its
replacement, the run ends as a failure naming the cause and the next action, and
prints no success.

### Engine version

The client declares one minimum supported engine version: it accepts a
same-machine engine at that version or newer and refuses engine-backed work when
the engine it finds is older. `forgel-code --version` prints that same declared
version, so the value the client enforces and the value you read are one. The
minimum is judged against the same-machine engine from that engine's own version
report. A connection to a remote daemon is judged by the daemon's interface
version instead of the engine's version report, and a remote daemon whose
interface version the client does not support is reported as a clear
incompatibility rather than an unexplained failure.

On start the session shows an ASCII logo together with the Forgel Code version
and the engine version it read from the engine's own version report; on a remote
target the engine version is shown as unavailable when no engine report can be
read. A reader whose same-machine engine is missing or too old sees a message
that says what is wrong and what to run instead of a bare not-found error:

- **No engine.** The client reports that it requires the `forgel` engine, names
  the minimum supported engine version, and says that it could not be started.
  It points at the install that supplies one; the combined install above brings
  an engine at that minimum or newer.
- **Too old.** The client reports that it requires an engine at or above the
  declared minimum while the engine it found reports its own lower version, so
  the version found and the minimum are both named, and it points at the
  upgrade: running the combined install above again.
- **Unconfirmed.** An engine that answers without a usable version is refused
  too, with a message that names the declared minimum, the value the engine
  answered with when it named one, and the same upgrade.
- **Unreadable.** An engine whose version answer cannot be read at all is
  refused with a message that names the declared minimum and the same upgrade.

Asking the client about itself does not need an engine. Its version output,
`forgel-code --version`, prints the client's version together with the minimum
supported engine version, and answers with no engine installed and without
contacting the network; so does the diagnostic answer, `forgel-code --help`.
Every command on a same-machine target fails with the message above while no
engine at or above the declared minimum is present.

### Engine source

The engine source is the tree the run asks about and installs the engine from. It
carries the engine's own installer, so nothing has to be in place beforehand: the
run takes that installer from the same configured source, asks it which version
the source offers, and has it install that version when the decision calls for
one. A remote source is read at the release it publishes, so both the version the
run learns and the engine it installs are that released engine and never the
source's default branch; a local copy of the engine source is used as it is. The
source is configuration with a default, and the variable below points it
elsewhere.

| Variable | Effect |
| --- | --- |
| `FORGEL_ENGINE_SOURCE` | engine source the run asks about and installs from (default `https://github.com/forgel-dev/forgel`) |

```sh
FORGEL_ENGINE_SOURCE=https://example.test/forgel-mirror sh install.sh
```

### Client only

```sh
curl -fsSL https://raw.githubusercontent.com/forgel-dev/code/main/install.sh | sh -s -- --client-only
```

installs the client alone, with its own dedicated dependency environment created
for that installation under the client installation prefix. That route neither
queries nor installs nor changes any engine, and an engine present beforehand
stays exactly as it was, together with any background worker already running.
It is the route for a reader whose engine is already in place and satisfies the
client's declared minimum supported engine version. Without such an engine the
engine-backed commands keep failing until one is in place; the default
installation at the top of this section is the way to obtain a supported one
and share the engine's dependency environment with the client.

The client declares the SDK as its one runtime requirement and adds no other
third-party runtime requirement; it contains no engine code and imports nothing
from the engine. It builds through the small in-tree PEP 517 backend
(`_build_backend.py`), so the installer never needs a package index. Editable
installs are not supported: the backend implements only the `build_wheel` and
`build_sdist` hooks.

### Options

| Variable | Effect |
| --- | --- |
| `FORGEL_CODE_HOME` | installation prefix; a client installed alone creates and owns its dependency environment there (default `~/.local/share/forgel-code`) |
| `FORGEL_CODE_BIN` | directory of the `forgel-code` launcher (default `~/.local/bin`) |
| `FORGEL_CODE_PROFILE` | shell profile that receives the `PATH` block, instead of the detected one; the uninstall cleans it too |
| `FORGEL_CODE_NO_MODIFY_PATH` | set it to leave the shell profile untouched |
| `FORGEL_CODE_TAG` | install a published tag instead of the newest published release |
| `FORGEL_SDK_SOURCE` | local SDK copy or SDK repository source the run obtains the SDK from (default `https://github.com/forgel-dev/sdk`) |
| `FORGEL_INSTALL_ROOT` | engine install location whose dependency environment the client shares in a combined installation (default `~/.local/share/forgel`) |

With `FORGEL_CODE_NO_MODIFY_PATH=1` no profile file is opened for writing, no
fresh-shell check runs, the installer prints the exact line to add yourself and
exits with code 0. The engine part of the run still happens.

```sh
export PATH="$HOME/.local/bin:$PATH"
```

The client uses the same-machine daemon automatically, with no token configured
by you. The `forgel` engine the default installation leaves on `PATH` is used
only for its own version report and for the local daemon's life cycle; use
`--engine PATH` or `$FORGEL_ENGINE` to point the client at a specific engine
executable. `forgel-code --version` prints the installed version together with
the minimum supported engine version.

### Remote daemon

To point the client at a daemon on another machine, give its protected address
together with an access token:

```sh
forgel-code --remote https://forgel.example.com --token "$FORGEL_TOKEN"
```

The address is an `https://` host address with an optional port and no path,
query, credentials, fragment or user name or password; the token is the access
token that daemon accepts. The same two settings can be supplied through the
environment:

| Variable | Effect |
| --- | --- |
| `FORGEL_CODE_REMOTE` | protected https address of a remote daemon (default: none, the same-machine daemon is used) |
| `FORGEL_CODE_TOKEN` | access token for the remote daemon |

An option given on the command line wins over its environment variable.
Supplying one of the two settings without the other is refused before any
connection is attempted, with a message naming what is missing: a remote target
needs both an address and a token, while supplying neither uses the same-machine
daemon. The access token never appears in anything the client states.

A local daemon is started only for a same-machine target. For a remote target
the client never starts a local daemon: when the remote daemon does not answer,
the client reports the address and what happened and says that no local daemon is
started for a remote target. A remote daemon whose interface version the client
does not support is reported as a clear incompatibility naming the versions,
rather than as an unexplained failure.

### Update

```sh
curl -fsSL https://raw.githubusercontent.com/forgel-dev/code/main/install.sh | sh
```

Running the same install command again is the update: repeating it for the
version already installed succeeds and leaves one installation with one
contribution to your terminal start-up settings, and installing a newer version
replaces the previous installation and its dependency environment and leaves no
older copy selected.

### Uninstall

```sh
curl -fsSL https://raw.githubusercontent.com/forgel-dev/code/main/install.sh | sh -s -- --uninstall
```

The uninstall takes back the installed client, the `forgel-code` launcher, the
dependency environment the client installation created for itself and the marked
`PATH` block from every profile file this installer can have written: `~/.zshrc`,
`~/.zprofile`, `~/.zshenv`, `~/.bash_profile`, `~/.bash_login`, `~/.profile` and
`~/.bashrc`. When the client shares the engine's dependency environment, the
client is taken back out of that environment and the engine together with its
environment stays in place. The owner's project data and every other unrelated
file are preserved: a file or directory the client installation did not create
is never removed. When `FORGEL_CODE_PROFILE` names another file, the same run
also removes the marked block from that exact file, so a block left behind by an
install that edited a custom profile — including an install that wrote the block
and then failed its fresh-shell check — does not survive. A file that is missing
or carries no marker is left alone, no file is created, and the rest of each
edited file is left unchanged. The uninstall installs nothing and leaves any
engine in place.

## Interactive session

Starting `forgel-code` with no arguments opens one continuous interactive
session instead of printing usage text. It stays open across many messages
until you leave, so you work by writing sentences rather than by translating
every intent into a command.

The prompt is a normal line editor: every character you type appears in the
input line as you press it, whatever the session is doing — an answer arriving,
a slow or failing engine, a notice, a redrawn screen — and the line you are
writing is never taken away from you by anything the session shows. The arrow
keys move the caret, over the rows a long line is drawn in as well as between
lines, and recall earlier messages while what you are writing fits on one row.
Editing works anywhere in the line or word, a message may span several lines,
and a pasted block keeps its text without a practical length limit. A paste goes
through your terminal's own paste: the block is inserted at the caret as
ordinary editable text, every line of it in the order you pasted it, and the
paste sends nothing, so you read it, correct it and add to it before you send
it. In a terminal that marks a pasted block as a paste, no line break of the
block sends the message, a line break the block ends with included. A terminal
that gives no separate signal for a paste cannot be told apart from typing:
there, a line break that ends the pasted text is taken as your own send, so a
block pasted without a line break at its end waits in the input window and one
that ends with a line break goes out as if you had pressed Enter. The client
asks its terminal for that marking when it takes the keyboard, and a terminal
that answers that it does not know the marking — or does not answer at all — is
read that way, so wherever the terminal can tell a paste from typing every key
you press stays your own. A paste made while an answer is arriving waits in the
input window for your next message.

The answer appears in the scrollback
area while it is being written, so the prompt stays live: you can keep reading,
scroll, type the next message or interrupt the run from the keyboard. Pressing
Enter clears the input window and the message appears in full in the session at
once; it stays visible without interruption from the moment it is sent until the
output produced for it appears, including while it waits behind an earlier
answer, while it is handed to the engine and while work on it starts. Messages
sent before earlier answers end stay visible in the order you sent them, each
until its own output appears. A request that fails, is refused or is interrupted
before any output keeps its message on the screen together with what happened,
and a message the session handles as a command stays visible on the same terms.
Each sent message appears once as your message in the conversation, stays there
after its output, and the request that reaches the engine carries exactly what
you typed with only the turns that came before it.
Everything the session has shown stays on the terminal as it was written, so
scrolling back reads every line once and selecting text over an earlier answer
survives until you copy it. The work state shows whether the session is ready,
working or holding pending messages, and the input line is placed for the size
the display has.

Each message that is neither a slash operation nor a session-ending word is
handed to the daemon as one free-form model request through the SDK and the
model's answer is shown in the session. The session also shows the project it is
working on and how it found it, and reads the task and release state from the
daemon when it opens, while one of your requests runs and after each of them, so
what a request produced — including a change made elsewhere in the meantime — is
shown with that request and never earlier. While you are not asking anything the
session keeps following the work of the project it is on — or, with no project
selected, the work the daemon reports for every project it holds — so work the
daemon moves from one task to the next appears as it happens; a read that finds
nothing new writes nothing at all.

The session summarises the task state beside the input line as one compact
working-state section of at most two rows, for the project you are working on:
the task in progress, the last completed task with the number of completed tasks
and the next queued task with the number still queued. A part with nothing to
count is left out rather than shown as a zero, and a project with no task at all
says so instead of borrowing another project's work. When no project is selected
the section shows the work the daemon reports for every project it holds,
unfiltered and without attributing any of it to a project of the session's own:
the daemon's list of the projects it holds is shown whole and contiguous, closed
by its own rule, and a list the daemon's report does not spell out is built from
the projects it names. Each entry names its own project and keeps the state the
daemon words for it current as that project's work moves, and the work wording
never stands inside the list itself. A report that states each project's own
state shows each project's own work under its own name beneath the list, with
the task in progress, that project's number of completed tasks and last
completed task and the next queued task with that project's number still queued;
a report that names only its projects keeps the compact unfiltered section of the
work across those projects. The listing and every project's work rows share the
work area, so each project's block stays whole and readable beside the others.
When one project's work moves, its own entry in the list and its own work rows
change while the other projects' state stays in place. The
completed-task history is no longer printed as a list — only the last completed
task appears — so the section takes the same room whether one task or a hundred
are finished. When the work moves — while your request runs and while you are
only watching — those same rows are updated in place: the task now in progress,
the newly last completed task and the new next task with their counts. The
section keeps its two rows even when a part has nothing to say, that row staying
empty, so the area never changes size or place as the work moves. The
history of the work on the release is written into the main area: the stages
the release passes through, the stages its tasks pass through and the concrete
actions taken on it — model steps, tool and command calls and runtime
operations — in the order they happen. Each entry names the release or task it
belongs to, and with no project selected it also names the project it belongs
to; with a project selected no entry of another project appears. A concrete
action appears with what was done, what it acted on, the role or runtime that
did it, the stage it belongs to, whether it is running, finished or failed, its
result or the reason it failed, and the progress reported while it runs; the
action, its target and its state stand on the entry's own row and that
attribution follows on the row beneath it. While an action runs its entry
stands in the main area reading as running with the latest progress reported
for it, and each progress report changes that same entry instead of adding
another; entries reported after it appear at once, in the order the work
reported them, and the running entry stays visible for as long as it runs. When
the action finishes or fails, one settled entry for it reads as finished with
its result or as failed with its reason and no row keeps reading as running for
it; an action whose work ends without a final report reads as not completed,
with the reason the work gave when there is one. A retry appears as its own
entry naming the earlier action by the action and target already shown, not by
an identifier. A release-stage entry names the release it belongs to and shows
the stage that release actually passed through, and a task entry names the task
as the owner already saw it and shows the stage or state it moved from and the
one it entered. A quiet report that nothing is running adds no entry. When
the session starts following work already under way the recent history reported
for it is shown first as the starting point, bounded to the rows the screen has
free so joining work never fills the terminal or pushes the dialogue already on
the screen away, and the current stage the work reports is read from that state
rather than replayed as a transition; every later stage and action appears on
its own without asking. Settled entries and the history already shown above the
input window stay exactly as they were written — later entries, typing and a
resize never change them — so scrolling, selection and copying work over them
and a report that says what it already says adds nothing. A section that would say what it already says is
not shown again. The same applies to the
state of the work above it: the project, the release and what the session is
doing are written once where they changed, a state that says what it already
says is not written again, so an idle session adds nothing.

While one of your requests runs, the same section shows the work as it happens
instead of waiting for the answer: it names the task the daemon reports as being
worked on, and, while a release runs, the stage that release has reached. The
name changes as the work moves from one task or stage to the next and the
section keeps its place and its at-most-two rows, while the reported changes
join the dialog as activity entries in the order they happen and the message
you are typing is never taken away. A moment in which the daemon reports
nothing new keeps the running work named rather than emptying the section, and
when the work ends the section settles on the outcome it actually reached: work
that fails reads as failed, work you interrupt reads as interrupted, and a
completed result is shown as it always was. A run whose output is captured as
text states the same activity entries as plain lines, without the section drawn
in place.

Directly below the input window sits a separate block of exactly two lines,
shown on every drawing of the screen while the session runs. The first line
names the current project and the current release, the stage that release has
reached and how many of its tasks are finished out of the total number of its
tasks; the second line names the current task with the concrete stage the work
of that task is passing through at that moment. The stage on either line reads as
words that say what the work is doing at that moment rather than as an internal
identifier. The block states only what the engine reported — the stage the
engine reported, never the recorded status beside it — and a part the engine
reports nothing about is left out rather than filled in, and when the engine
reports no release and no task in progress
the block says plainly that nothing is under way instead of keeping a release, a
task, a stage or a count that the work has moved past. With no project selected
the block says so and names no release, task, stage or count of any project. It
follows the work by itself: a stage change, a task transition or a change of the
counts replaces its two lines in place, without adding a row, reprinting the
dialogue or disturbing the text you are typing, the caret or a selection on the
screen, and a report that says what the block already says changes nothing. The
block keeps its two rows at every window size — a line longer than the window is
shortened within its row rather than wrapped — and the rows of the screen above
it give way where a display is too short for everything.

The areas of the screen are drawn apart from each other. The project you are
working on, the task list beside it, the current work, the input window and the
block below it each carry a colour of their own, on the screen you open and on
every later drawing of it, including while the work moves and after the window
is resized; a project with nothing to show keeps its area's colour as well, so
the plain statement of an empty or unselected state belongs to the same area as
the work it stands for. The input window is enclosed by a border on every side,
so you always know where your typing lands: the border follows the message as it
grows to several lines and the window as the display changes, and the text you
type never leaves the frame. On a terminal that shows no colour, or when colour
is switched off, the areas stay apart by their labels, their separators and that
frame, and nothing of the colouring itself appears as characters on the screen.
Typing, scrolling, selecting, copying and the appearance of answers, diffs and
marked-up text are the same as before.

The screen follows the window when it is resized. Making the terminal wider,
narrower, taller or shorter draws the working-state section, the question
waiting for an answer, the commands offered after a slash, the framed input
window and the block below it again for the size the window now has, so no
border character or row of the previous layout is left on the screen and the
bottom of the screen holds the block's two rows under the window's closing
border. A window too narrow for the prompt or too short for every region keeps
the frame and your text inside the screen together with the block's two rows,
the regions above the window giving way to them. Text you have typed but not
sent stays in the window with its caret and is not sent by the resize, an answer
that is still
arriving goes on at the new width, and the earlier dialogue stays in the
terminal's scrollback and stays selectable, because a resize never writes a row
the session has already written.

An answer is read as the plain-text markup it is written in. Headings,
unordered and ordered lists including nested ones, bold and italic emphasis,
inline code, block quotes, horizontal rules, links and tables appear as
structure — indented, bulleted, numbered, emphasised and aligned — instead of as
punctuation, and every one of them stays recognisable from its characters alone
in a terminal that shows no colour. Fenced code is its own delimited region,
named by the language it declares, with keywords, strings, comments and numbers
told apart while the code's own text stays as it was written; an undeclared or
unfamiliar language keeps the delimited region without token colouring. A code
line wider than the window continues on the next row rather than losing
characters, and a table wider than the window shows one source row at a time
with every cell under the name of its column. An answer keeps that appearance
while it is being written and when you scroll back to it, a construct is shown
formatted as soon as it is complete, and markup that does not form a construct
is shown as the text it was written as. The output of the parameterised
commands and of scripted usage stays plain text.

A file change written in an answer is drawn as a diff. Each file it touches is
named above the lines the change writes for it, and those lines follow in the
order they were written, each keeping the marker it was written with: `+` for a
line it adds, `-` for a line it removes and a blank marker for a line it keeps
as context. Added, removed and unchanged lines therefore stay apart in a
terminal that shows no colour. The content of every line is shown as it was
written, the change is a delimited region of its own, separated from the prose
around it, and a line wider than the window continues on the next row. A change
that cannot be read as one is shown as the text it was written as.

While the agent works, the session lists what it does. Every action the agent
performs appears as its own entry while the request is still running, in the
order the actions happen: the entry names the action, what it acted on and how
it ended. A started action settles into its final outcome in the same entry
when it finishes, so no line is shown twice; a failed or refused one states the
reason the run gave beneath its own row and the session keeps running. An action the request
never finished — the answer was interrupted, the daemon failed, the call timed
out or the answer could not be read — is marked as not completed, and the
session says what happened and what to do next. The entries stay in the
scrollback with the turn they belong to, in the order the actions happened
relative to the agent's answer, and actions of earlier turns stay attached to
their own turns.

The session's own words for the state of an action follow your language, while
the action, its target and its result are shown exactly as the run reported
them. A long target is shortened in the entry so the action and its outcome
stay legible beside it; Ctrl+O shows the whole target and result of a shortened
entry, the newest shortened entry first, from any entry the session still holds. Entries arriving during a request never overwrite the
dialog, the current answer or the line you are typing, and never move a dialog
you have scrolled back to. Actions the work of the session's project reports
outside your own request appear in the same main area in the same form, with no
request of your own needed, and an action your own request already showed is not
shown a second time.

When the agent intends to change files, the conversation stops at the change
before any of it is written. Every affected file appears as its own diff,
naming the file and showing the lines it adds and the lines it removes; each
added line starts with `+` and each removed line with `-`, so the two stay
distinguishable in a terminal that shows no colour at all. The proposal states
how many files it touches and, for every file, how many lines it adds and
removes, together with the total for the whole proposal. A diff longer than one visible page of the main area is never shortened
silently: it is shown within one page, the session clearly says that it is
shortened and how many lines it is not showing, and Ctrl+O shows the rest in
full without the change being worked out or made again. The page follows the
height of the window, so a taller window shows more of the same change, and no
window height shows more than one page of a diff at once. A part of a proposal
that cannot be displayed is named instead of being presented as complete.

You decide the whole proposal from the keyboard, without leaving the session:
`a` accepts it and `r` rejects it, as the hint shown with the proposal says.
Nothing is written before your decision. While the proposal waits, the earlier
dialog stays readable and scrollable, what you type neither reaches the agent
nor waits behind the decision, and the next message is accepted only once the
decision is taken. Accepting or rejecting produces one sentence stating what
was decided and how many files it covered, and the two sentences differ; only
acceptance lets the change be applied. The agent then carries on in the same
conversation. Leaving the prompt undecided — Escape or an interrupt — applies
nothing, and the session says so and stays open. If the decision cannot be
delivered, or the agent answers with an error, the session stays open, states
what failed and what to do next, and does not treat the proposal as accepted.

The session's own labels and sentences follow your language, while the file
names and the proposed lines are shown exactly as the agent reported them.

When the agent needs a decision it cannot take itself, it asks you in the
session. The question's own words are shown, followed by each ready-made answer
with the label the agent gave it and, when it gave one, its short explanation,
and the answer you may type yourself is always offered as well. Up and Down
move the highlight over the ready-made answers, Enter takes the highlighted one,
and what you type takes its place, so exactly one of the two is sent. A question that
accepts several answers carries a checkbox for every answer instead: Tab ticks
or unticks the highlighted one, several stay ticked at once, and the answer you
type stands beside them rather than replacing them, so the question is answered
by the ticked answers together with what you typed. A question with nothing
ticked and nothing typed sends nothing and says that a choice or a typed answer
is there to give.

Several questions waiting at the same time are shown as one list: the question
being answered is marked, the count says how many wait after it, and each is
answered in turn without leaving the session. Every answer reaches the agent as
the answer to the question that asked it, exactly once, and the whole set is
what the agent continues with. A request that printed its answer and is still
reading its input for a question it asked stays open until that question is
decided, so the decision reaches the agent after the answer as well. A question
the daemon keeps in its own state is shown the same way with no request running:
the session reads the questions that wait from the state the daemon reports while
you are at the prompt, so a decision the agent comes to need is drawn as it is
asked, before you send anything. The
answer is recorded against the question it was given for, so it reaches the agent
that asked it even when the request that asked it has ended. A question the
daemon's session reports belongs to the project that session names, so the answer
is delivered on that project even when the session is on no project itself; a
state read that fails keeps the questions it last reported, so a question you
never answered never leaves the list because the daemon could not answer a read,
and the session's short daemon calls reach the daemon one after another, so an
answer is never recorded while the state it belongs to is being read. While a
question is open the keyboard acts inside it, the message you already composed
stays as it was and is sent afterwards, and the rest of the session keeps
working: the dialog, the actions, the proposals, the working-state section and
the progress of the running request stay on the screen. Once you answer, the
session states that the answer was taken, naming the question it belongs to, and
the question leaves the screen; a question the daemon reports as answered or
withdrawn leaves it as well. A question you never answered keeps its place and
keeps waiting, even after the request that asked it has ended, and an answer
that cannot be delivered leaves the question waiting with what you gave it
rather than sending it to another question. A request that asks nothing shows no
question at all, and the arrows and Enter keep working exactly as before.

A slash that opens a message offers the daemon's commands instead of leaving
you to remember their names. Typing `/` shows the commands the session can
forward, every further character narrows the list to the names that begin with
what you typed, and the first entry is highlighted. Up and Down walk the list
while it is open — they never move the caret, recall an earlier message or wrap
from the last entry to the first — and Enter runs the entry the highlight stands
on. The command reaches the daemon through its command operation as its own
command, so its answer is shown as the answer to any other request and picking
it out of the list gives the same daemon result as typing the whole name
yourself. The free-text entry point is not offered, because a message is free
text already, and neither is any command the session cannot forward. What you
typed after the command name stays in the input window rather than travelling
with the command. Escape closes the list without sending anything and keeps the
text in the input as ordinary text, and the list comes back only when a new slash
opens a message. A text after the slash that names no command shows a list with
no entry that says so, and Enter then sends nothing and leaves the text for you
to correct — except the commands the client carries out itself: `/config`,
`/help` and `/exit`, which Enter runs. Wherever no list is open, the arrows
and Enter keep exactly the meaning they had.

The configuration command `/config` opens a settings panel showing the engine's
runtime settings grouped by the scope the engine reports for them — the whole
engine, a project or a secret. For every setting the panel shows its name, the
value in effect, where that value comes from and what the setting is for,
together with whether it is a secret setting and whether a change takes effect
only after a restart. A secret value is shown only as the mask the engine
reports. In the panel the arrows move the highlight, Enter starts changing the
selected setting, `r` resets it by removing its stored value so the default or
an overriding environment value applies again, and Escape closes the panel and
returns to the ordinary input window with the session still usable. A
non-secret value is typed in the input window; for a secret setting the session
asks for the value without echo, so nothing typed is drawn and the value never
enters the input window, the input history or the kept conversation. The same
four operations are available as text commands in the session: `/config list`,
`/config get <key>`, `/config set <key> <value>` and `/config unset <key>`.
`/config set <key>` for a secret setting asks for the value without echo, and a
value supplied after a secret setting's name is never taken from visible text.
An environment value that overrides what is stored is stated plainly, with the
stored value shown separately, and a change that only takes effect after the
engine restarts says so as part of its answer. An unknown setting name, an
invalid value, an engine refusal or an incomplete or malformed command is
answered with a clear explanation of what is wrong and what to do next; nothing
is sent to the model and the session stays usable. Configuration behaves the
same against a same-machine engine and against a remote one, and works against
an engine that has no model key yet, because that is how such an engine is
configured.

When the running engine reports that it is not configured, the session opens
with a clear unconfigured state. It states that the engine is not configured,
names only the setting or settings the engine's own report marks as missing or
unusable together with the engine's own explanation of what it still requires,
and names the commands to use: `/config`, `/help` and `/exit`. The client never
presents a setting the engine reports as satisfied as missing or unusable and
never invents a missing setting: when the report marks some settings as missing
or unusable the session names exactly those, and when the report marks none it
names none of its own. A model key is the setting an engine without any
configuration needs first; where the engine reports the model endpoint and model
name as satisfied — for example by a declared default or a stored value — the
session may say so, and where the report marks either of them as missing or
unusable the session never states that it already has a default or a stored
value. The configuration state comes only from what the running engine reports
for itself, never from a configuration file or the client's own process
environment; an engine that reports its state only through its settings listing
is read from that listing's own report of the model key. An answer that carries
no configuration state leaves the state unknown rather than unconfigured. An
unreachable, refused or failing engine is reported with its own failure
explanation and never as an unconfigured engine.

On an unconfigured engine only `/config`, `/help` and `/exit` are carried out:
configuration opens its settings surface, help lists the commands and exit ends
the session. Any other command is not carried out and no request for it is sent
to the engine; the session explains that the command is unavailable until the
engine is configured and names `/config`. Free text that is not a session-ending
word is not sent to the model either: the session explains that the message was
not sent because the engine is not configured, names the setting or settings
the engine reports as missing or unusable with the engine's own explanation,
and says to set them with `/config` (for example `/config set model.api_key`).
Such a message is discarded and is never delivered to the model later, even
after the engine becomes configured. The session stays open and usable after
the unconfigured state and after any explanation, and session-ending words and
the end of input still end the session without asking the engine anything.

As soon as a valid model key is set through `/config`, or the running engine
reports itself configured for any other reason, the unconfigured state ends in
the same session without a restart: the unconfigured notice stops being shown,
the whole command surface works again and messages reach the model and are
answered. If the engine reports that it is not configured again, the
unconfigured state and its restrictions return. The same behaviour applies to a
same-machine engine and to a remote one. The client's own wording follows the
session's language, while the engine's own explanation is shown in the
engine's own words, and no secret value is ever displayed.

When a model call fails because the model key and endpoint pair does not work —
the key is present and the endpoint is missing where it is required, or either
of the two values is incorrect — the session shows the engine's explanation
naming the broken pair instead of a generic model failure. The failing pair is
presented as that failure, never as the unconfigured state: the normal command
surface and message flow stay in place, and the session stays usable so the key
or the endpoint can be corrected with `/config` and the message sent again.
The same explanation reaches you on the client's non-interactive invocations.

The help command `/help` shows, inside the session, a listing of every command
the session offers — the configuration command, `/help` itself, `/exit`, the
commands forwarded to the engine and the session-ending words — each with its
syntax and a short description of what it does. The listing is written in the
session's language into the same output as the rest of the session, so it stays
on the screen and can be scrolled back to and copied, and every command it
names works when you invoke it. The exit command `/exit` ends the session
exactly as the session-ending words do, including while a request is in flight,
and the session-ending words keep working unchanged. The client carries out
both `/help` and `/exit` itself: entering either sends nothing to the engine or
the model, and both work whether the engine is configured, unconfigured,
unreachable or refusing requests.

Every message you send takes one of six paths:

| You write | What happens |
| --- | --- |
| `/config` or `/config ...` | the client's configuration command: it opens the settings panel or performs one of the four configuration operations through the engine's runtime settings operations |
| `/help` | the client's help command: it writes the listing of the session's commands with their syntax and a short description |
| `/exit` | the client's exit command: it ends the session exactly as a session-ending word does |
| any other message that opens with `/` | the session offers the daemon's commands and forwards the chosen one to the daemon as its own command |
| a session-ending word — `exit`, `quit`, `leave`, `bye`, `logout`, `выход`, `выйти`, `пока`, `хватит`, `конец`, `завершить`, `заверши сеанс` — or the end of the input | the session ends |
| any other message | the message goes to the daemon as a model request exactly as you typed it and the model's answer is shown |

The client never parses, rewords or intercepts ordinary text. A message that
names a task without naming an action, or that reads like an action — accepting
or retrying a task, sending it back for rework, pausing or resuming work,
naming a goal or switching the project — is handed to the daemon as written and
answered by the model. The client's configuration command is carried out by the
client through the engine's runtime settings operations, and its help and exit
commands are carried out by the client without asking the engine at all; a
message that opens with a slash is never sent as a model request instead.

When a daemon call fails, the session shows the reason and the next possible
step and stays usable for the next request; leaving after a failure needs no
restart. Leaving ends the session even while the daemon is still working on
something the session asked for: the client stops without waiting for that
work to answer and gives the terminal back. A daemon that cannot be reached,
refuses the target, answers with an interface version the client does not
support, times out or returns something the client cannot read does not close
the session either, and neither does a missing or older same-machine engine: the
session says what happened and what to do next, keeps accepting messages, and
retries the check so a later message works once a supported daemon or engine is
in place. The explicit one-shot commands still report the same failure and exit
non-zero. Replies follow the language of your message, while the text the daemon
receives stays exactly as you typed it.

Leaving ends the session at once, whether with `/exit` or a session-ending
word: the client sends nothing further to the daemon. Key material never
reaches the screen, because a value that names a secret is replaced before it
is shown, and the conversation that is kept holds that same replaced text.

The conversation belongs to the working place it was held in and outlives the
session. Ending the client, closing the terminal or restarting the machine
takes no completed exchange away: starting the client again in the same working
place shows the earlier dialogue in the order it happened and in the appearance
it had, with your messages and the agent's answers still told apart, and the
whole of it can be scrolled back through. The next message you send continues
that conversation rather than starting a fresh one, because it is handed to the
agent together with the turns that came before it — so the answer relies on what
was said before the restart, including something said only in an earlier turn.
An earlier turn reaches the agent as everything it held: the words, the actions
that were taken, the changes that were proposed and the decisions you took on
them. Your message always travels whole and unaltered; when a conversation is
longer than one request can hold, the turns carried are the ones nearest your
message, your message is never shortened to make room, and the session states
how many earlier turns were not carried with it.
A reply you cut short stays in the conversation, is shown as interrupted rather
than as a completed or a failed answer, and the conversation goes on after it
with the interrupted reply still among the turns the agent receives. Each
working place keeps its own conversation: the turns of another working place
never appear here and never reach the agent. There is one conversation per
working place, so there is nothing to pick, name, search or prune.

Apart from its configuration, help and exit commands — configuration presented
over the engine's runtime settings operations, and help and exit carried out by
the client itself — the interactive session adds no capability of its own:
every answer and every piece of state comes from the daemon through the SDK,
and the client still calls no model, reads no project and runs no check. All
commands below keep working one-shot, with the same output, exit status and
`--json` form as before.

## Commands

Every client command performs one operation of the daemon's published API
through the SDK. `<key>` below is the project the client session selected with
`forgel-code use`; the interactive session also resolves it on its own when it
opens, as described under [Active project](#active-project). A one-shot command
started while nothing was selected sends no project key, so the daemon keeps its
own active project.

| Client command | Purpose |
| --- | --- |
| `forgel-code say <phrase>` | Turn a free phrase into a task |
| `forgel-code status` | State of the task and the milestone |
| `forgel-code tasks` | List tasks |
| `forgel-code task <task>` | State of one task, picked out of the daemon's task list |
| `forgel-code rework <task> <remark...>` | Send a task back for rework with remarks |
| `forgel-code resume` | Start or resume work |
| `forgel-code pause` | Pause work |
| `forgel-code plan "<goal>" [--milestone <key>]` | Decompose the milestone goal into tasks |
| `forgel-code history` | Short session history |
| `forgel-code projects` | List projects |
| `forgel-code session` | Show the session the daemon reports |
| `forgel-code use <key>` | Select the active project |
| `forgel-code config list` | List every setting the engine knows |
| `forgel-code config get <key>` | Read one setting |
| `forgel-code config set <key> [<value>]` | Give one setting a value |
| `forgel-code config unset <key>` | Remove a setting's stored value |

`forgel-code` does not read a project itself: `task <task>` asks the daemon for
its task list and shows the one task you named. If that task is not in the
daemon's answer — or appears there more than once — the client reports it and
exits with a non-zero code.

`rework` acts through the daemon's task operation: sending a task back sends the
reject action, with the remarks travelling as the task's notes. The client adds
no operation and no parameter of its own.

The client offers no way to accept a task. Asking for it on the command line is
refused by the client itself: it says that the client does not offer that
command and names the commands it does offer, reports the same explanation as
its single structured failure when you ask for the machine-readable answer, and
ends with a non-zero status without sending anything to the daemon. The refusal
is the client's own, so it is the same for a same-machine daemon and for a
remote one.

When the daemon does not provide the action a point needs, the client prints the
daemon's own message plus an explicit note that the daemon offers no operation
for this action, and exits with a non-zero code instead of inventing behaviour.
That decision is taken from the structured failure the daemon returns, never
from the wording of its message, so it does not depend on the locale.

### Configuration

The engine owns its runtime settings catalog: the canonical setting names, the
value type and validation, the default, the scope, the description, whether a
setting is secret, whether a change takes effect only after the engine restarts,
and the environment-variable aliases it understands. Only catalog settings can
be set and the engine validates every value. Precedence is an environment value
over a stored value over the declared default. Every answer shows the effective
value and where it comes from; when an environment value is in force above a
stored value, the override is stated plainly and the stored value is shown
separately; and when a change takes effect only after the engine restarts, the
answer says so. A secret value is never returned, echoed or written to the
conversation: wherever settings are displayed a secret is shown only as the mask
the engine reports.

The four configuration operations are `forgel-code config list`,
`forgel-code config get <key>`, `forgel-code config set <key> [<value>]` and
`forgel-code config unset <key>`, and they are the same operations the
interactive session's `/config` command offers. Each one reaches the engine's
own runtime settings operations through the SDK, so the client reads or writes
no configuration file for engine settings, sets nothing in its own process
environment for the engine and keeps no copy of the settings it shows: a change
made by another client of the same engine appears at its new effective value on
the next read. Configuration behaves the same against a same-machine engine and
against a remote engine target, and works against an engine that has no model
key yet. Removing a stored value leaves the default or an overriding environment
value in effect again, and the answer reports the effective value and source
that then apply.

Without a flag the operations print readable text; with `--json` they print one
structured answer in the same envelope as the other commands. An engine refusal
or invalid or incomplete input exits non-zero and, with `--json`, prints one
structured failure report carrying the engine's own message and fields. A
secret value is never printed or echoed: when the value is not supplied as an
argument, `forgel-code config set` asks for it on standard error without echo,
and a secret never appears in the operation's output or its failure report.

The settings that decide how the client reaches an engine — where the engine
lives, a remote engine's address and access token, which engine is used and
where the client was installed from — are not configuration settings and are
neither listed nor settable through configuration. They stay the client's start
options and environment described above, and no connection command is added.

### Output

Without a flag a command prints human readable text. With `--json` it prints
exactly one JSON object to stdout:

```json
{"command": "status", "project": "acme", "ok": true, "result": {}}
```

The `project` field is the project key actually sent to the daemon, or `null`
when nothing was sent. On failure — including an argument-parse error — the
client exits with a non-zero code and, with `--json`, prints one JSON object
with `"ok": false` and the message under `error`. A structured daemon refusal
is a failure even when the daemon's transport succeeds, and its own fields are
carried through. A failure report names what failed: a same-machine daemon
failure reports the daemon, a remote target reports the remote daemon or its
address, and a refused same-machine engine names the engine executable — the
path configured by `--engine`, `$FORGEL_ENGINE` or `forgel`.

### Active project

An interactive session is in exactly one of two project modes: it has one
explicit project, or it has no project at all.

- a project is set when the startup folder lies inside a repository attached to
  a project — the project that owns that repository, at its root or any folder
  below it. The screen states that the project came from the startup folder.
  The answer comes from the repositories attached to projects, so a place the
  client was never used in resolves the same way as one it was used in, and a
  project selected in an earlier session never decides it;
- otherwise no project is set. The screen states that plainly, every daemon
  message appears whatever project it belongs to, nothing is filtered, and
  nothing the owner sends is attributed to any project. Each such message is
  written under the name of the project that reported it, in the order it
  arrived, so no message is mistaken for another project's work; a message that
  names no project belongs to none and is shown as the daemon gave it. The
  daemon's own report
  of the projects it holds is shown as well, read with every state read and while
  the owner waits at the prompt — when the session opens, after each request the
  owner sends, and whenever the daemon reports something new — so the work of
  every project appears unfiltered as it arrives, and none of those projects
  becomes the session's project. The report names every project the daemon
  holds. The daemon's list is drawn whole and contiguous in the work area, with
  its header, every project's entry carrying that project's own name and the
  state the daemon words for it, and its closing rule; the list is built from
  the projects the report names even when its text spells none of them out. A
  project's work wording stands only in that project's own work rows below the
  list, never inside the list itself. Each project's own state is read on that
  project's own key, including the task state and release stage it reports, so
  no project's state stands in for another's; a report that states each
  project's own state shows each project's work under its own name, while a
  report that names only its projects keeps the compact unfiltered section of
  their work. The list and the project work rows share the work area, so every
  project's block stays whole and readable beside the others. Each project keeps
  its own message: when one project's work moves, that project's message and
  its entry in the list change while the other projects' messages, states and
  the earlier report stay where they were, so no project's message is dropped,
  and the same holds while the owner waits at the prompt without sending a
  request.

The project the daemon is currently working on never becomes the session's
project, neither at start nor later, and a daemon message that names a project
never makes it active. A startup folder that could not be consulted leaves the
project undetermined: the screen states that, which reads differently from no
project being set, and the cause is stated with it. These are the only two
modes; nothing else selects a project.

With a project active, that project is the single project of the session: only
its daemon messages appear — a message naming another project is never shown,
and neither is one that names no project at all, since it cannot belong to the
active project — the header, the
working-state section and the task list speak about it, and everything the
session asks the daemon concerns it, so tasks of another project never appear.
With no project active the screen shows the list of every project the daemon
holds, unfiltered and with each project's identity and the state the daemon
words for it whole and readable, beside the work the daemon reports for every
project it holds, unfiltered and without attributing any of it to a project of
the session's own: a report that states each project's own state shows each
project's own work under that project's own name, with the task in progress,
that project's number of completed tasks and last completed task and the next
queued task with that project's number still queued, while a report that names
only its projects keeps the compact unfiltered section of their work; the header
states that no project is set.

A session's active project is resolved when the session opens and keeps that
choice for the whole session; ordinary text never switches or clears it. The
choice belongs to that session alone and is not recorded for the working
place, so a later session opened in a folder of an attached project shows that
folder's project.

Every project-scoped operation then sends the project key with the request. The
client attaches the key to the operation a request actually becomes: the
client's rework action acts through the daemon's task operation, so it is scoped
like any other. The commands that act on the installation rather
than on a project — `resume`, `pause`, `history` and `projects` — take no
project key, so the client sends none there and the request is never refused as
malformed. `forgel-code projects` lists what the daemon knows about.
`forgel-code use <key>` selects a project for the one-shot commands as well, and
they keep sending that project key until another key is selected. A project
named that way is for those commands only: it never decides which project a
session opens on. Set `FORGEL_CODE_HOME` to move the session file.

### Daemon calls and the local daemon

The client performs its operations through the SDK over the daemon's API and
waits for a daemon call to end; it puts no wall-clock limit on it. The daemon
decides when a call is over. Replies and the progress of the work arrive through
the API's event stream while the request runs.

A same-machine daemon needs no token configured by you: the client uses it
automatically. When no local daemon is running, the client asks the engine's own
life-cycle operation to start one in the background and then retries its
request; a daemon that cannot be made available is reported promptly with what
failed and what to do next. A remote target never starts a local daemon.

The engine's command line is used by the client for nothing besides the local
daemon's life cycle — starting a local daemon when none is running, stopping it
and reporting its state — and for the engine's own version report; every other
client operation goes through the SDK over the daemon's API. The daemon holds a
single lock, so two clients asking at the same moment leave exactly one daemon
working.

`--json`, `--engine`, `--remote` and `--token` are parsed as options of their
own and are never substituted inside argument text, so a phrase or remark that
mentions such a word reaches the daemon unchanged. Put `--` before a remark that
itself begins with a hyphen.

## Tests

From a checkout the suite needs the Python standard library, the SDK the client
depends on and no network access:

```sh
python -m unittest discover -s tests
```

That command runs the whole suite — no environment variable, marker or default
option leaves a test out — and it covers the installer scenarios too, which run
the real `install.sh` with a real install through `pip` into a temporary home
directory and a real detected login shell.

The `test` extra declared in `pyproject.toml` brings the pytest the wheel
declares, so an installed copy can run the same suite too.

## License

Apache-2.0. See [LICENSE](LICENSE).
