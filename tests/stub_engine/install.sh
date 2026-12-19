#!/bin/sh
# Stand-in for the engine's own installer, mirroring the interface the engine
# publishes with its own source:
#
#   sh install.sh              install the version the configured source declares
#   sh install.sh --resolve    print that version, change nothing
#   sh install.sh --uninstall  remove the installed engine
#
# The configured source and release arrive as FORGEL_SOURCE and FORGEL_REF, the
# install location as FORGEL_INSTALL_ROOT, the command directory as
# FORGEL_BIN_DIR, and the runtime interpreter that creates the installation's
# dependency environment as FORGEL_PYTHON. Progress goes to standard error and
# exactly one plain version line goes to standard output.
#
# Every installation creates and owns a dedicated dependency environment under
# the install location, linked there as 'venv', and places in it the engine and
# the runtime dependencies it needs. The engine command runs from that
# environment alone through its own interpreter in isolated mode, so it never
# uses a runtime or a package collection supplied elsewhere on the machine. The
# engine it writes answers the engine's own reports, 'forgel version --json' and
# the recorded background worker interface ('forgel daemon --status --json',
# '--stop', '--ensure'); an unsupported command answers exit code 2 with code
# 'unsupported_command'. Beside the fields the engine contract records, the
# version report names the interpreter the engine runs with and the dependency
# environment it belongs to, so a caller sees which environment serves it.
#
# Scenario state, so a test can force any case:
#
#   FORGEL_STUB_ENGINE_LOG             file that records one JSON argv per call
#   FORGEL_STUB_ENGINE_AVAILABLE       version the source offers (default: ./version)
#   FORGEL_STUB_ENGINE_AVAILABLE_EXIT  exit code of --resolve
#   FORGEL_STUB_ENGINE_INSTALL_EXIT    exit code of an install
#   FORGEL_STUB_WORKER_STATE           file recording the running worker's pid,
#                                      engine copy and version
#   FORGEL_STUB_WORKER_LOG             file that records worker starts and stops
#   FORGEL_STUB_WORKER_IGNORE_TERM     one makes the started worker refuse a
#                                      polite stop
#   FORGEL_STUB_WORKER_STATUS_EXIT     exit code of --status
#   FORGEL_STUB_WORKER_STOP_EXIT       exit code of --stop
#   FORGEL_STUB_WORKER_STOP_NOOP       one makes --stop report success without
#                                      ending the worker
#   FORGEL_STUB_WORKER_ENSURE_EXIT     exit code of --ensure

set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=${FORGEL_INSTALL_ROOT:-${HOME:-}/.local/share/forgel}
BIN=${FORGEL_BIN_DIR:-${HOME:-}/.local/bin}
REF=${FORGEL_REF:-latest}

record() {
    if [ -n "${FORGEL_STUB_ENGINE_LOG:-}" ]; then
        line='['
        separator=''
        for item in "$@"; do
            escaped=$(printf '%s' "$item" | sed 's/\\/\\\\/g; s/"/\\"/g')
            line="$line$separator\"$escaped\""
            separator=', '
        done
        printf '%s]\n' "$line" >>"$FORGEL_STUB_ENGINE_LOG"
    fi
}

available() {
    if [ -n "${FORGEL_STUB_ENGINE_AVAILABLE:-}" ]; then
        version=$FORGEL_STUB_ENGINE_AVAILABLE
    else
        version=$(cat "$HERE/version" 2>/dev/null) || version=
    fi
    if [ -z "$version" ]; then
        printf 'engine installer: the source carries no version\n' >&2
        exit 1
    fi
    if [ "$REF" != "latest" ] && [ "$REF" != "$version" ]; then
        printf 'engine installer: the source provides %s, not %s\n' "$version" "$REF" >&2
        exit 1
    fi
    printf '%s\n' "$version"
}

# The interpreter that creates the installation's dependency environment: the
# supplied one when the caller named it, otherwise the first supported one on
# PATH. The engine itself never runs from this interpreter, only from the
# environment it creates.
base_python() {
    if [ -n "${FORGEL_PYTHON:-}" ]; then
        if ! "$FORGEL_PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
            printf 'engine installer: the supplied runtime interpreter %s is not a supported Python interpreter\n' "$FORGEL_PYTHON" >&2
            exit 1
        fi
        printf '%s\n' "$FORGEL_PYTHON"
        return 0
    fi
    for name in python3 python; do
        candidate=$(command -v "$name" 2>/dev/null) || candidate=
        if [ -z "$candidate" ]; then
            continue
        fi
        if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    printf 'engine installer: no supported runtime interpreter was found to create the dependency environment\n' >&2
    exit 1
}

# The engine module and the runtime dependency it needs, placed in the
# dependency environment the installation created and nowhere else.
write_modules() {
    destination=$1
    version=$2
    mkdir -p "$destination"
    {
        printf 'VERSION = "%s"\n' "$version"
        cat <<'MODULE'
"""The Forgel engine this source installed; answers its own reports.

It belongs to the dependency environment created for its installation and
imports the runtime dependencies placed there with it, so it runs only when it
was reached through the environment that serves it.
"""

import json
import os
import signal
import subprocess
import sys
import time

import forgel_stub_dependency  # noqa: F401 - a runtime dependency of the engine

ENGINE = os.environ.get("FORGEL_STUB_ENGINE_COPY") or (sys.argv[0] if sys.argv else "forgel")
STATE = os.environ.get("FORGEL_STUB_WORKER_STATE") or os.path.join(
    os.environ.get("HOME", ""), ".local", "share", "forgel", "worker-state"
)
WORKER_LOG = os.environ.get("FORGEL_STUB_WORKER_LOG", "")


def record(*fields):
    if not WORKER_LOG:
        return
    with open(WORKER_LOG, "a", encoding="utf-8") as handle:
        handle.write("\t".join(str(field) for field in fields) + "\n")


def emit(payload, code=0):
    print(json.dumps(payload), flush=True)
    raise SystemExit(code)


def state_lines():
    try:
        with open(STATE, encoding="utf-8") as handle:
            return [line.rstrip("\n") for line in handle]
    except OSError:
        return []


def state_pid():
    lines = state_lines()
    return lines[0] if lines else ""


def state_engine():
    lines = state_lines()
    return lines[1] if len(lines) > 1 else ""


def state_version():
    lines = state_lines()
    return lines[2] if len(lines) > 2 else ""


def alive(pid):
    if not pid or not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def running():
    pid = state_pid()
    return bool(pid) and alive(pid)


def write_state(pid, engine, version):
    parent = os.path.dirname(STATE)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError:
            pass
    temporary = "%s.%d" % (STATE, os.getpid())
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write("%s\n%s\n%s\n" % (pid, engine, version))
    os.replace(temporary, STATE)


def remove_state():
    try:
        os.remove(STATE)
    except OSError:
        pass


def code_of(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def unsupported():
    emit(
        {
            "ok": False,
            "code": "unsupported_command",
            "error": {
                "code": "unsupported_command",
                "message": "unsupported command",
            },
        },
        2,
    )


def version_report():
    emit(
        {
            "ok": True,
            "kind": "version",
            "text": VERSION,
            "error": "",
            "version": VERSION,
            "python": sys.executable,
            "prefix": sys.prefix,
        }
    )


def daemon_status():
    code = os.environ.get("FORGEL_STUB_WORKER_STATUS_EXIT", "0")
    if code != "0":
        emit(
            {
                "ok": False,
                "kind": "daemon",
                "error": {
                    "code": "worker_status_failed",
                    "message": "the engine cannot report its background worker",
                },
            },
            code_of(code),
        )
    if running():
        emit(
            {
                "ok": True,
                "kind": "daemon",
                "text": "The background worker is running.",
                "error": "",
                "running": True,
                "pid": int(state_pid()),
                "engine": state_engine(),
                "version": state_version(),
            }
        )
    emit(
        {
            "ok": True,
            "kind": "daemon",
            "text": "No background worker is running.",
            "error": "",
            "running": False,
            "pid": None,
            "engine": "",
            "version": "",
        }
    )


def daemon_ensure():
    code = os.environ.get("FORGEL_STUB_WORKER_ENSURE_EXIT", "0")
    if code != "0":
        emit(
            {
                "ok": False,
                "kind": "daemon",
                "error": {
                    "code": "worker_start_failed",
                    "message": "the engine could not start its background worker",
                },
            },
            code_of(code),
        )
    if running():
        emit(
            {
                "ok": True,
                "kind": "daemon",
                "text": "The background worker is already running.",
                "error": "",
                "running": True,
            }
        )
    remove_state()
    if os.environ.get("FORGEL_STUB_WORKER_IGNORE_TERM") == "1":
        source = (
            "import signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
            "while True:\n"
            "    time.sleep(1)\n"
        )
    else:
        source = "import time\ntime.sleep(3600)\n"
    # The background service runs from the environment the engine belongs to,
    # and says so in its own command line.
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", source, ENGINE, sys.prefix],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    write_state(child.pid, ENGINE, VERSION)
    record("start", child.pid, ENGINE, VERSION)
    emit(
        {
            "ok": True,
            "kind": "daemon",
            "text": "The background worker started.",
            "error": "",
            "running": True,
            "pid": child.pid,
        }
    )


def stop_pid(pid):
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return not alive(str(pid))
    tries = 0
    while alive(str(pid)) and tries < 20:
        time.sleep(0.1)
        tries += 1
    if alive(str(pid)):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        tries = 0
        while alive(str(pid)) and tries < 50:
            time.sleep(0.1)
            tries += 1
    return not alive(str(pid))


def daemon_stop():
    if not running():
        remove_state()
        emit(
            {
                "ok": True,
                "kind": "daemon",
                "text": "No background worker is running.",
                "error": "",
                "running": False,
            }
        )
    pid = int(state_pid())
    engine = state_engine()
    version = state_version()
    code = os.environ.get("FORGEL_STUB_WORKER_STOP_EXIT", "0")
    if code != "0":
        emit(
            {
                "ok": False,
                "kind": "daemon",
                "error": {
                    "code": "worker_stop_failed",
                    "message": "the background worker could not be ended",
                },
            },
            code_of(code),
        )
    if os.environ.get("FORGEL_STUB_WORKER_STOP_NOOP") == "1":
        emit(
            {
                "ok": True,
                "kind": "daemon",
                "text": "The background worker ended.",
                "error": "",
                "running": False,
            }
        )
    if not stop_pid(pid):
        emit(
            {
                "ok": False,
                "kind": "daemon",
                "error": {
                    "code": "worker_stop_failed",
                    "message": "the background worker could not be ended",
                },
            },
            1,
        )
    remove_state()
    record("stop", pid, engine, version)
    emit(
        {
            "ok": True,
            "kind": "daemon",
            "text": "The background worker ended.",
            "error": "",
            "running": False,
        }
    )


def main(argv):
    if argv[:1] == ["version"]:
        version_report()
    if argv[:1] == ["daemon"]:
        rest = argv[1:]
        if rest[:1] == ["--status"]:
            daemon_status()
        if rest[:1] == ["--stop"]:
            daemon_stop()
        if rest[:1] == ["--ensure"]:
            daemon_ensure()
        unsupported()
    unsupported()


if __name__ == "__main__":
    main(sys.argv[1:])
MODULE
    } >"$destination/forgel_stub_engine.py"
    cat >"$destination/forgel_stub_dependency.py" <<'DEPENDENCY'
"""A runtime dependency of the engine, placed in the installation's environment.

It stands for the capabilities the engine needs at run time and belongs to the
dependency environment its installation created: the engine refuses to run when
it cannot be imported from there.
"""

CAPABILITIES = ("publishing", "usage")
DEPENDENCY = "forgel-stub-dependency"
DEPENDENCY
}

# Install the engine version into its own dependency environment and publish the
# command that runs it from there. A previously installed engine stays selected
# until the new environment is ready, and the versioned environment left behind
# by an earlier run is taken back once the new one is in place.
write_engine() {
    version=$1
    python=$(base_python)
    versions=$ROOT/versions
    mkdir -p "$versions" "$BIN"
    published=$versions/$version-$$
    rm -rf "$published"
    mkdir -p "$published"
    if ! "$python" -m venv --copies --without-pip "$published/venv" >&2; then
        rm -rf "$published"
        printf 'engine installer: the dependency environment for version %s could not be created\n' "$version" >&2
        exit 1
    fi
    environment=$published/venv
    site=$("$environment/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])') || {
        rm -rf "$published"
        printf 'engine installer: the dependency environment for version %s cannot report its package location\n' "$version" >&2
        exit 1
    }
    write_modules "$site" "$version"
    if ! ln -sfn "versions/$version-$$/venv" "$ROOT/venv"; then
        rm -rf "$published"
        printf 'engine installer: the dependency environment for version %s cannot be made active\n' "$version" >&2
        exit 1
    fi
    {
        printf '%s\n' '#!/bin/sh'
        printf '# The Forgel engine this source installed; answers its own reports.\n'
        printf 'FORGEL_STUB_ENGINE_COPY="$0"\n'
        printf '%s\n' 'export FORGEL_STUB_ENGINE_COPY'
        printf 'exec "%s" -I -m forgel_stub_engine "$@"\n' "$ROOT/venv/bin/python"
    } >"$BIN/.forgel.$$"
    chmod 755 "$BIN/.forgel.$$"
    mv -f "$BIN/.forgel.$$" "$BIN/forgel"
    for old in "$versions"/*; do
        if [ ! -e "$old" ]; then
            continue
        fi
        if [ "$old" = "$published" ]; then
            continue
        fi
        rm -rf "$old"
    done
}

case ${1:-} in
    '')
        record
        code=${FORGEL_STUB_ENGINE_INSTALL_EXIT:-0}
        if [ "$code" != "0" ]; then
            printf 'engine installer: installing the engine failed\n' >&2
            exit "$code"
        fi
        version=$(available)
        write_engine "$version"
        printf '%s\n' "$version"
        ;;
    --resolve)
        record --resolve
        code=${FORGEL_STUB_ENGINE_AVAILABLE_EXIT:-0}
        if [ "$code" != "0" ]; then
            printf 'engine installer: cannot reach the source\n' >&2
            exit "$code"
        fi
        available
        ;;
    --uninstall)
        record --uninstall
        rm -rf "$ROOT"
        rm -f "$BIN/forgel"
        ;;
    *)
        printf 'engine installer: unknown argument: %s\n' "$1" >&2
        exit 64
        ;;
esac
