# Engine contract

Forgel Code depends on the engine interfaces below and on no other engine
interface. This file is their single record. It is derived from the engine side
this project publishes — the documentation published with the engine source for
installing the engine, confirming an installation and answering which version a
target would install — not from the client's own assumptions. Every part of the
client, and the stand-in engine used to exercise it without a real one, expresses
only what is written here.

The engine's published install documentation is the source of this record: its
sections on installing the engine for one user, confirming the installation
with `forgel version --json`, answering which version a target would install
with `--resolve`, and removing the installation. The engine's own installer is
the source for the modes, inputs and the forms it accepts while reading a
version report. The engine's published daemon life-cycle operations are the
source for the engine's own background worker interface. Every other client
operation reaches the daemon through the daemon's published API by means of the
SDK and is not an engine command-line interface.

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
itself and the SDK it uses in the environment the engine installation created,
and its launcher runs that environment's interpreter, so every installed entry
point and launcher starts from that one dependency set. The SDK does not bring
the engine. When the engine installation is kept rather than installed, the
environment it created earlier stays the one reached at that location.

Not guaranteed: any other entry of the engine installation; the client relies
only on the interpreter reached at `venv/bin/python` inside `FORGEL_INSTALL_ROOT`.
The client installation adds its own package and the SDK to that environment and
never reads, changes or removes the engine's own files there.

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
`forgel <command> --json` only for the engine's own version report and for the
local daemon's life-cycle operations, and never for any other client operation:
every other client operation reaches the daemon through the daemon's published
API by means of the SDK. The client never imports the engine and reads the JSON
object the engine prints for those two interfaces. It chooses the executable
from its own documented configuration — `--engine`, then `$FORGEL_ENGINE`, then
the `forgel` command the session resolves — and never invents an engine command
the engine does not publish.

For the engine already in place, the combined installation identifies it the
same way. When the session running the installation does not resolve `forgel`
by name yet, it reads the published entry point `$FORGEL_BIN_DIR/forgel`
instead of mistaking the engine an earlier run placed for an absent one.

## 6. The engine's background worker

The local daemon — the engine's background worker — is identified and managed
only through the engine's own `daemon` command. The combined installation asks
the installed engine about its worker once the engine and the client are both
in place, ends any worker that was running and starts one from the engine copy
now installed. The client also uses the `daemon` command's life-cycle operations
to start a local daemon when none is running, stop it and report its state.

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

## 7. Runtime settings operations

The engine's runtime settings operations are daemon API operations reached
through the SDK, exactly like every other client operation: `settings-list`,
`settings-state`, `settings-get`, `settings-set` and `settings-unset`. Each
takes the optional `project` and `session` parameters; `settings-get`,
`settings-set` and `settings-unset` also take the canonical setting name as
`key` (required), and `settings-set` takes the text `value` (required).

- `settings-list` answers with `project` and `settings`, the engine's catalog
  entries with their effective values. Reading changes nothing.
- `settings-state` answers with `project`, `configured` (whether the engine has
  every setting it needs to run), `missing` (the canonical names of the
  settings that are missing or unusable) and `requirements` (one entry for each
  setting the engine requires, carrying its canonical setting name and whether
  that setting is satisfied, together with the engine's own explanation of what
  it still requires). The client presents only the settings the report marks as
  missing or unusable and never a setting it marks as satisfied, and shows the
  engine's explanation as the engine reported it. Reading changes nothing.
- `settings-get` answers with `project` and `setting`, reported as the listing
  reports that setting.
- `settings-set` stores a value and answers with `changed`, `removed`,
  `restart_required`, the `setting` after the change and `project`.
- `settings-unset` removes a stored value and answers with the same outcome
  fields, where `setting` reports the effective value and source that now apply.

Every setting entry carries: `key` (the canonical setting name, the only name
these operations address); `kind` (the value type); `validation`; `scope`
(`engine` for the whole engine, `project` for one project, `secret` for the
engine's secret store); `description`; `secret` (whether the value is a
secret); `restart` (whether a change applies only after the engine restarts);
`aliases` (the environment names the engine understands, never setting names of
these operations); `default` and `has_default`; `value` (the effective value;
for a secret, the mask `********` when present and `null` when none is set);
`source` (`environment`, `stored`, `default` or `none`); `stored` and
`stored_value`; `override` (an outside value in force above a stored value);
and `present`. Precedence is an outside value over a stored value over the
declared default.

The engine validates every name and value. An unknown setting or an invalid
value is a refusal carrying the engine's message unchanged together with the
attached `setting`, `reason` and, where the engine names one, `parameter`
fields, and changes nothing. A secret value supplied when setting a setting
travels to the engine and is never repeated in the returned outcome, in any
error or in the textual form of any result. Whether removing a value that is
not stored succeeds or fails is the engine's own answer. The same operations,
parameters, outcomes and refusals serve a same-machine connection and a
connection to a remote engine.

## 8. Nothing else

No other engine interface, mode, input, field or report form is used or assumed
anywhere in the client or in the project's stand-ins for the engine. Client
operations — messages, replies, questions and answers, interruption, project
selection and every other capability — reach the daemon through the daemon's
published API by means of the SDK, not through an engine command line.
