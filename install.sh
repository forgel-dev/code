#!/bin/sh
# Forgel Code installer.
#
# One command installs the client into a dependency environment the installation
# creates and owns, with no manual dependency, environment or activation step:
#
#   curl -fsSL https://raw.githubusercontent.com/forgel-dev/code/main/install.sh | sh
#
# The client installed is the published release the client repository names as
# its latest, and its version is whatever that released source declares: this
# script states no client version of its own, so an installed copy always reports
# the version of the source it came from.
#
# The installed client and every launcher this script places run from that
# dedicated dependency environment and never from a runtime or package collection
# supplied elsewhere on the machine: the ``forgel-code`` launcher starts the
# environment's own interpreter in isolated mode, so nothing outside the
# environment can change what it imports. The client package is built in a
# private area first and placed into the environment only once it was checked
# there, so a package or environment that cannot be prepared leaves a previously
# working installation working at its previous version and selects no partial or
# competing environment. The launcher goes into
# ${FORGEL_CODE_BIN:-$HOME/.local/bin}, and that directory is put on PATH
# through one marked block in the profile an interactive login session of the
# login shell reads. The login shell is taken
# from $SHELL, then from the invoking process (ps), then from the account login
# shell; a shell outside the zsh and bash families gets the block in
# $HOME/.profile and a warning that names the edited file. After writing the
# block the installer starts that shell as a login interactive shell from a
# cleared environment, in a process group of its own, under a hard time limit.
# It waits for that shell to finish answering and takes the verdict from that
# answer: a shell that needs a while is judged by what it says, and a shell that
# resolves something other than the launcher it just wrote fails the
# installation. The installer times the check itself, so reaching the limit is
# always a failure that says the shell did not answer, whatever the ordering of
# that shell's own exit and the limit, and a shell that answered inside the
# limit keeps its own outcome. The moment the limit elapses the check is ended
# with a stop the shell cannot refuse, so the check is over at its limit and not
# a grace period after it. Nothing the check started outlives it: the group it
# was given when it started, and the descendants seen in it, are stopped on
# every exit path, and no record the check may have failed to write is needed to
# find them. The installer records what the fresh session resolved, on the
# passing and on the failing path, and a failure names the change it made, where
# the client went and the next step. Re-running the same version leaves one
# installation, one dependency environment and one PATH block, a newer version
# replaces the client and leaves no older copy selected, and running with
# ``--uninstall`` takes the client back out of its environment, removes the
# launcher and the PATH block, and removes a client-owned dependency environment
# while keeping the owner's project data and unrelated files.
#
# Installing the client alone is not enough to use it, so the same run also
# makes sure an engine the client supports is in place. The engine publishes its
# own installer together with its source, and that installer both reports which
# version its inputs would install and installs it. This run obtains that
# installer from the same configured engine source the engine comes from — from
# a local copy of the engine source when one is configured, otherwise from the
# source archive of the release that source publishes, never from its default
# branch — so no engine installer has to be present beforehand and no unreleased
# engine is ever offered or installed. It asks the obtained installer, installing
# nothing, which version the configured source provides, and reads the version of
# an engine that is already present.
# Only then does it decide: a present engine that satisfies the client's minimum
# is kept when the available version is not strictly newer, a strictly newer
# available engine replaces it, and an absent engine is obtained when the
# available version is supported. Anything else ends the run as a failure that
# names the required minimum, the version found or offered and the action the
# user can take. A successful run always states the engine version in place and
# how it was obtained.
#
# The engine installation creates and owns a dependency environment of its own,
# reached at ``venv`` inside FORGEL_INSTALL_ROOT, and places the engine's runtime
# dependencies — including its publishing integration and its usage accounting —
# in it. A client installed together with the engine joins that same environment,
# so the client command and the engine command both run from that one dependency
# set. An installation with ``--client-only`` creates and owns the client's own
# dedicated environment inside the client prefix instead.
#
# The client depends on the daemon API's SDK, so the same run places the SDK into
# that same dependency environment — the shared engine environment for a paired
# installation and the client's own environment for a client-only installation —
# from a released SDK source, never from an unreleased default branch. A local
# SDK copy supplied through FORGEL_SDK_SOURCE lets the whole installation finish
# with no network access. The version requirement the client declares is the
# single source the installation enforces: only an SDK release that satisfies it
# is placed, and an SDK that is unobtainable or unsatisfying fails the run with a
# report naming the required version, the version found or offered and the next
# action, while a previously working installation keeps working at its previous
# versions. The successful run states the SDK version it placed. The SDK is
# prepared in the private working area first, so a failure there changes nothing
# on the machine, and the previous SDK is saved with the previous client so a
# failure while placing either restores both.
#
# Once the engine and the client are both in place, the run checks the engine's
# background worker through the engine's own daemon interface. A worker that was
# running before the run is ended and replaced by one the installed engine copy
# starts, on the installed engine version; when no worker was running, none is
# started. A successful run states that outcome together with the installed
# engine version. When the worker was running and cannot be ended or replaced,
# the run fails with the cause and the next action and prints no success.
# ``--client-only`` installs the client alone and touches neither the engine nor
# its running worker. Reporting a target, and installing one, are the engine
# installer's own jobs; this script only obtains it, decides and delegates, and
# it passes the engine's own published inputs rather than options of its own.
#
# Environment variables:
#   FORGEL_CODE_HOME            client installation prefix (default: $HOME/.local/share/forgel-code)
#   FORGEL_CODE_BIN             launcher directory (default: $HOME/.local/bin)
#   FORGEL_CODE_SOURCE          local checkout to install from, without network
#   FORGEL_CODE_TAG             published tag to install instead of the release the
#                               repository names as its latest
#   FORGEL_CODE_REPOSITORY      repository URL the released client comes from
#   FORGEL_CODE_PYTHON          Python 3 interpreter (default: python3 on PATH)
#   FORGEL_CODE_PROFILE         shell profile to edit (default: chosen from the login shell)
#   FORGEL_CODE_NO_MODIFY_PATH  set to leave the shell profile untouched
#   FORGEL_CODE_NO_PROFILE_EDIT the same opt-out under its older name
#   FORGEL_CODE_TIMEOUT         seconds the fresh-shell check may take (default: 10)
#   FORGEL_SDK_SOURCE           local SDK copy or SDK repository source the run
#                               obtains the SDK from
#                               (default: https://github.com/forgel-dev/sdk)
#   FORGEL_ENGINE_SOURCE        engine source the run obtains the engine and the
#                               engine's own installer from
#                               (default: https://github.com/forgel-dev/forgel)
#   FORGEL_ENGINE               engine binary whose version is read (default: forgel on PATH)
#   FORGEL_INSTALL_ROOT         engine install location whose dependency environment
#                               the installed client shares
#                               (default: $HOME/.local/share/forgel)
#
# The script is POSIX ``sh`` and safe to pipe into: it never reads stdin.

set -eu

# The exact markers an uninstall looks for. They are compared byte for byte.
MARKER_START='# >>> forgel-code >>>'
MARKER_END='# <<< forgel-code <<<'

# A profile whose last line has no final newline cannot be restored byte for
# byte from the block alone: the newline that separates that line from the
# block is indistinguishable from one the file always had. The installer
# records the case in one comment line directly above the block and removes
# that line, with the separator newline, together with the block.
MARKER_SEPARATOR='# forgel-code: the line above had no final newline'

HOME_DIR=${HOME:-/}
PREFIX=${FORGEL_CODE_HOME:-$HOME_DIR/.local/share/forgel-code}
BIN_DIR=${FORGEL_CODE_BIN:-$HOME_DIR/.local/bin}
LAUNCHER=$BIN_DIR/forgel-code
TAG=${FORGEL_CODE_TAG:-}
REPOSITORY=${FORGEL_CODE_REPOSITORY:-https://github.com/forgel-dev/code}

# The engine installation whose dependency environment the client shares: its
# install location, taken with the engine installer's own default, and the
# environment that installation creates and reaches there as ``venv``. With
# ``--client-only``, or when no engine environment exists, the client creates
# and owns its own environment inside its prefix.
ENGINE_ROOT=${FORGEL_INSTALL_ROOT:-$HOME_DIR/.local/share/forgel}
SHARED_ENV=$ENGINE_ROOT/venv

# The state of the installation this run prepares. The work happens in a private
# area first: STAGE holds the client package built from the source, BACKUP_DIR
# what the installation held before, TARGET_ENV the dependency environment the
# installed client runs from, and the rest makes a failure put the previous
# installation back instead of leaving a partial one selected.
STAGE=
BACKUP_DIR=
TARGET_ENV=
CLIENT_VERSION_LINE=
MIN_ENGINE=
PUBLISHED_TARGET=
CREATED_ENV=
LAUNCHER_WRITTEN=
CLIENT_ONLY=0

# The SDK side of the installation: the source the SDK is obtained from, the
# client's declared requirement it must satisfy, the version prepared or found,
# and where the SDK was resolved to before it was staged. The SDK version is the
# single source the installation reports and checks against the client.
SDK_SOURCE=${FORGEL_SDK_SOURCE:-https://github.com/forgel-dev/sdk}
SDK_REQUIREMENT=
SDK_AVAILABLE=
SDK_VERSION=
SDK_SOURCE_PATH=
SDK_REPORT=

# The engine side of the installation: the source the engine and its own
# installer are obtained from, the installer obtained from it, the local copy of
# the engine source the installer is pointed at, and the private directory the
# run keeps its downloads in.
ENGINE_SOURCE=${FORGEL_ENGINE_SOURCE:-https://github.com/forgel-dev/forgel}
ENGINE_INSTALLER=
ENGINE_SOURCE_DIR=
ENGINE_TMP=

# What the engine part of the run learned, filled in before anything is decided.
# A failure report quotes whichever of them are known. The engine version the
# run settled and the outcome statements printed only once the whole combined
# run succeeded are collected here.
ENGINE_MINIMUM=
ENGINE_PRESENT=
ENGINE_AVAILABLE=
ENGINE_FINAL=
ENGINE_REPORT=
WORKER_REPORT=

# The bound in seconds for the engine to end a running background worker. The
# replacement is part of the combined run, so a worker that does not end within
# this bound fails the run instead of delaying it without limit.
WORKER_STOP_LIMIT=10

# What a fresh shell reports back: its own PATH and the path it resolves
# ``forgel-code`` to. The prefixes keep the answer readable next to anything a
# system-wide profile may print.
CHECK_PATH=/usr/bin:/bin
CHECK_COMMAND='printf "forgel-fresh-path=%s\n" "$PATH"; fresh=$(command -v forgel-code || true); printf "forgel-fresh-resolved=%s\n" "$fresh"'

# The bound for the fresh-shell check, in seconds, when FORGEL_CODE_TIMEOUT is
# unset. A login shell reads its startup files in milliseconds; ten seconds
# leaves room on a slow machine and still bounds a shell that never answers. The
# bound covers the whole check: the moment it elapses the check is stopped in a
# way the shell cannot refuse, so nothing is waited for after it.
DEFAULT_VERIFY_LIMIT=10

# The profile files this installer can have written. ``--uninstall`` cleans the
# block out of every one of them, so no stale PATH entry stays behind. The list
# is a superset of what the install path may edit, including ~/.bashrc, because
# a non-login bash session reads that file and an earlier installation could
# have left its block there.
PROFILE_NAMES='.zshrc .zprofile .zshenv .bash_profile .bash_login .profile .bashrc'

# Set by ``verify_profile`` once the fresh shell resolved the launcher.
VERIFIED_PATH=

# What the bounded check owns while it runs: its private directory, the command
# it started, the process group that command leads and the watchdog that bounds
# it. Every one of them is released by ``cleanup_check``, whichever way the
# script ends.
CHECK_DIR=
CHECK_CHILD=
CHECK_GROUP=
CHECK_WATCHER=

# Set by ``cleanup_check`` once the current check has been released, so the exit
# trap and a signal trap cannot release the same check twice.
CHECK_CLEANED=

# Set by ``bounded_run``: the exit status of the checked command and what it
# printed. A status of 124 means the bound elapsed.
CHECK_STATUS=0
CHECK_OUTPUT=

# How two versions are ordered. The ordering is numeric component by
# component and ignores one leading version marker, trailing zero components
# and a build suffix, so ``v1.2.0``, ``1.2`` and ``1.2.0.0`` are the same
# version. An internal pre-release (``X.Y.Z-alpha.N`` and the other forms)
# sorts below the final version with the same components; alpha sorts below
# beta, and beta below rc. A version that carries no such form cannot be
# ordered at all: the helper exits with status 2 and the caller treats that
# version as not satisfying a minimum. ``ge``, ``gt``, ``eq``, ``le`` and
# ``lt`` compare; ``satisfies`` checks a comma-separated requirement specifier
# against one version with the same ordering; every operation exits 0 only for
# a true answer.
VERSION_HELPER='
import re
import sys

PRERELEASE = re.compile(
    r"^(?P<base>\d+(?:\.\d+)*)"
    r"(?:-(?P<kind>alpha|beta|rc)\.?(?P<num>\d+)"
    r"|(?P<pep>a|b|rc)(?P<pep_num>\d+))?$"
)
STAGES = {"alpha": 0, "a": 0, "beta": 1, "b": 1, "rc": 2}
FINAL_STAGE = 3

def parse(text):
    text = text.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    text = text.split("+", 1)[0]
    if not text:
        return None
    match = PRERELEASE.match(text)
    if match is None:
        return None
    numbers = [int(part) for part in match.group("base").split(".")]
    while len(numbers) < 3:
        numbers.append(0)
    kind = match.group("kind") or match.group("pep")
    number = match.group("num") or match.group("pep_num")
    if kind is None:
        return (tuple(numbers), FINAL_STAGE, 0)
    return (tuple(numbers), STAGES[kind], int(number or 0))

if len(sys.argv) < 4:
    sys.exit(2)
operator, left, right = sys.argv[1], sys.argv[2], sys.argv[3]

def key_of(parsed, width):
    numbers = list(parsed[0]) + [0] * (width - len(parsed[0]))
    return tuple(numbers) + (parsed[1], parsed[2])

def satisfied(spec, version):
    if version is None:
        return None
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        match = re.match(r"^(===|==|!=|>=|<=|~=|>|<)\s*(.+)$", part)
        if match is None:
            return None
        wanted = parse(match.group(2).strip())
        if wanted is None:
            return None
        width = max(len(version[0]), len(wanted[0]))
        got_key = key_of(version, width)
        wanted_key = key_of(wanted, width)
        op = match.group(1)
        if op == "===":
            ok = str(version) == str(wanted)
        elif op == "==":
            ok = got_key == wanted_key
        elif op == "!=":
            ok = got_key != wanted_key
        elif op == ">=":
            ok = got_key >= wanted_key
        elif op == ">":
            ok = got_key > wanted_key
        elif op == "<=":
            ok = got_key <= wanted_key
        elif op == "<":
            ok = got_key < wanted_key
        else:
            numbers = list(wanted[0])
            keep = len(numbers) - 1
            if keep < 1:
                return None
            prefix = tuple(list(version[0])[:keep]) == tuple(numbers[:keep])
            ok = got_key >= wanted_key and prefix
        if not ok:
            return False
    return True

if operator == "satisfies":
    second = parse(right)
    if second is None:
        sys.exit(2)
    answer = satisfied(left, second)
    if answer is None:
        sys.exit(2)
    sys.exit(0 if answer else 1)
first = parse(left)
second = parse(right)
if first is None or second is None:
    sys.exit(2)
width = max(len(first[0]), len(second[0]))
one_key = key_of(first, width)
two_key = key_of(second, width)
if operator == "ge":
    sys.exit(0 if one_key >= two_key else 1)
if operator == "gt":
    sys.exit(0 if one_key > two_key else 1)
if operator == "eq":
    sys.exit(0 if one_key == two_key else 1)
if operator == "le":
    sys.exit(0 if one_key <= two_key else 1)
if operator == "lt":
    sys.exit(0 if one_key < two_key else 1)
sys.exit(2)
'

# How the engine's own installer is obtained from the configured engine source.
# A local copy of the engine source carries it. A remote source is read the way
# it publishes its releases: it names its release at ``/releases/latest``, which
# redirects to that release, and it serves the released source tree as the
# archive of that release's ref. The installer inside that released tree is the
# one used, so the version this run learns and the engine it installs are both
# the released engine and never the source's default branch. The program prints
# the directory holding the installer and exits non-zero, with one cause on
# standard error, when the source supplies none.
ENGINE_FETCH_HELPER='
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

AGENT = {"User-Agent": "forgel-code-installer"}

def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)

def carries_installer(directory):
    return (directory / "install.sh").is_file()

def locate(root):
    if carries_installer(root):
        return root
    for candidate in sorted(root.rglob("install.sh"), key=str):
        if candidate.is_file():
            return candidate.parent
    return None

def released_ref(source):
    """The release the source publishes, as that source names it."""

    url = source.rstrip("/") + "/releases/latest"
    request = urllib.request.Request(url, headers=AGENT)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            landed = response.geturl()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        fail("the engine source %s names no published release: %s" % (source, exc))
    marker = "/releases/tag/"
    position = landed.rfind(marker)
    if position < 0:
        fail("the engine source %s names no published release" % source)
    reference = landed[position + len(marker):].split("?")[0].split("#")[0].strip("/")
    if not reference:
        fail("the engine source %s names no published release" % source)
    return reference

def fetch(url, source):
    request = urllib.request.Request(url, headers=AGENT)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return response.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        fail("the engine source %s cannot be reached: %s" % (source, exc))

source, destination = sys.argv[1], sys.argv[2]
tree = Path(source).expanduser()
if tree.is_dir():
    if not carries_installer(tree):
        fail("the engine source %s carries no install.sh" % tree)
    print(tree)
    sys.exit(0)
if not source.startswith(("http://", "https://")):
    fail("the engine source %s is neither a directory nor a remote source" % source)
reference = released_ref(source)
url = (
    source.rstrip("/")
    + "/archive/refs/tags/"
    + urllib.parse.quote(reference, safe="")
    + ".tar.gz"
)
payload = fetch(url, source)
target = Path(destination)
target.mkdir(parents=True, exist_ok=True)
archive = target / "engine.tar.gz"
archive.write_bytes(payload)
try:
    with tarfile.open(archive) as bundle:
        members = []
        for member in bundle.getmembers():
            if Path(member.name).is_absolute() or ".." in Path(member.name).parts:
                fail("the engine source %s answered with an unsafe archive" % source)
            if member.isfile() or member.isdir():
                members.append(member)
        options = {}
        if hasattr(tarfile, "data_filter"):
            options["filter"] = "data"
        bundle.extractall(target, members=members, **options)
except (tarfile.TarError, OSError) as exc:
    fail("the engine source %s answered with an unreadable archive: %s" % (source, exc))
found = locate(target)
if found is None:
    fail("the engine source %s carries no install.sh" % source)
print(found)
'

# How the SDK's released source is obtained from its configured source. A local
# copy is used as it is; a remote source is read the way it publishes its
# releases: it names its release at ``/releases/latest``, which redirects to that
# release, and it serves the released source tree as the archive of that
# release's ref, never its default branch. The program prints the directory
# holding the SDK source and exits non-zero, with one cause on standard error,
# when the source supplies none.
SDK_FETCH_HELPER='
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

AGENT = {"User-Agent": "forgel-code-installer"}

def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)

def carries_source(directory):
    if not directory.is_dir():
        return False
    if (
        (directory / "pyproject.toml").is_file()
        or (directory / "setup.py").is_file()
        or (directory / "setup.cfg").is_file()
    ):
        return True
    return (directory / "sdk" / "__init__.py").is_file()

def locate(root):
    if carries_source(root):
        return root
    for candidate in sorted(root.rglob("pyproject.toml"), key=str):
        if candidate.is_file() and candidate.parent != root:
            return candidate.parent
    for candidate in sorted(root.rglob("sdk"), key=str):
        if (candidate / "__init__.py").is_file():
            return candidate.parent
    return None

def released_ref(source):
    url = source.rstrip("/") + "/releases/latest"
    request = urllib.request.Request(url, headers=AGENT)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            landed = response.geturl()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        fail("the SDK source %s names no published release: %s" % (source, exc))
    marker = "/releases/tag/"
    position = landed.rfind(marker)
    if position < 0:
        fail("the SDK source %s names no published release" % source)
    reference = landed[position + len(marker):].split("?")[0].split("#")[0].strip("/")
    if not reference:
        fail("the SDK source %s names no published release" % source)
    return reference

def fetch(url, source):
    request = urllib.request.Request(url, headers=AGENT)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return response.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        fail("the SDK source %s cannot be reached: %s" % (source, exc))

source, destination = sys.argv[1], sys.argv[2]
tree = Path(source).expanduser()
if tree.is_dir():
    found = locate(tree)
    if found is None:
        fail("the SDK source %s carries no SDK source" % tree)
    print(found)
    sys.exit(0)
if not source.startswith(("http://", "https://")):
    fail("the SDK source %s is neither a local copy nor a remote source" % source)
reference = released_ref(source)
url = (
    source.rstrip("/")
    + "/archive/refs/tags/"
    + urllib.parse.quote(reference, safe="")
    + ".tar.gz"
)
payload = fetch(url, source)
target = Path(destination)
target.mkdir(parents=True, exist_ok=True)
archive = target / "sdk.tar.gz"
archive.write_bytes(payload)
try:
    with tarfile.open(archive) as bundle:
        members = []
        for member in bundle.getmembers():
            if Path(member.name).is_absolute() or ".." in Path(member.name).parts:
                fail("the SDK source %s answered with an unsafe archive" % source)
            if member.isfile() or member.isdir():
                members.append(member)
        options = {}
        if hasattr(tarfile, "data_filter"):
            options["filter"] = "data"
        bundle.extractall(target, members=members, **options)
except (tarfile.TarError, OSError) as exc:
    fail("the SDK source %s answered with an unreadable archive: %s" % (source, exc))
found = locate(target)
if found is None:
    fail("the SDK source %s carries no SDK source" % source)
print(found)
'

# The SDK version requirement the prepared client declares, read from the
# metadata pip built for it. The client declaration is the single source: the
# installation enforces exactly what the prepared client carries.
SDK_REQUIREMENT_HELPER='
import re
import sys
from pathlib import Path

site = Path(sys.argv[1])
for metadata in sorted(site.glob("forgel_code-*.dist-info/METADATA")):
    for line in metadata.read_text(encoding="utf-8").splitlines():
        if not line.lower().startswith("requires-dist:"):
            continue
        value = line.split(":", 1)[1].strip()
        name = re.split(r"[<>=!~;\[\s(]", value, 1)[0].strip()
        if name.lower().replace("_", "-") != "sdk":
            continue
        rest = value[len(name):].split(";", 1)[0].strip()
        if rest.startswith("(") and rest.endswith(")"):
            rest = rest[1:-1].strip()
        print("sdk" + rest)
        sys.exit(0)
sys.exit(1)
'

# The version of the SDK staged in the private area, read from the metadata of
# the installed distribution. The metadata is the authoritative version of a
# prepared package.
SDK_VERSION_HELPER='
import sys
from pathlib import Path

site = Path(sys.argv[1])
for metadata in sorted(site.glob("*.dist-info/METADATA")):
    name = None
    version = None
    for line in metadata.read_text(encoding="utf-8").splitlines():
        lower = line.lower()
        if lower.startswith("name:") and name is None:
            name = line.split(":", 1)[1].strip()
        elif lower.startswith("version:") and version is None:
            version = line.split(":", 1)[1].strip()
    if name and name.lower().replace("_", "-") == "sdk" and version:
        print(version)
        sys.exit(0)
sys.exit(1)
'

# How the engine's background worker is inspected and directed. The engine's
# daemon interface is the single source of the worker's identity: --status
# reports whether a worker runs and which engine copy and version it runs,
# --stop ends the running worker, and --ensure starts one from the engine copy
# being run when none is running. The status helper prints the worker state as
# lines the shell can read, or a cause and a non-zero status when the engine
# cannot report it. The action helper runs one daemon action and prints a cause
# and a non-zero status when it fails.
WORKER_STATUS_HELPER='
import sys

from forgel_code.engine import Engine, EngineError

try:
    payload = Engine(sys.argv[1]).run(("daemon", "--status"))
except EngineError as exc:
    print(exc.message)
    sys.exit(1)

running = payload.get("running")
if running is False:
    print("none")
    sys.exit(0)
if running is not True:
    print("the engine reported no background worker state")
    sys.exit(1)
pid = payload.get("pid")
version = payload.get("version")
engine = payload.get("engine")
if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
    print("the engine reported a running worker without a process identifier")
    sys.exit(1)
if not isinstance(version, str) or not version.strip():
    print("the engine reported a running worker without naming the engine version it runs")
    sys.exit(1)
if not isinstance(engine, str) or not engine.strip():
    print("the engine reported a running worker without naming the engine copy it runs")
    sys.exit(1)
print("running")
print(version.strip())
print(engine.strip())
print(pid)
'

WORKER_ACTION_HELPER='
import sys

from forgel_code.engine import Engine, EngineError

try:
    Engine(sys.argv[1]).run(("daemon", sys.argv[2]))
except EngineError as exc:
    print(exc.message)
    sys.exit(1)
print("ok")
'

# How the released client is identified when the run has neither a checkout nor
# a tag to install. The repository names its release at ``/releases/latest``,
# which redirects to that release's tag page; the tag read from the redirect is
# the released source the client is installed from. The version itself is never
# written here: it is whatever that released source declares, so the installed
# copy and its version report cannot disagree.
CLIENT_RELEASE_HELPER='
import sys
import urllib.error
import urllib.request

AGENT = {"User-Agent": "forgel-code-installer"}

def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)

repository = sys.argv[1].rstrip("/")
request = urllib.request.Request(repository + "/releases/latest", headers=AGENT)
try:
    with urllib.request.urlopen(request, timeout=300) as response:
        landed = response.geturl()
except (urllib.error.URLError, OSError, ValueError) as exc:
    fail("the client source %s names no published release: %s" % (repository, exc))
marker = "/releases/tag/"
position = landed.rfind(marker)
if position < 0:
    fail("the client source %s names no published release" % repository)
reference = landed[position + len(marker):].split("?")[0].split("#")[0].strip("/")
if not reference:
    fail("the client source %s names no published release" % repository)
print(reference)
'

usage() {
    cat <<'USAGE'
Usage: install.sh [--client-only] [--uninstall] [--help]

Installs the Forgel Code client and the daemon API SDK it depends on into a
dependency environment the installation creates and owns, and its launcher into
${FORGEL_CODE_BIN:-$HOME/.local/bin}, adding that directory to PATH with one
marked block in the profile the login shell reads. No manual dependency,
environment or activation step is needed. The client installed is the newest
published release, and its version is the one that released source declares.
The SDK is taken from a released source that satisfies the version requirement
the client declares, and the run states the SDK version it placed. The result
is checked in a freshly started login interactive shell under a bounded time
limit. The same run also makes sure an engine the client supports is in place
and shares the dependency environment with it, and states which engine version
it ended with and how it was obtained.

  --client-only  install the client alone with its own dependency environment
                 and leave any engine untouched
  --uninstall    remove the client, its launcher, its PATH block and the
                 client-owned dependency environment, keeping project data
  --help         show this text

The SDK comes from ${FORGEL_SDK_SOURCE:-https://github.com/forgel-dev/sdk},
read as a local SDK copy or as the release that source publishes; set
FORGEL_SDK_SOURCE to a local SDK copy to install with no network access.

The engine and the engine's own installer come from
${FORGEL_ENGINE_SOURCE:-https://github.com/forgel-dev/forgel}, read as a local
engine source or as the release that source publishes; set FORGEL_ENGINE_SOURCE
to point the run at another engine source.

Set FORGEL_CODE_NO_MODIFY_PATH=1 to leave the shell profile untouched; the
script then prints the exact export PATH=... line to add yourself.
USAGE
}

detect_python() {
    if [ -n "${FORGEL_CODE_PYTHON:-}" ]; then
        printf '%s\n' "$FORGEL_CODE_PYTHON"
        return 0
    fi
    if command -v python3 >/dev/null 2>&1; then
        command -v python3
        return 0
    fi
    if command -v python >/dev/null 2>&1; then
        command -v python
        return 0
    fi
    return 1
}

# Whether a file carries a line that contains the given fixed text. The shell
# reads the file itself, so the check does not depend on an external search
# tool being present or answering on whatever PATH the run starts with.
file_contains_text() {
    file=$1
    text=$2
    while IFS= read -r line || [ -n "$line" ]; do
        case $line in
            *"$text"*) return 0 ;;
        esac
    done < "$file"
    return 1
}

# A directory counts as a checkout only when it is this project, so a stray
# pyproject.toml next to the caller cannot silently install another package.
is_forgel_code_source() {
    directory=$1
    if [ -z "$directory" ] || [ ! -d "$directory" ]; then
        return 1
    fi
    if [ ! -d "$directory/forgel_code" ] || [ ! -f "$directory/pyproject.toml" ]; then
        return 1
    fi
    file_contains_text "$directory/pyproject.toml" 'name = "forgel-code"'
}

# The directory holding this script. With ``curl ... | sh`` there is none.
script_directory() {
    case ${0:-} in
        */*) cd -P -- "${0%/*}" 2>/dev/null && pwd ;;
        *) return 1 ;;
    esac
}

# The tag of the release the client repository publishes. The installation keeps
# no version of its own, so an install without a checkout or a chosen tag still
# takes the version from the released source it installs.
released_client_tag() {
    "$PYTHON" -c "$CLIENT_RELEASE_HELPER" "$REPOSITORY"
}

resolve_source() {
    if [ -n "${FORGEL_CODE_SOURCE:-}" ]; then
        if ! is_forgel_code_source "$FORGEL_CODE_SOURCE"; then
            echo "install.sh: FORGEL_CODE_SOURCE is not a Forgel Code checkout: $FORGEL_CODE_SOURCE" >&2
            return 1
        fi
        printf '%s\n' "$FORGEL_CODE_SOURCE"
        return 0
    fi
    for candidate in "$(script_directory 2>/dev/null || true)" "$(pwd)"; do
        if is_forgel_code_source "$candidate"; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    if [ -n "$TAG" ]; then
        printf '%s\n' "$REPOSITORY/archive/refs/tags/$TAG.tar.gz"
        return 0
    fi
    if ! released=$(released_client_tag); then
        echo "install.sh: cannot determine the released client version from $REPOSITORY" >&2
        echo "install.sh: set FORGEL_CODE_TAG to a published tag, or FORGEL_CODE_SOURCE to a Forgel Code checkout" >&2
        return 1
    fi
    printf '%s\n' "$REPOSITORY/archive/refs/tags/$released.tar.gz"
}

# The account login shell: the macOS Directory Service entry first, then the
# passwd database. Prints nothing when neither source answers.
account_login_shell() {
    if command -v dscl >/dev/null 2>&1; then
        found=$(dscl . -read "$HOME_DIR" UserShell 2>/dev/null | sed -n 's/^UserShell:[[:space:]]*//p' | head -n 1) || found=
        if [ -n "$found" ]; then
            printf '%s\n' "$found"
            return 0
        fi
    fi
    user=$(id -u 2>/dev/null) || user=
    if [ -n "$user" ]; then
        found=
        if command -v getent >/dev/null 2>&1; then
            found=$(getent passwd "$user" 2>/dev/null | cut -d: -f7 | head -n 1) || found=
        fi
        if [ -z "$found" ] && [ -r /etc/passwd ]; then
            found=$(awk -F: -v u="$user" '$3 == u { print $7; exit }' /etc/passwd) || found=
        fi
        if [ -n "$found" ]; then
            printf '%s\n' "$found"
            return 0
        fi
    fi
    printf '\n'
}

shell_name() {
    printf '%s\n' "${1##*/}"
}

# The shells whose login sessions this installer can place a PATH block for.
is_handled_shell() {
    case $(shell_name "$1") in
        zsh|bash|sh|dash|ksh|ksh93|mksh|pdksh|ash|yash) return 0 ;;
    esac
    return 1
}

# The shell of the invoking process, read with ps. A piped run often has no
# useful $SHELL but a meaningful parent shell. Prints nothing when that process
# is not a shell this installer handles or cannot be resolved.
parent_login_shell() {
    if ! command -v ps >/dev/null 2>&1; then
        return 1
    fi
    pid=${PPID:-}
    if [ -z "$pid" ]; then
        return 1
    fi
    found=$(ps -p "$pid" -o comm= 2>/dev/null) || found=
    found=${found%%[[:space:]]*}
    # A login shell often reports itself as ``-zsh``.
    found=${found#-}
    if [ -z "$found" ] || ! is_handled_shell "$found"; then
        return 1
    fi
    if ! resolved=$(command -v "$found" 2>/dev/null) || [ -z "$resolved" ]; then
        return 1
    fi
    printf '%s\n' "$resolved"
}

# The shell that reads the edited profile for an interactive login session.
# $SHELL decides when it names a shell we handle; otherwise the invoking process
# and then the account login shell decide, and a POSIX ``sh`` is the last
# resort, which reads $HOME/.profile. An empty $SHELL never decides for bash by
# itself.
detect_login_shell() {
    candidate=${SHELL:-}
    if [ -n "$candidate" ] && is_handled_shell "$candidate"; then
        printf '%s\n' "$candidate"
        return 0
    fi
    candidate=$(parent_login_shell) || candidate=
    if [ -n "$candidate" ]; then
        printf '%s\n' "$candidate"
        return 0
    fi
    candidate=$(account_login_shell) || candidate=
    if [ -n "$candidate" ] && is_handled_shell "$candidate"; then
        printf '%s\n' "$candidate"
        return 0
    fi
    printf '%s\n' /bin/sh
}

shell_family() {
    case $(shell_name "$1") in
        zsh) printf '%s\n' zsh ;;
        bash) printf '%s\n' bash ;;
        *) printf '%s\n' posix ;;
    esac
}

# Which profile file an interactive login session of the detected shell reads.
# The block never goes into $HOME/.bashrc alone: a login bash does not read it.
profile_path() {
    if [ -n "${FORGEL_CODE_PROFILE:-}" ]; then
        printf '%s\n' "$FORGEL_CODE_PROFILE"
        return 0
    fi
    case $(shell_family "$DETECTED_SHELL") in
        zsh)
            printf '%s\n' "$HOME_DIR/.zshrc"
            ;;
        bash)
            for name in .bash_profile .bash_login .profile; do
                if [ -f "$HOME_DIR/$name" ]; then
                    printf '%s\n' "$HOME_DIR/$name"
                    return 0
                fi
            done
            printf '%s\n' "$HOME_DIR/.bash_profile"
            ;;
        *)
            printf '%s\n' "$HOME_DIR/.profile"
            ;;
    esac
}

no_profile_edit() {
    case ${FORGEL_CODE_NO_MODIFY_PATH:-} in
        ''|0|false|no|off) ;;
        *) return 0 ;;
    esac
    case ${FORGEL_CODE_NO_PROFILE_EDIT:-} in
        ''|0|false|no|off) ;;
        *) return 0 ;;
    esac
    return 1
}

# The marked block. Its body is a POSIX ``case ":$PATH:"`` guard: the launcher
# directory is prepended only when it is not already in PATH, so sourcing the
# block twice, or from several profiles, leaves one entry in PATH.
print_block() {
    printf '%s\n' "$MARKER_START"
    printf 'case ":$PATH:" in\n'
    printf '    *":%s:"*) ;;\n' "$BIN_DIR"
    printf '    *) PATH="%s:$PATH" ;;\n' "$BIN_DIR"
    printf 'esac\n'
    printf 'export PATH\n'
    printf '%s\n' "$MARKER_END"
}

# Whether the last byte of the file is a newline.
ends_with_newline() {
    [ -s "$1" ] || return 1
    [ "$(tail -c 1 "$1" | wc -l | tr -d ' ')" = "1" ]
}

# Whether a start marker is left open, without an end marker after it. Such a
# block is not a block: where it ends is unknown, so it is never removed and the
# file is left exactly as it is. Status 0 means an open marker was found, 1 a
# well-formed or marker-free file, anything else that the file is unreadable.
has_unclosed_block() {
    awk -v start="$MARKER_START" -v end="$MARKER_END" '
        $0 == start { inside = 1; next }
        $0 == end { inside = 0 }
        END { exit (inside ? 0 : 1) }
    ' "$1"
}

# Drop the marked block, if there is one. Every other line is kept byte for
# byte, including whether the file ended with a newline: the rewrite carries
# the last line without a terminator when the input had none. A block this
# installer appended after a last line that had no final newline carries the
# separator comment, and both go away, so uninstall restores the original. An
# unterminated start marker is reported and the file is left untouched, because
# removing everything from that marker on would delete unrelated content.
remove_profile_block() {
    profile=$1
    if [ ! -f "$profile" ]; then
        return 0
    fi
    if ! file_contains_text "$profile" "$MARKER_START"; then
        return 0
    fi
    scan=0
    has_unclosed_block "$profile" || scan=$?
    case $scan in
        0)
            echo "install.sh: $profile has a '$MARKER_START' line with no matching '$MARKER_END' line; leaving the file unchanged. Repair that block and run install.sh again." >&2
            return 1
            ;;
        1) ;;
        *)
            echo "install.sh: cannot read $profile" >&2
            return 1
            ;;
    esac
    tmp=$profile.forgel-code.$$
    if ! cp -p "$profile" "$tmp"; then
        echo "install.sh: cannot write next to $profile" >&2
        return 1
    fi
    final_newline=0
    if ends_with_newline "$profile"; then
        final_newline=1
    fi
    if ! awk -v start="$MARKER_START" -v end="$MARKER_END" \
            -v separator="$MARKER_SEPARATOR" -v final_newline="$final_newline" '
            { text[NR] = $0 }
            END {
                total = NR
                kept = 0
                inside = 0
                block_end = 0
                for (i = 1; i <= total; i++) {
                    if (inside == 0 && text[i] == start) {
                        inside = 1
                        block_end = 0
                        continue
                    }
                    if (inside == 1) {
                        if (text[i] == end) {
                            inside = 0
                            block_end = i
                        }
                        continue
                    }
                    kept++
                    kept_text[kept] = text[i]
                    kept_index[kept] = i
                }
                restore_missing_newline = 0
                if (block_end == total && kept > 0 && kept_text[kept] == separator) {
                    kept--
                    restore_missing_newline = 1
                }
                for (i = 1; i <= kept; i++) {
                    terminate = 1
                    if (i == kept && restore_missing_newline == 1) {
                        terminate = 0
                    } else if (i == kept && kept_index[i] == total && final_newline == 0) {
                        terminate = 0
                    }
                    if (terminate) {
                        printf "%s\n", kept_text[i]
                    } else {
                        printf "%s", kept_text[i]
                    }
                }
            }
        ' "$profile" > "$tmp"; then
        rm -f "$tmp"
        echo "install.sh: cannot rewrite $profile" >&2
        return 1
    fi
    if ! mv "$tmp" "$profile"; then
        rm -f "$tmp"
        echo "install.sh: cannot replace $profile" >&2
        return 1
    fi
    return 0
}

# Exactly one block, whatever the profile already held. The previous block is
# removed first and only then is the new one appended, so an interrupted run
# leaves one block at most. The append is byte-stable: a second run over the
# same profile rewrites it to the same bytes, and a last line without a final
# newline is recorded so the block can be dropped without leaving a newline
# behind.
add_profile_block() {
    profile=$1
    case $profile in
        */*) mkdir -p "${profile%/*}" || return 1 ;;
    esac
    if ! remove_profile_block "$profile"; then
        return 1
    fi
    {
        if [ -s "$profile" ] && ! ends_with_newline "$profile"; then
            printf '\n'
            printf '%s\n' "$MARKER_SEPARATOR"
        fi
        print_block
    } >> "$profile" || return 1
    return 0
}

# The bound in seconds: FORGEL_CODE_TIMEOUT when it is a positive integer, the
# built-in default otherwise.
verify_limit() {
    configured=${FORGEL_CODE_TIMEOUT:-}
    case $configured in
        ''|*[!0-9]*)
            printf '%s\n' "$DEFAULT_VERIFY_LIMIT"
            return 0
            ;;
    esac
    if [ "$configured" -lt 1 ]; then
        printf '%s\n' "$DEFAULT_VERIFY_LIMIT"
        return 0
    fi
    printf '%s\n' "$configured"
}

# The current time in milliseconds, so the check can be timed. A ``date`` with
# nanoseconds answers with them; one without that extension (macOS writes the
# literal ``N``) falls back to the interpreter the installer already requires,
# and to whole seconds only when nothing finer answers. A host with no usable
# clock reports 0, and the verdict is then the recorded timeout alone.
now_millis() {
    stamp=$(date +%s%N 2>/dev/null) || stamp=
    case $stamp in
        ''|*[!0-9]*) stamp= ;;
    esac
    if [ "${#stamp}" -ge 19 ]; then
        printf '%s\n' "$((stamp / 1000000))"
        return 0
    fi
    if [ -n "${PYTHON:-}" ]; then
        stamp=$("$PYTHON" -c 'import time; print(int(time.time() * 1000))' 2>/dev/null) || stamp=
        case $stamp in
            ''|*[!0-9]*) stamp= ;;
        esac
        if [ -n "$stamp" ]; then
            printf '%s\n' "$stamp"
            return 0
        fi
    fi
    stamp=$(date +%s 2>/dev/null) || stamp=
    case $stamp in
        ''|*[!0-9]*) stamp=0 ;;
    esac
    printf '%s\n' "$((stamp * 1000))"
}

# An unpredictable name component, so the check directory cannot be guessed
# and pre-created by another user.
random_token() {
    token=
    if [ -r /dev/urandom ] && command -v od >/dev/null 2>&1; then
        token=$(od -An -N 8 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n') || token=
    fi
    case $token in
        ''|*[!0-9a-f]*) token= ;;
    esac
    if [ -z "$token" ]; then
        token=$$$$$$
    fi
    printf '%s\n' "$token"
}

# A directory only the current user can enter or read, under the system
# temporary directory, with a name nobody can predict.
create_check_dir() {
    parent=${TMPDIR:-/tmp}
    if [ -z "$parent" ] || [ ! -d "$parent" ]; then
        parent=/tmp
    fi
    attempt=0
    while [ "$attempt" -lt 10 ]; do
        candidate=$parent/forgel-code-check.$(random_token)
        if (umask 077 && mkdir -m 700 "$candidate" 2>/dev/null); then
            CHECK_DIR=$candidate
            return 0
        fi
        attempt=$((attempt + 1))
    done
    echo "install.sh: cannot create a private directory under $parent" >&2
    return 1
}

# The members of a process group, one pid per line.
process_group() {
    ps -A -o pid= -o pgid= 2>/dev/null | awk -v group="$1" '$2 == group { print $1 }'
}

# Every descendant of a process, one pid per line.
process_tree() {
    ps -A -o pid= -o ppid= 2>/dev/null | awk -v root="$1" '
        { parent[$1] = $2; ids[NR] = $1 }
        END {
            frontier[0] = root
            count = 1
            for (i = 0; i < count; i++) {
                for (j = 1; j <= NR; j++) {
                    pid = ids[j]
                    if (parent[pid] == frontier[i] && !(pid in seen)) {
                        seen[pid] = 1
                        frontier[count] = pid
                        count++
                    }
                }
            }
            for (i = 1; i < count; i++) print frontier[i]
        }'
}

# The process group this installer itself runs in, or nothing when it cannot be
# read. The checked command is never signalled through a group it shares with
# the installer.
own_group() {
    command -v ps >/dev/null 2>&1 || return 0
    ps -o pgid= -p "$$" 2>/dev/null | tr -d ' ' || true
}

# The members of the checked command's own group, one pid per line, and nothing
# at all for the installer's own group.
group_members() {
    group=$1
    case $group in
        ''|*[!0-9]*) return 0 ;;
    esac
    own=$(own_group) || own=
    if [ -n "$own" ] && [ "$group" = "$own" ]; then
        return 0
    fi
    process_group "$group"
}

# Every process the check is responsible for, one pid per line: the members of
# the group the check was given when it started, and the descendants of the
# checked command as they are at this moment. The list is taken before anything
# is signalled, because a process whose parent is stopped first is reparented at
# once and can no longer be found from that parent.
check_processes() {
    group_members "$CHECK_GROUP"
    if [ -n "$CHECK_CHILD" ]; then
        process_tree "$CHECK_CHILD"
    fi
}

# Start the checked command in a process group of its own, and record that group
# for the whole lifetime of the check: the command may exit at once while
# something it started lives on in the same group. The launcher puts itself in a
# new session, and so in a new process group, before it runs the command; the
# group id is therefore its own pid. Python is already required to install the
# client. A shell without it falls back to its own job control, and otherwise to
# the descendant sweep alone.
start_check() {
    out=$1
    shift
    if [ -n "${PYTHON:-}" ] && "$PYTHON" -c 'import os' >/dev/null 2>&1; then
        "$PYTHON" -c '
import os, sys
try:
    os.setsid()
except OSError:
    try:
        os.setpgid(0, 0)
    except OSError:
        pass
try:
    os.execvp(sys.argv[1], sys.argv[1:])
except OSError:
    os._exit(127)
' "$@" > "$out" 2>/dev/null < /dev/null &
    else
        set -m 2>/dev/null || true
        "$@" > "$out" 2>/dev/null < /dev/null &
    fi
    CHECK_CHILD=$!
    set +m 2>/dev/null || true
    CHECK_GROUP=$CHECK_CHILD
    return 0
}

# Signal every member of a process group. The caller's own group is never
# signalled, so a check that could not be placed in a group of its own cannot
# make the cleanup reach the installer itself.
signal_group() {
    signal=$1
    group=$2
    members=$(group_members "$group")
    if [ -z "$members" ]; then
        return 0
    fi
    if kill -"$signal" "-$group" 2>/dev/null; then
        return 0
    fi
    # A shell that cannot name a group signals its members one by one.
    for pid in $members; do
        kill -"$signal" "$pid" 2>/dev/null || true
    done
    return 0
}

# Stop everything the check started, in one step that cannot be refused: the
# group the checked command was given when it started, everything that stayed in
# it and everything it is still descending from, and the command itself. It runs
# on the success path as well as on the limit path, and it needs no record the
# check may have failed to write: what to stop is the identity the check was
# given when it began.
stop_check() {
    signal=$1
    pids=$(check_processes)
    signal_group "$signal" "$CHECK_GROUP"
    for pid in $pids; do
        kill -"$signal" "$pid" 2>/dev/null || true
    done
    if [ -n "$CHECK_CHILD" ]; then
        kill -"$signal" "$CHECK_CHILD" 2>/dev/null || true
    fi
    return 0
}

# Release everything the bounded check owns: the watchdog, the checked process
# group with the descendants that left it, and the private directory. It runs at
# most once per check, so the exit trap and a signal trap cannot release the
# same check twice and a second call is a no-op. Every piece of state the
# release reads is cleared only after it has been used.
cleanup_check() {
    # The engine's private directory is released on every exit path, including
    # the ones where the bounded check already cleaned itself up.
    if [ -n "$ENGINE_TMP" ]; then
        rm -rf "$ENGINE_TMP" 2>/dev/null || true
        ENGINE_TMP=
    fi
    if [ -n "$CHECK_CLEANED" ]; then
        return 0
    fi
    CHECK_CLEANED=1
    if [ -n "$CHECK_WATCHER" ]; then
        # The watchdog stops itself when it is asked to: its own handler ends
        # the sleep it is in. A watchdog that does not answer is stopped, so a
        # check never outlives the installer.
        kill -TERM "$CHECK_WATCHER" 2>/dev/null || true
        if ! wait "$CHECK_WATCHER" 2>/dev/null; then
            kill -KILL "$CHECK_WATCHER" 2>/dev/null || true
            wait "$CHECK_WATCHER" 2>/dev/null || true
        fi
        CHECK_WATCHER=
    fi
    if [ -n "$CHECK_GROUP" ] || [ -n "$CHECK_CHILD" ]; then
        stop_check KILL
        if [ -n "$CHECK_CHILD" ]; then
            wait "$CHECK_CHILD" 2>/dev/null || true
        fi
        CHECK_GROUP=
        CHECK_CHILD=
    fi
    if [ -n "$CHECK_DIR" ]; then
        # The check may have changed the permissions of its own directory: they
        # are given back before the directory is removed, so a check that left no
        # usable record of itself never leaves its working area behind either.
        chmod -R u+rwX "$CHECK_DIR" 2>/dev/null || true
        rm -rf "$CHECK_DIR" 2>/dev/null || true
        CHECK_DIR=
    fi
    return 0
}

check_interrupted() {
    cleanup_check
    exit "$1"
}

# Run a command under a hard time bound. ``timeout`` from GNU coreutils is not
# required and is not used: the command runs in the background and a watchdog
# ends it once the bound elapsed. The installer times the check itself and takes
# the verdict from that measurement: a check whose measured time reached the
# bound is a timeout, so neither the order of the command's own exit and the
# bound, nor a record the command may have prevented, can turn a step that
# overran into a success. A check that answered inside the bound keeps its own
# status, a nonzero one included. The moment the bound elapses the watchdog ends
# the whole check with a stop the command cannot refuse, so the check is over at
# its bound and not a grace period after it, and what the command left running is
# stopped on every path. Nothing the function starts survives it.
# CHECK_STATUS is 124 when the bound elapsed.
#
# The checked command leads a process group of its own (see ``start_check``), so
# the group is what the cleanup signals, on the success path as much as on the
# limit path. Its three standard descriptors are redirected, so the group has no
# terminal to hold it and cannot stop on a terminal access.
bounded_run() {
    limit=$1
    shift
    CHECK_STATUS=0
    CHECK_OUTPUT=
    CHECK_CLEANED=
    CHECK_CHILD=
    CHECK_GROUP=
    if ! create_check_dir; then
        return 1
    fi
    out=$CHECK_DIR/output
    timed_out=$CHECK_DIR/timed-out
    saved_umask=$(umask)
    umask 077
    if ! : > "$out"; then
        umask "$saved_umask"
        cleanup_check
        return 1
    fi
    started=$(now_millis)
    start_check "$out" "$@"
    umask "$saved_umask"
    child=$CHECK_CHILD
    (
        exec > /dev/null 2>&1 < /dev/null
        sleeper=
        trap 'kill "$sleeper" 2>/dev/null || true; exit 0' TERM
        elapsed=0
        while [ "$elapsed" -lt "$limit" ]; do
            sleep 1 &
            sleeper=$!
            wait "$sleeper" 2>/dev/null || true
            sleeper=
            elapsed=$((elapsed + 1))
            if ! kill -0 "$child" 2>/dev/null; then
                exit 0
            fi
        done
        # The bound elapsed: record it where it can be written, then end the
        # check with a stop the command cannot refuse. The record only speaks for
        # a host whose clock cannot time the step; it is never the verdict and
        # never a condition of that stop.
        : > "$timed_out" 2>/dev/null || true
        stop_check KILL
    ) &
    CHECK_WATCHER=$!
    wait "$child" || CHECK_STATUS=$?
    # The command is over: how long it took is read before anything else is done,
    # so stopping what it left behind is never part of the measurement.
    ended=$(now_millis)
    measured=$((ended - started))
    if [ "$measured" -ge "$((limit * 1000))" ]; then
        # The installer's own measurement is the verdict: a step that outlived
        # its bound fails here, whatever the ordering of its own exit and the
        # bound, and a step that stayed inside it keeps its own status below.
        CHECK_STATUS=124
    elif [ "$started" = "0" ] || [ "$ended" = "0" ]; then
        # A host with no usable clock cannot time the step at all, so an overrun
        # the watchdog saw is then the only evidence there is.
        if [ -e "$timed_out" ]; then
            CHECK_STATUS=124
        fi
    fi
    CHECK_OUTPUT=$(cat "$out") || CHECK_OUTPUT=
    # The check is released here, before any state the release reads is cleared:
    # a check that answered leaves nothing behind, exactly like one that reached
    # its bound.
    cleanup_check
    return 0
}

report_path() {
    printf '%s\n' "$1" | sed -n 's/^forgel-fresh-path=//p' | tail -n 1
}

report_resolved() {
    printf '%s\n' "$1" | sed -n 's/^forgel-fresh-resolved=//p' | tail -n 1
}

# The defined failure report: the change the installer made, where the client
# was placed, what the fresh session resolved and what the owner can do next.
# Reaching the bound is reported as a shell that did not answer; a shell that
# answered inside the bound is reported with its own status, which is never
# the same message, so the two cannot be confused.
verification_failure() {
    shell=$1
    profile=$2
    fresh_path=$3
    resolved=$4
    status=$5
    limit=$6
    echo "install.sh: the fresh login shell did not put forgel-code on PATH" >&2
    case $status in
        0) ;;
        124) echo "install.sh: the fresh login shell did not answer; the check was stopped after ${limit}s and a stopped check is a failure" >&2 ;;
        start) echo "install.sh: the fresh login shell could not be started" >&2 ;;
        *) echo "install.sh: the fresh login shell exited with status $status" >&2 ;;
    esac
    echo "install.sh: configuration change: the PATH block below was added to $profile" >&2
    echo "install.sh: login shell: $shell" >&2
    echo "install.sh: profile file: $profile" >&2
    echo "install.sh: the client was placed in: ${TARGET_ENV:-$PREFIX}" >&2
    echo "install.sh: launcher: $LAUNCHER" >&2
    echo "install.sh: PATH block written:" >&2
    print_block >&2
    if [ -n "$resolved" ]; then
        echo "install.sh: the fresh login shell resolved forgel-code to: $resolved" >&2
    else
        echo "install.sh: the fresh login shell did not find forgel-code on its PATH" >&2
    fi
    echo "install.sh: PATH in the fresh shell: ${fresh_path:-<empty>}" >&2
    echo "install.sh: forgel-code resolves to: ${resolved:-<not found>}" >&2
    echo "install.sh: next step: check that $shell reads $profile when it starts a login session, then open a new terminal and run 'forgel-code'; if it still does not resolve, run 'install.sh --uninstall' and install again." >&2
    return 0
}

# Verify the block in a freshly started login interactive shell. The installer
# waits for that shell to answer and takes the verdict from that answer: the
# check passes only when the shell finished inside the bound, ended with its own
# success and resolved ``forgel-code`` to the launcher just written, character
# for character. Everything else fails and says which of those happened, and a
# shell that reached the bound is always one of them.
verify_profile() {
    shell=$1
    profile=$2
    limit=$(verify_limit)
    report=
    resolved=
    fresh_path=
    status=start
    if [ -n "$shell" ] && [ -x "$shell" ]; then
        if bounded_run "$limit" env -i HOME="$HOME_DIR" SHELL="$shell" TERM=dumb PATH="$CHECK_PATH" "$shell" -l -i -c "$CHECK_COMMAND"; then
            status=$CHECK_STATUS
            report=$CHECK_OUTPUT
            fresh_path=$(report_path "$report")
            resolved=$(report_resolved "$report")
        fi
    fi
    if [ "$status" = "0" ] && [ -n "$resolved" ] && [ "$resolved" = "$LAUNCHER" ]; then
        VERIFIED_PATH=$resolved
        return 0
    fi
    verification_failure "$shell" "$profile" "$fresh_path" "$resolved" "$status" "$limit"
    return 1
}

# Report a failure of the dependency environment part of the run: the step that
# failed, its cause and the action the owner can take next. A run that ends
# here prints no installed version and leaves a previously working installation
# as it was.
environment_failure() {
    echo "install.sh: failed step: $1" >&2
    echo "install.sh: cause: $2" >&2
    echo "install.sh: what you can do: $3" >&2
    return 1
}

# The one failure report of the SDK part of the run: what happened, the version
# requirement the client declares, the version found or offered, the SDK source
# and the next action. A run that ends here prints no installed version and
# leaves a previously working installation as it was.
sdk_failure() {
    echo "install.sh: failed step: install the Forgel Code SDK into the installation's dependency environment" >&2
    echo "install.sh: $1" >&2
    echo "install.sh: required SDK version: ${SDK_REQUIREMENT:-not declared by the client}" >&2
    echo "install.sh: available SDK version: ${SDK_AVAILABLE:-none obtained}" >&2
    echo "install.sh: SDK source: $SDK_SOURCE" >&2
    echo "install.sh: what you can do: $2" >&2
    return 1
}

# A private working area for this run: the client package is built there and
# what the installation held before is kept there, so nothing outside it is
# changed until the new installation was checked.
create_install_stage() {
    parent=${TMPDIR:-/tmp}
    if [ -z "$parent" ] || [ ! -d "$parent" ]; then
        parent=/tmp
    fi
    candidate=$parent/forgel-code-stage.$(random_token)
    if ! (umask 077 && mkdir -m 700 "$candidate" 2>/dev/null); then
        environment_failure "create a private directory to prepare the installation in" "cannot create a directory under $parent" "check that $parent is writable, then run install.sh again"
        return 1
    fi
    STAGE=$candidate
    BACKUP_DIR=$STAGE/previous
    if ! mkdir -p "$BACKUP_DIR" 2>/dev/null; then
        environment_failure "create a private directory to prepare the installation in" "cannot create $BACKUP_DIR" "check the free space under $parent, then run install.sh again"
        return 1
    fi
    return 0
}

# Build the client package from the source into the private working area. A
# package that cannot be built changes nothing outside that area.
stage_client() {
    # pip reports into the private area: a run that fails must report no
    # installed version, and a package staged there is not installed yet.
    if ! "$PYTHON" -m pip install --target "$STAGE/site" --upgrade --no-cache-dir --no-build-isolation --no-compile --no-deps --disable-pip-version-check --no-warn-script-location "$SOURCE" >"$STAGE/pip.log" 2>&1; then
        cause=$(tail -n 1 "$STAGE/pip.log" 2>/dev/null) || cause=
        environment_failure "install Forgel Code into the installation's dependency environment" "the client package could not be prepared from $SOURCE: ${cause:-pip reported no cause}" "check that $SOURCE is readable and that $PYTHON runs pip, then run install.sh again"
        return 1
    fi
    return 0
}

# The version report of the prepared client, run from the private area.
staged_version_report() {
    ( cd "$STAGE" && PYTHONPATH="$STAGE/site:$STAGE/sdk-site" "$PYTHON" -s -m forgel_code --version )
}

# The minimum supported engine version, exactly as the prepared client declares
# it: the declaration is the single source, so the installation and the client
# can never disagree about it.
staged_minimum_engine() {
    ( cd "$STAGE" && PYTHONPATH="$STAGE/site:$STAGE/sdk-site" "$PYTHON" -s -c 'import forgel_code; print(forgel_code.MIN_ENGINE_VERSION)' )
}

# The SDK version requirement the prepared client declares, read from the
# metadata of the staged client.
prepared_sdk_requirement() {
    "$PYTHON" -c "$SDK_REQUIREMENT_HELPER" "$STAGE/site"
}

# The source the SDK is obtained from. A local copy is used as it is; a remote
# source is read as the release it publishes, never its default branch, into
# the private working area. The requirement the owner can satisfy is enforced
# afterwards against the prepared SDK.
resolve_sdk_source() {
    case $SDK_SOURCE in
        '')
            sdk_failure "no SDK source is configured" "set FORGEL_SDK_SOURCE to a local SDK copy or to an SDK repository source, then run install.sh again"
            return 1
            ;;
    esac
    expanded=$SDK_SOURCE
    case $expanded in
        '~'/*) expanded=$HOME_DIR/${expanded#\~/} ;;
    esac
    if [ -d "$expanded" ] || [ -f "$expanded" ]; then
        SDK_SOURCE_PATH=$expanded
        return 0
    fi
    case $SDK_SOURCE in
        http://*|https://*) ;;
        *)
            sdk_failure "the SDK source $SDK_SOURCE is neither a local copy nor a remote source" "point FORGEL_SDK_SOURCE at a local SDK copy or at an SDK repository source, then run install.sh again"
            return 1
            ;;
    esac
    mkdir -p "$STAGE/sdk-fetch" 2>/dev/null || {
        sdk_failure "cannot create a directory to obtain the SDK in" "check the free space under ${TMPDIR:-/tmp}, then run install.sh again"
        return 1
    }
    if ! SDK_SOURCE_PATH=$("$PYTHON" -c "$SDK_FETCH_HELPER" "$SDK_SOURCE" "$STAGE/sdk-fetch" 2>"$STAGE/sdk-fetch.err"); then
        SDK_SOURCE_PATH=
        cause=$(cat "$STAGE/sdk-fetch.err" 2>/dev/null) || cause=
        sdk_failure "cannot obtain the SDK from $SDK_SOURCE: ${cause:-the SDK source supplies no SDK source}" "point FORGEL_SDK_SOURCE at a local SDK copy that satisfies $SDK_REQUIREMENT, or at a source that publishes a satisfying SDK release, then run install.sh again"
        return 1
    fi
    return 0
}

# Prepare the SDK in the private working area from the resolved source,
# installing nothing into the machine and reaching no package index.
stage_sdk() {
    if ! "$PYTHON" -m pip install --target "$STAGE/sdk-site" --upgrade --no-cache-dir --no-build-isolation --no-compile --no-deps --no-index --disable-pip-version-check --no-warn-script-location "$SDK_SOURCE_PATH" >"$STAGE/sdk-pip.log" 2>&1; then
        cause=$(tail -n 1 "$STAGE/sdk-pip.log" 2>/dev/null) || cause=
        sdk_failure "the SDK package could not be prepared from $SDK_SOURCE_PATH: ${cause:-pip reported no cause}" "check that $SDK_SOURCE_PATH is a readable released SDK copy that satisfies $SDK_REQUIREMENT, then run install.sh again"
        return 1
    fi
    return 0
}

# The version of the SDK prepared in the private area.
staged_sdk_version() {
    "$PYTHON" -c "$SDK_VERSION_HELPER" "$STAGE/sdk-site"
}

# Prepare the SDK the client requires: resolve its source, stage it privately,
# read its version and check that it satisfies the requirement the prepared
# client declares. Nothing on the machine is touched yet, so an unsatisfying or
# unobtainable SDK leaves a previously working installation as it was.
prepare_sdk() {
    if ! resolve_sdk_source; then
        return 1
    fi
    if ! stage_sdk; then
        return 1
    fi
    if ! SDK_AVAILABLE=$(staged_sdk_version) || [ -z "$SDK_AVAILABLE" ]; then
        SDK_AVAILABLE=
        sdk_failure "the prepared SDK declares no version" "point FORGEL_SDK_SOURCE at a released SDK copy that carries its version, then run install.sh again"
        return 1
    fi
    SDK_VERSION=$SDK_AVAILABLE
    specifier=$(printf '%s\n' "$SDK_REQUIREMENT" | sed 's/^[A-Za-z0-9._-]*//; s/^[[:space:]]*//')
    if ! version_compare satisfies "$specifier" "$SDK_VERSION"; then
        sdk_failure "the available SDK version $SDK_VERSION does not satisfy the client's requirement $SDK_REQUIREMENT" "install a released SDK that satisfies $SDK_REQUIREMENT from $SDK_SOURCE, point FORGEL_SDK_SOURCE at a local SDK copy that satisfies it, then run install.sh again"
        return 1
    fi
    if ! ( cd "$STAGE" && PYTHONPATH="$STAGE/site:$STAGE/sdk-site" "$PYTHON" -s -c 'import sdk' ) >"$STAGE/sdk-check.log" 2>&1; then
        cause=$(tail -n 1 "$STAGE/sdk-check.log" 2>/dev/null) || cause=
        sdk_failure "the prepared SDK does not import: ${cause:-no output}" "point FORGEL_SDK_SOURCE at a complete released SDK copy that satisfies $SDK_REQUIREMENT, then run install.sh again"
        return 1
    fi
    return 0
}

# The package location of an installation-owned dependency environment.
environment_packages() {
    "$1/bin/python" -I -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])' 2>/dev/null
}

# The names a site-packages directory holds for the client.
has_client_files() {
    directory=$1
    if [ -z "$directory" ] || [ ! -d "$directory" ]; then
        return 1
    fi
    for entry in "$directory"/forgel_code "$directory"/forgel_code-*.dist-info; do
        if [ -e "$entry" ]; then
            return 0
        fi
    done
    return 1
}

# Copy the client files of ``source`` into ``destination``, and nothing else.
copy_client_files() {
    source_directory=$1
    destination=$2
    if [ -z "$source_directory" ] || [ ! -d "$source_directory" ]; then
        return 0
    fi
    if ! mkdir -p "$destination" 2>/dev/null; then
        return 1
    fi
    for entry in "$source_directory"/forgel_code "$source_directory"/forgel_code-*.dist-info; do
        if [ ! -e "$entry" ]; then
            continue
        fi
        rm -rf "$destination/${entry##*/}" 2>/dev/null || return 1
        if ! cp -Rp "$entry" "$destination/${entry##*/}"; then
            return 1
        fi
    done
    return 0
}

# Save the client files an environment holds now, so a failure puts them back.
save_client_files() {
    env=$1
    destination=$2
    rm -rf "$destination"
    if ! mkdir -p "$destination" 2>/dev/null; then
        return 1
    fi
    site=$(environment_packages "$env") || site=
    copy_client_files "$site" "$destination"
}

# Take the client back out of an environment. Nothing else in the environment
# is touched: the engine and its dependencies stay.
remove_client_files() {
    env=$1
    site=$(environment_packages "$env") || return 1
    if [ -z "$site" ] || [ ! -d "$site" ]; then
        return 0
    fi
    for entry in "$site"/forgel_code "$site"/forgel_code-*.dist-info; do
        if [ ! -e "$entry" ]; then
            continue
        fi
        if ! rm -rf "$entry"; then
            return 1
        fi
    done
    return 0
}

# Put the saved client files back into an environment.
restore_client_files() {
    env=$1
    saved=$2
    if ! has_client_files "$saved"; then
        return 0
    fi
    site=$(environment_packages "$env") || return 1
    if [ -z "$site" ]; then
        return 1
    fi
    copy_client_files "$saved" "$site"
}

# The names a site-packages directory holds for the SDK.
has_sdk_files() {
    directory=$1
    if [ -z "$directory" ] || [ ! -d "$directory" ]; then
        return 1
    fi
    for entry in "$directory"/sdk "$directory"/sdk-*.dist-info; do
        if [ -e "$entry" ]; then
            return 0
        fi
    done
    return 1
}

# Copy the SDK files of ``source`` into ``destination``, and nothing else.
copy_sdk_files() {
    source_directory=$1
    destination=$2
    if [ -z "$source_directory" ] || [ ! -d "$source_directory" ]; then
        return 0
    fi
    if ! mkdir -p "$destination" 2>/dev/null; then
        return 1
    fi
    for entry in "$source_directory"/sdk "$source_directory"/sdk-*.dist-info; do
        if [ ! -e "$entry" ]; then
            continue
        fi
        rm -rf "$destination/${entry##*/}" 2>/dev/null || return 1
        if ! cp -Rp "$entry" "$destination/${entry##*/}"; then
            return 1
        fi
    done
    return 0
}

# Save the SDK files an environment holds now, so a failure puts them back.
save_sdk_files() {
    env=$1
    destination=$2
    rm -rf "$destination"
    if ! mkdir -p "$destination" 2>/dev/null; then
        return 1
    fi
    site=$(environment_packages "$env") || site=
    copy_sdk_files "$site" "$destination"
}

# Take the SDK back out of an environment without touching anything else.
remove_sdk_files() {
    env=$1
    site=$(environment_packages "$env") || return 1
    if [ -z "$site" ] || [ ! -d "$site" ]; then
        return 0
    fi
    for entry in "$site"/sdk "$site"/sdk-*.dist-info; do
        if [ ! -e "$entry" ]; then
            continue
        fi
        if ! rm -rf "$entry"; then
            return 1
        fi
    done
    return 0
}

# Put the saved SDK files back into an environment.
restore_sdk_files() {
    env=$1
    saved=$2
    if ! has_sdk_files "$saved"; then
        return 0
    fi
    site=$(environment_packages "$env") || return 1
    if [ -z "$site" ]; then
        return 1
    fi
    copy_sdk_files "$saved" "$site"
}

# Put the prepared SDK into an environment and check that it imports and
# reports the prepared version from that environment alone.
publish_sdk() {
    env=$1
    site=$(environment_packages "$env") || site=
    if [ -z "$site" ]; then
        environment_failure "place the Forgel Code SDK into the installation's dependency environment" "the dependency environment at $env cannot report its package location" "check that the environment at $env is intact, then run install.sh again"
        return 1
    fi
    if ! mkdir -p "$site" 2>/dev/null; then
        environment_failure "place the Forgel Code SDK into the installation's dependency environment" "cannot write into $site" "check that you own $env and that it is writable, then run install.sh again"
        return 1
    fi
    PUBLISHED_TARGET=$env
    if ! remove_sdk_files "$env"; then
        environment_failure "place the Forgel Code SDK into the installation's dependency environment" "cannot replace the SDK files in $site" "check that you own $site and that it is writable, then run install.sh again"
        return 1
    fi
    for entry in "$STAGE/sdk-site"/*; do
        if [ ! -e "$entry" ]; then
            continue
        fi
        name=${entry##*/}
        if [ "$name" = "bin" ]; then
            continue
        fi
        if ! cp -Rp "$entry" "$site/$name"; then
            environment_failure "place the Forgel Code SDK into the installation's dependency environment" "cannot copy $name into $site" "check the free space and your permissions on $site, then run install.sh again"
            return 1
        fi
    done
    if ! report=$( "$env/bin/python" -I -c 'import sdk; import importlib.metadata; print(importlib.metadata.version("sdk"))' 2>"$STAGE/sdk-publish.err" ); then
        cause=$(tail -n 1 "$STAGE/sdk-publish.err" 2>/dev/null) || cause=
        environment_failure "check the SDK inside the installation's dependency environment" "the SDK placed in $env does not import: ${cause:-no output}" "run install.sh again; if it repeats, report the failure"
        return 1
    fi
    if [ "$(printf '%s\n' "$report" | head -n 1)" != "$SDK_VERSION" ]; then
        environment_failure "check the SDK inside the installation's dependency environment" "the SDK placed in $env reports a version other than $SDK_VERSION" "run install.sh again; if it repeats, report the failure"
        return 1
    fi
    return 0
}

# Put the staged client into an environment and check that it runs from there,
# isolated from every runtime and package collection outside the environment.
publish_client() {
    env=$1
    site=$(environment_packages "$env") || site=
    if [ -z "$site" ]; then
        environment_failure "place Forgel Code into the installation's dependency environment" "the dependency environment at $env cannot report its package location" "check that the environment at $env is intact, then run install.sh again"
        return 1
    fi
    if ! mkdir -p "$site" 2>/dev/null; then
        environment_failure "place Forgel Code into the installation's dependency environment" "cannot write into $site" "check that you own $env and that it is writable, then run install.sh again"
        return 1
    fi
    # From here on the environment is changed, so a failure restores it.
    PUBLISHED_TARGET=$env
    if ! remove_client_files "$env"; then
        environment_failure "place Forgel Code into the installation's dependency environment" "cannot replace the client files in $site" "check that you own $site and that it is writable, then run install.sh again"
        return 1
    fi
    for entry in "$STAGE/site"/*; do
        if [ ! -e "$entry" ]; then
            continue
        fi
        name=${entry##*/}
        if [ "$name" = "bin" ]; then
            continue
        fi
        if ! cp -Rp "$entry" "$site/$name"; then
            environment_failure "place Forgel Code into the installation's dependency environment" "cannot copy $name into $site" "check the free space and your permissions on $site, then run install.sh again"
            return 1
        fi
    done
    if ! report=$( ( cd "$STAGE" && "$env/bin/python" -I -m forgel_code --version ) 2>"$STAGE/publish.err" ); then
        cause=$(tail -n 1 "$STAGE/publish.err" 2>/dev/null) || cause=
        environment_failure "check Forgel Code inside the installation's dependency environment" "the client placed in $env does not run: ${cause:-no output}" "run install.sh again; if it repeats, report the failure"
        return 1
    fi
    if [ "$(printf '%s\n' "$report" | head -n 1)" != "$CLIENT_VERSION_LINE" ]; then
        environment_failure "check Forgel Code inside the installation's dependency environment" "the client placed in $env reported a version other than the source declares" "run install.sh again; if it repeats, report the failure"
        return 1
    fi
    return 0
}

# Create the client's own dedicated dependency environment.
create_client_environment() {
    env=$1
    parent=${env%/*}
    if [ -n "$parent" ] && ! mkdir -p "$parent" 2>/dev/null; then
        environment_failure "create the installation's dependency environment" "cannot create $parent" "check that you own $parent and that it is writable, then run install.sh again"
        return 1
    fi
    if ! "$PYTHON" -m venv --copies --without-pip "$env" >"$STAGE/environment.err" 2>&1; then
        cause=$(tail -n 1 "$STAGE/environment.err" 2>/dev/null) || cause=
        environment_failure "create the installation's dependency environment" "the dependency environment at $env could not be created: ${cause:-no cause reported}" "check that $PYTHON can create a virtual environment and that $parent is writable, then run install.sh again"
        return 1
    fi
    if [ ! -x "$env/bin/python" ]; then
        rm -rf "$env" 2>/dev/null || true
        environment_failure "create the installation's dependency environment" "the dependency environment at $env has no runnable interpreter" "check that $PYTHON can create a virtual environment, then run install.sh again"
        return 1
    fi
    CREATED_ENV=$env
    return 0
}

# Remember the client the machine holds before the engine part of the run
# changes anything, so a failure after the engine replaced its environment still
# leaves the previous client working.
save_previous_client() {
    if [ -x "$SHARED_ENV/bin/python" ]; then
        save_client_files "$SHARED_ENV" "$BACKUP_DIR/previous-shared" || true
        save_sdk_files "$SHARED_ENV" "$BACKUP_DIR/previous-shared-sdk" || true
    fi
    if [ -x "$PREFIX/venv/bin/python" ]; then
        save_client_files "$PREFIX/venv" "$BACKUP_DIR/previous-prefix" || true
        save_sdk_files "$PREFIX/venv" "$BACKUP_DIR/previous-prefix-sdk" || true
    fi
    return 0
}

# The dependency environment the installed client runs from: the one the engine
# installation created when the client is installed together with the engine,
# and the client's own when it is installed alone or the engine installation
# has no environment.
choose_environment() {
    if [ "$CLIENT_ONLY" = "1" ]; then
        TARGET_ENV=$PREFIX/venv
    elif [ -x "$SHARED_ENV/bin/python" ]; then
        TARGET_ENV=$SHARED_ENV
    else
        TARGET_ENV=$PREFIX/venv
    fi
    if [ "$TARGET_ENV" != "$PREFIX/venv" ] || [ -x "$PREFIX/venv/bin/python" ]; then
        return 0
    fi
    if [ -e "$PREFIX/venv" ]; then
        if ! rm -rf "$PREFIX/venv" 2>/dev/null; then
            environment_failure "create the installation's dependency environment" "cannot replace the incomplete environment at $PREFIX/venv" "remove $PREFIX/venv and run install.sh again"
            return 1
        fi
    fi
    create_client_environment "$PREFIX/venv"
}

write_launcher() {
    env=$1
    if ! mkdir -p "$BIN_DIR" 2>/dev/null; then
        return 1
    fi
    temporary=$BIN_DIR/.forgel-code.$$
    {
        printf '%s\n' '#!/bin/sh'
        printf '%s\n' '# Forgel Code launcher written by install.sh; do not edit.'
        printf 'exec "%s/bin/python" -I -m forgel_code "$@"\n' "$env"
    } > "$temporary" || { rm -f "$temporary"; return 1; }
    chmod 755 "$temporary" || { rm -f "$temporary"; return 1; }
    mv -f "$temporary" "$LAUNCHER" || { rm -f "$temporary"; return 1; }
    return 0
}

# Put a failed installation back the way it was: the previous launcher, the
# previous client files in the environment and no environment this run created
# stays selected.
rollback_client() {
    if [ "$LAUNCHER_WRITTEN" = "1" ]; then
        if [ -f "$BACKUP_DIR/launcher" ]; then
            cp -p "$BACKUP_DIR/launcher" "$LAUNCHER" 2>/dev/null || true
        else
            rm -f "$LAUNCHER" 2>/dev/null || true
        fi
        LAUNCHER_WRITTEN=
    fi
    if [ -n "$PUBLISHED_TARGET" ]; then
        remove_client_files "$PUBLISHED_TARGET" 2>/dev/null || true
        restore_client_files "$PUBLISHED_TARGET" "$BACKUP_DIR/target-site" 2>/dev/null || true
        remove_sdk_files "$PUBLISHED_TARGET" 2>/dev/null || true
        restore_sdk_files "$PUBLISHED_TARGET" "$BACKUP_DIR/target-sdk-site" 2>/dev/null || true
        PUBLISHED_TARGET=
    fi
    if [ -n "$CREATED_ENV" ]; then
        rm -rf "$CREATED_ENV" 2>/dev/null || true
        rmdir "${CREATED_ENV%/*}" 2>/dev/null || true
        CREATED_ENV=
    fi
    return 0
}

# Drop what the installation no longer selects: the client-owned environment
# when the client now runs from the engine's environment, and any copy an
# earlier installation left directly in the prefix, so no older copy stays
# behind to compete with the installed one.
finalize_client() {
    if [ "$TARGET_ENV" != "$PREFIX/venv" ] && [ -x "$PREFIX/venv/bin/python" ]; then
        site=$(environment_packages "$PREFIX/venv") || site=
        if has_client_files "$site"; then
            rm -rf "$PREFIX/venv" 2>/dev/null || true
        fi
    fi
    for legacy in "$PREFIX/forgel_code" "$PREFIX"/forgel_code-*.dist-info "$PREFIX/bin/forgel-code"; do
        if [ -e "$legacy" ]; then
            rm -rf "$legacy" 2>/dev/null || true
        fi
    done
    if [ -d "$PREFIX" ]; then
        rmdir "$PREFIX/bin" 2>/dev/null || true
        rmdir "$PREFIX" 2>/dev/null || true
    fi
    return 0
}

add_path() {
    if no_profile_edit; then
        echo "Leaving the shell profile untouched."
        echo "Add this line to your shell profile:"
        printf 'export PATH="%s:$PATH"\n' "$BIN_DIR"
        return 0
    fi
    DETECTED_SHELL=$(detect_login_shell)
    profile=$(profile_path)
    if ! add_profile_block "$profile"; then
        return 1
    fi
    case $(shell_family "$DETECTED_SHELL") in
        posix)
            echo "install.sh: warning: $DETECTED_SHELL is neither zsh nor bash; the PATH block is in $profile" >&2
            ;;
    esac
    if ! verify_profile "$DETECTED_SHELL" "$profile"; then
        return 1
    fi
    echo "Login shell: $DETECTED_SHELL"
    echo "PATH block written to $profile"
    echo "Fresh login shell check: command -v forgel-code -> $VERIFIED_PATH"
    echo "Open a new terminal to pick the change up."
    return 0
}

# Prepare the client in a private area: choose the runtime interpreter, resolve
# the source, build the client package there and read what the prepared client
# declares. The installation on the machine is not touched yet.
prepare_client() {
    if ! PYTHON=$(detect_python); then
        environment_failure "choose the runtime interpreter for the installation's dependency environment" "no Python 3 interpreter was found on PATH" "install Python 3.9 or newer, or set FORGEL_CODE_PYTHON to one, then run install.sh again"
        return 1
    fi
    if ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
        environment_failure "choose the runtime interpreter for the installation's dependency environment" "$PYTHON is older than Python 3.9 or cannot run" "install Python 3.9 or newer, or set FORGEL_CODE_PYTHON to one, then run install.sh again"
        return 1
    fi
    if ! "$PYTHON" -c 'import pip' >/dev/null 2>&1; then
        environment_failure "install Forgel Code into the installation's dependency environment" "$PYTHON has no pip module" "install pip for $PYTHON, or set FORGEL_CODE_PYTHON to an interpreter that has it, then run install.sh again"
        return 1
    fi
    if ! SOURCE=$(resolve_source); then
        return 1
    fi
    echo "Installing Forgel Code from $SOURCE"
    if ! create_install_stage; then
        return 1
    fi
    if ! stage_client; then
        return 1
    fi
    if ! SDK_REQUIREMENT=$(prepared_sdk_requirement) || [ -z "$SDK_REQUIREMENT" ]; then
        SDK_REQUIREMENT=
        sdk_failure "the prepared Forgel Code client declares no SDK version requirement" "install Forgel Code from a source that declares its SDK requirement, then run install.sh again"
        return 1
    fi
    if ! prepare_sdk; then
        return 1
    fi
    if ! report=$(staged_version_report 2>"$STAGE/verify.err"); then
        cause=$(tail -n 1 "$STAGE/verify.err" 2>/dev/null) || cause=
        environment_failure "check the prepared Forgel Code client" "the prepared client does not run: ${cause:-no output}" "check that $SOURCE is readable and that $PYTHON runs it, then run install.sh again"
        return 1
    fi
    CLIENT_VERSION_LINE=$(printf '%s\n' "$report" | head -n 1)
    case $CLIENT_VERSION_LINE in
        'forgel-code '*) ;;
        *)
            environment_failure "check the prepared Forgel Code client" "the prepared client reported no version: ${CLIENT_VERSION_LINE:-no output}" "check the client source at $SOURCE, then run install.sh again"
            return 1
            ;;
    esac
    if ! MIN_ENGINE=$(staged_minimum_engine 2>"$STAGE/verify.err") || [ -z "$MIN_ENGINE" ]; then
        MIN_ENGINE=
        environment_failure "read the minimum supported engine version from the prepared client" "the prepared client declares no minimum supported engine version" "install Forgel Code from a source that declares it, then run install.sh again"
        return 1
    fi
    return 0
}

# Place the prepared client into the dependency environment the installation
# owns and write the launcher that runs from it. A failure restores what the
# installation held before and selects nothing new.
install_into_environment() {
    if ! choose_environment; then
        return 1
    fi
    if ! save_client_files "$TARGET_ENV" "$BACKUP_DIR/target-site"; then
        environment_failure "place Forgel Code into the installation's dependency environment" "cannot read the previous client files in $TARGET_ENV" "check that you own $TARGET_ENV, then run install.sh again"
        return 1
    fi
    if ! save_sdk_files "$TARGET_ENV" "$BACKUP_DIR/target-sdk-site"; then
        environment_failure "place the Forgel Code SDK into the installation's dependency environment" "cannot read the previous SDK files in $TARGET_ENV" "check that you own $TARGET_ENV, then run install.sh again"
        return 1
    fi
    # The engine part may have replaced the environment the client shared with a
    # fresh one: the client and SDK it held before are the state a failure
    # returns to.
    if [ "$TARGET_ENV" = "$SHARED_ENV" ] && ! has_client_files "$BACKUP_DIR/target-site" && has_client_files "$BACKUP_DIR/previous-shared"; then
        copy_client_files "$BACKUP_DIR/previous-shared" "$BACKUP_DIR/target-site" || true
    fi
    if [ "$TARGET_ENV" = "$SHARED_ENV" ] && ! has_sdk_files "$BACKUP_DIR/target-sdk-site" && has_sdk_files "$BACKUP_DIR/previous-shared-sdk"; then
        copy_sdk_files "$BACKUP_DIR/previous-shared-sdk" "$BACKUP_DIR/target-sdk-site" || true
    fi
    if ! publish_sdk "$TARGET_ENV"; then
        rollback_client
        return 1
    fi
    if ! publish_client "$TARGET_ENV"; then
        rollback_client
        return 1
    fi
    if [ -f "$LAUNCHER" ]; then
        if ! cp -p "$LAUNCHER" "$BACKUP_DIR/launcher" 2>/dev/null; then
            environment_failure "place the forgel-code command" "cannot save the existing $LAUNCHER" "check that you own $LAUNCHER, then run install.sh again"
            rollback_client
            return 1
        fi
    fi
    if ! write_launcher "$TARGET_ENV"; then
        environment_failure "place the forgel-code command" "cannot write $LAUNCHER" "check that you own ${LAUNCHER%/*} and that it is writable, then run install.sh again"
        rollback_client
        return 1
    fi
    LAUNCHER_WRITTEN=1
    if ! report=$( ( cd "$STAGE" && "$LAUNCHER" --version ) 2>"$STAGE/launcher.err" ); then
        cause=$(tail -n 1 "$STAGE/launcher.err" 2>/dev/null) || cause=
        environment_failure "check the installed forgel-code command" "the installed command does not run: ${cause:-no output}" "run install.sh again; if it repeats, report the failure"
        rollback_client
        return 1
    fi
    if [ "$(printf '%s\n' "$report" | head -n 1)" != "$CLIENT_VERSION_LINE" ]; then
        environment_failure "check the installed forgel-code command" "the installed command reported a version other than the source declares" "run install.sh again; if it repeats, report the failure"
        rollback_client
        return 1
    fi
    SDK_REPORT="SDK: sdk $SDK_VERSION placed in $TARGET_ENV"
    echo "Dependency environment: $TARGET_ENV"
    echo "Launcher placed at $LAUNCHER"
    return 0
}

# Order two versions with the project's release ordering.
version_compare() {
    "$PYTHON" -c "$VERSION_HELPER" "$1" "$2" "$3" 2>/dev/null
}

# The engine binary whose report names the version in place. It is the one the
# client itself would run: the configured path, otherwise the ``forgel`` command
# this session resolves, otherwise the entry point the engine publishes for
# sessions whose startup settings do not reach it yet (FORGEL_BIN_DIR, default
# ~/.local/bin). A run started before the engine's PATH block is active would
# otherwise mistake the engine it placed earlier for an absent one.
engine_binary() {
    if [ -n "${FORGEL_ENGINE:-}" ]; then
        printf '%s\n' "$FORGEL_ENGINE"
        return 0
    fi
    found=$(command -v forgel 2>/dev/null) || found=
    if [ -n "$found" ]; then
        printf '%s\n' "$found"
        return 0
    fi
    entry=${FORGEL_BIN_DIR:-$HOME_DIR/.local/bin}/forgel
    if [ -x "$entry" ]; then
        printf '%s\n' "$entry"
        return 0
    fi
    return 1
}

# The version the engine in place reports, or nothing when no engine can be
# asked. The engine is asked the way the client itself asks it, and the answer is
# read with the prepared client's own reader of that report, so the installation
# and the client never disagree about which answer carries the version.
engine_present_version() {
    binary=$(engine_binary) || return 1
    ( cd "$STAGE" && PYTHONPATH="$STAGE/site" "$PYTHON" -s -c '
import sys
from forgel_code.compat import reported_version
from forgel_code.engine import Engine, EngineError
try:
    payload = Engine(sys.argv[1]).run(("version",))
except EngineError:
    sys.exit(1)
version = reported_version(payload)
if version is None:
    sys.exit(1)
print(version)
' "$binary" 2>/dev/null )
}

# Obtain the engine's own installer from the configured engine source: from a
# local copy of the engine source as it is, otherwise from the released source
# tree of the release that source publishes. Nothing is installed here, no
# engine installer has to be present beforehand, and no default-branch tree is
# ever read. A source that supplies none is a failure that names that cause,
# never a missing executable.
engine_obtain_installer() {
    ENGINE_TMP=${TMPDIR:-/tmp}/forgel-code-engine.$$
    rm -rf "$ENGINE_TMP"
    if ! mkdir -p "$ENGINE_TMP" 2>/dev/null; then
        ENGINE_TMP=
        engine_failure "cannot create a directory to obtain the engine's installer in"
        return 1
    fi
    if ! ENGINE_SOURCE_DIR=$("$PYTHON" -c "$ENGINE_FETCH_HELPER" "$ENGINE_SOURCE" "$ENGINE_TMP" 2>"$ENGINE_TMP/error"); then
        ENGINE_SOURCE_DIR=
        ENGINE_INSTALLER=
        cause=$(cat "$ENGINE_TMP/error" 2>/dev/null) || cause=
        engine_failure "cannot determine the engine version that $ENGINE_SOURCE provides: ${cause:-the engine source supplies no engine installer}"
        return 1
    fi
    ENGINE_INSTALLER=$ENGINE_SOURCE_DIR/install.sh
    return 0
}

# Ask the obtained installer, installing nothing, which engine version the
# configured engine source provides. The installer's own published inputs carry
# that configuration: the source it stages from and the release it resolves.
engine_available_version() {
    answer=$(FORGEL_SOURCE=$ENGINE_SOURCE_DIR FORGEL_REF=latest sh "$ENGINE_INSTALLER" --resolve 2>/dev/null) || return 1
    version=$(printf '%s\n' "$answer" | awk 'NF { print $1; exit }')
    if [ -z "$version" ]; then
        return 1
    fi
    printf '%s\n' "$version"
}

# Install the engine version that was just reported, through the same installer
# and the same published inputs, so the version installed is the one reported.
engine_install() {
    FORGEL_SOURCE=$ENGINE_SOURCE_DIR FORGEL_REF=$ENGINE_AVAILABLE sh "$ENGINE_INSTALLER" >/dev/null
}

# The one failure report of the engine part of the run: what went wrong, the
# required minimum, what was found, and the action that supplies a satisfying
# engine.
engine_failure() {
    echo "install.sh: failed step: install the Forgel engine" >&2
    echo "install.sh: $1" >&2
    echo "install.sh: required minimum engine version: $ENGINE_MINIMUM" >&2
    if [ -n "$ENGINE_PRESENT" ]; then
        echo "install.sh: engine found: $ENGINE_PRESENT" >&2
    fi
    if [ -n "$ENGINE_AVAILABLE" ]; then
        echo "install.sh: available engine version: $ENGINE_AVAILABLE" >&2
    fi
    echo "install.sh: engine source: $ENGINE_SOURCE" >&2
    if [ -n "$ENGINE_INSTALLER" ]; then
        echo "install.sh: engine installer: $ENGINE_INSTALLER" >&2
    fi
    echo "install.sh: what you can do: install the Forgel engine $ENGINE_MINIMUM or newer from $ENGINE_SOURCE with the engine's own installer, point FORGEL_ENGINE_SOURCE at a source that provides it, or install only the client with 'install.sh --client-only'." >&2
    return 1
}

# Decide about the engine and reach a supported end state, or fail and say why.
# The engine already in place is read first, then the available version, without
# installing anything; the present engine is never touched until that decision
# is made. A present engine that already satisfies the minimum is kept whenever
# the offered version is not strictly newer: nothing that is not newer is ever
# installed over it.
install_engine() {
    ENGINE_MINIMUM=$MIN_ENGINE
    if [ -z "$ENGINE_MINIMUM" ]; then
        echo "install.sh: the prepared client declares no minimum supported engine version" >&2
        return 1
    fi
    ENGINE_PRESENT=
    if present=$(engine_present_version); then
        ENGINE_PRESENT=$present
    fi
    if ! engine_obtain_installer; then
        return 1
    fi
    if ! ENGINE_AVAILABLE=$(engine_available_version); then
        ENGINE_AVAILABLE=
        engine_failure "cannot determine the engine version that $ENGINE_SOURCE provides"
        return 1
    fi
    present_ok=0
    if [ -n "$ENGINE_PRESENT" ] && version_compare ge "$ENGINE_PRESENT" "$ENGINE_MINIMUM"; then
        present_ok=1
    fi
    if [ "$present_ok" = "1" ] && ! version_compare gt "$ENGINE_AVAILABLE" "$ENGINE_PRESENT"; then
        ENGINE_FINAL=$ENGINE_PRESENT
        ENGINE_REPORT="Engine: forgel $ENGINE_PRESENT kept; the available $ENGINE_AVAILABLE is not newer."
        return 0
    fi
    if ! version_compare ge "$ENGINE_AVAILABLE" "$ENGINE_MINIMUM"; then
        engine_failure "the available engine $ENGINE_AVAILABLE does not satisfy the client's minimum supported engine version"
        return 1
    fi
    if ! engine_install "$ENGINE_AVAILABLE"; then
        engine_failure "installing Forgel engine $ENGINE_AVAILABLE from $ENGINE_SOURCE failed"
        return 1
    fi
    ENGINE_FINAL=$ENGINE_AVAILABLE
    if [ -n "$ENGINE_PRESENT" ]; then
        ENGINE_REPORT="Engine: forgel $ENGINE_AVAILABLE replaced $ENGINE_PRESENT from $ENGINE_SOURCE."
    else
        ENGINE_REPORT="Engine: forgel $ENGINE_AVAILABLE installed from $ENGINE_SOURCE; no engine was present."
    fi
    return 0
}

# Whether two versions name the same release under the project's ordering.
versions_equal() {
    if [ "$1" = "$2" ]; then
        return 0
    fi
    if version_compare ge "$1" "$2" && version_compare ge "$2" "$1"; then
        return 0
    fi
    return 1
}

# Ask the installed engine whether its background worker is running and which
# engine copy and version it runs. The client code that asks answers from the
# dependency environment the installation created, in isolated mode.
worker_status() {
    binary=$1
    "$TARGET_ENV/bin/python" -I -c "$WORKER_STATUS_HELPER" "$binary"
}

# Ask the installed engine to end its running background worker, bounded so a
# worker that never ends cannot hold the run open. Sets WORKER_STOP_CAUSE on
# failure.
worker_stop() {
    binary=$1
    WORKER_STOP_CAUSE=
    if ! bounded_run "$WORKER_STOP_LIMIT" "$TARGET_ENV/bin/python" -I -c "$WORKER_ACTION_HELPER" "$binary" --stop; then
        WORKER_STOP_CAUSE="cannot start a bounded step to end the background worker"
        return 1
    fi
    case $CHECK_STATUS in
        0)
            return 0
            ;;
        124)
            WORKER_STOP_CAUSE="the running background worker did not end within ${WORKER_STOP_LIMIT}s"
            return 1
            ;;
        *)
            WORKER_STOP_CAUSE=$(printf '%s\n' "$CHECK_OUTPUT" | tr '\n' ' ')
            if [ -z "$WORKER_STOP_CAUSE" ]; then
                WORKER_STOP_CAUSE="the engine could not end its background worker (status $CHECK_STATUS)"
            fi
            return 1
            ;;
    esac
}

# Ask the installed engine to start its background worker from the engine copy
# now installed. Sets WORKER_START_CAUSE on failure.
worker_start() {
    binary=$1
    WORKER_START_CAUSE=
    if ! WORKER_START_OUTPUT=$("$TARGET_ENV/bin/python" -I -c "$WORKER_ACTION_HELPER" "$binary" --ensure 2>&1); then
        WORKER_START_CAUSE=$(printf '%s\n' "$WORKER_START_OUTPUT" | tr '\n' ' ')
        if [ -z "$WORKER_START_CAUSE" ]; then
            WORKER_START_CAUSE="the installed engine could not start its background worker"
        fi
        return 1
    fi
    return 0
}

# The one failure report of the background worker part of the run: the cause,
# the installed engine version and the action that can recover from it.
worker_failure() {
    echo "install.sh: failed step: replace the engine's background worker" >&2
    echo "install.sh: $1" >&2
    if [ -n "${ENGINE_FINAL:-}" ]; then
        echo "install.sh: installed engine version: $ENGINE_FINAL" >&2
    fi
    echo "install.sh: what you can do: stop the engine's background worker for your user, then run the combined installation again with install.sh; if the worker still cannot be replaced, run 'install.sh --client-only' to install only the client." >&2
    return 1
}

# Replace a background worker that was running before the run with one the
# installed engine copy starts, leaving no worker when none was running. The
# worker is identified, ended and started only through the installed engine's
# own daemon interface, so no unrelated process and no engine state is touched.
replace_worker() {
    WORKER_REPORT=
    installed=${ENGINE_FINAL:-}
    if [ -z "$installed" ]; then
        worker_failure "the installed engine version is unknown, so its background worker cannot be checked"
        return 1
    fi
    if ! binary=$(engine_binary); then
        worker_failure "the installed engine could not be found to check its background worker"
        return 1
    fi
    if ! raw=$(worker_status "$binary" 2>&1); then
        cause=$(printf '%s\n' "$raw" | tr '\n' ' ')
        worker_failure "cannot determine whether the engine's background worker is running: ${cause:-the engine did not report its background worker}"
        return 1
    fi
    state=$(printf '%s\n' "$raw" | sed -n '1p')
    case $state in
        none)
            WORKER_REPORT="Worker: no worker was running on engine $installed."
            return 0
            ;;
        running)
            old_pid=$(printf '%s\n' "$raw" | sed -n '4p')
            ;;
        *)
            worker_failure "the engine reported no usable background worker state"
            return 1
            ;;
    esac
    if ! worker_stop "$binary"; then
        worker_failure "the running background worker could not be ended: ${WORKER_STOP_CAUSE:-the engine reported no cause}"
        return 1
    fi
    if ! raw=$(worker_status "$binary" 2>&1); then
        cause=$(printf '%s\n' "$raw" | tr '\n' ' ')
        worker_failure "cannot determine whether the background worker ended: ${cause:-the engine did not report its background worker}"
        return 1
    fi
    state=$(printf '%s\n' "$raw" | sed -n '1p')
    if [ "$state" != "none" ]; then
        worker_failure "the running background worker did not end after it was asked to stop"
        return 1
    fi
    if ! worker_start "$binary"; then
        worker_failure "the installed engine could not start its background worker: ${WORKER_START_CAUSE:-the engine reported no cause}"
        return 1
    fi
    if ! raw=$(worker_status "$binary" 2>&1); then
        cause=$(printf '%s\n' "$raw" | tr '\n' ' ')
        worker_failure "cannot determine whether the replacement background worker is running: ${cause:-the engine did not report its background worker}"
        return 1
    fi
    state=$(printf '%s\n' "$raw" | sed -n '1p')
    if [ "$state" != "running" ]; then
        worker_failure "the installed engine did not leave a background worker running"
        return 1
    fi
    new_version=$(printf '%s\n' "$raw" | sed -n '2p')
    new_pid=$(printf '%s\n' "$raw" | sed -n '4p')
    if ! versions_equal "$new_version" "$installed"; then
        worker_failure "the replacement background worker reports engine version $new_version instead of the installed engine version $installed"
        return 1
    fi
    if [ -n "$old_pid" ] && [ "$new_pid" = "$old_pid" ]; then
        worker_failure "the background worker still reports the previous process $old_pid"
        return 1
    fi
    WORKER_REPORT="Worker: running worker replaced on engine $installed."
    return 0
}

report_client_only() {
    echo "Engine: left untouched; --client-only was used, so no engine was queried or changed."
    return 0
}

# Clean the marked block out of one profile file, reporting it only when the
# file really carried one.
uninstall_profile() {
    profile=$1
    if [ ! -f "$profile" ] || ! file_contains_text "$profile" "$MARKER_START"; then
        return 0
    fi
    if remove_profile_block "$profile"; then
        echo "Removed the PATH block from $profile"
        return 0
    fi
    return 1
}

uninstall() {
    status=0
    # Take the client back out of the engine's shared dependency environment
    # when it was installed there; the engine and its environment stay.
    if [ -x "$SHARED_ENV/bin/python" ]; then
        if ! remove_client_files "$SHARED_ENV"; then
            echo "install.sh: cannot remove forgel-code from the dependency environment at $SHARED_ENV" >&2
            status=1
        fi
    fi
    # The dependency environment the client installation created for itself is
    # removed with it, together with the client files an earlier installation
    # placed directly in the prefix. Everything else under the client prefix —
    # project data and unrelated files — is left exactly as it is.
    if [ -d "$PREFIX/venv" ]; then
        if rm -rf "$PREFIX/venv"; then
            echo "Removed $PREFIX/venv"
        else
            echo "install.sh: cannot remove $PREFIX/venv" >&2
            status=1
        fi
    fi
    for legacy in "$PREFIX/forgel_code" "$PREFIX"/forgel_code-*.dist-info "$PREFIX/bin/forgel-code"; do
        if [ -e "$legacy" ]; then
            rm -rf "$legacy" 2>/dev/null || true
        fi
    done
    if [ -d "$PREFIX" ]; then
        rmdir "$PREFIX/bin" 2>/dev/null || true
        rmdir "$PREFIX" 2>/dev/null || true
    fi
    if [ -f "$LAUNCHER" ]; then
        if rm -f "$LAUNCHER"; then
            echo "Removed $LAUNCHER"
        else
            echo "install.sh: cannot remove $LAUNCHER" >&2
            status=1
        fi
    fi
    for name in $PROFILE_NAMES; do
        if ! uninstall_profile "$HOME_DIR/$name"; then
            status=1
        fi
    done
    # An install may have written the block into the profile named by
    # FORGEL_CODE_PROFILE instead of one of the standard names, and a run that
    # failed its fresh-shell check leaves the block behind. Clean that path too;
    # it is a no-op when it names a file the loop above already cleaned.
    if [ -n "${FORGEL_CODE_PROFILE:-}" ]; then
        if ! uninstall_profile "$FORGEL_CODE_PROFILE"; then
            status=1
        fi
    fi
    # Removing the client installs nothing and leaves any engine in place: the
    # engine's lifecycle belongs to the engine.
    echo "Engine: left in place; removing the client does not touch any engine."
    if [ "$status" = "0" ]; then
        echo "Forgel Code is uninstalled."
    fi
    return "$status"
}

# Release the working area the installation was prepared in.
cleanup_workspace() {
    if [ -n "$STAGE" ]; then
        rm -rf "$STAGE" 2>/dev/null || true
        STAGE=
    fi
    if [ -n "$BACKUP_DIR" ]; then
        rm -rf "$BACKUP_DIR" 2>/dev/null || true
        BACKUP_DIR=
    fi
    return 0
}

main() {
    case ${1:-} in
        '')
            # The client is prepared first and the engine settled next, so the
            # engine's dependency environment is in place before the client is
            # placed into it. Nothing is reported as installed until the whole
            # run succeeded.
            prepare_client || return 1
            save_previous_client || true
            if ! install_engine; then
                rollback_client
                return 1
            fi
            install_into_environment || return 1
            add_path || return 1
            replace_worker || return 1
            finalize_client || true
            echo "$CLIENT_VERSION_LINE"
            if [ -n "$SDK_REPORT" ]; then
                echo "$SDK_REPORT"
            fi
            if [ -n "$ENGINE_REPORT" ]; then
                echo "$ENGINE_REPORT"
            fi
            if [ -n "$WORKER_REPORT" ]; then
                echo "$WORKER_REPORT"
            fi
            echo "Forgel Code is installed."
            ;;
        --client-only)
            if [ "$#" -gt 1 ]; then
                echo "install.sh: --client-only takes no further argument" >&2
                usage >&2
                return 2
            fi
            CLIENT_ONLY=1
            prepare_client || return 1
            install_into_environment || return 1
            add_path || return 1
            finalize_client || true
            echo "$CLIENT_VERSION_LINE"
            if [ -n "$SDK_REPORT" ]; then
                echo "$SDK_REPORT"
            fi
            report_client_only || return 1
            echo "Forgel Code is installed."
            ;;
        --uninstall)
            uninstall
            ;;
        -h|--help)
            usage
            ;;
        *)
            echo "install.sh: unknown argument: $1" >&2
            usage >&2
            return 2
            ;;
    esac
}

# Nothing this script started may outlive it, however it ends.
trap 'cleanup_check; cleanup_workspace' EXIT
trap 'check_interrupted 129' HUP
trap 'check_interrupted 130' INT
trap 'check_interrupted 143' TERM

main "$@"
