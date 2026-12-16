#!/bin/sh
# Stand-in for the engine's own installer, mirroring the interface the engine
# publishes with its own source:
#
#   sh install.sh              install the version the configured source declares
#   sh install.sh --resolve    print that version, change nothing
#   sh install.sh --uninstall  remove the installed engine
#
# The configured source and release arrive as FORGEL_SOURCE and FORGEL_REF, the
# install location as FORGEL_INSTALL_ROOT and the command directory as
# FORGEL_BIN_DIR. Progress goes to standard error and exactly one plain version
# line goes to standard output.
#
# The engine it writes answers the engine's own report, 'forgel version --json',
# in the only form the recorded engine contract permits: one JSON object whose
# top-level 'version' field carries the installed version. It also carries the
# recorded background worker interface: 'forgel daemon --status --json' reports
# whether a worker runs and which engine copy it runs, 'forgel daemon --stop
# --json' ends the running worker, and 'forgel daemon --ensure --json' starts
# one when none is running. An unsupported command answers exit code 2 with code
# 'unsupported_command'.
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

write_engine() {
    version=$1
    mkdir -p "$ROOT" "$BIN"
    {
        printf '%s\n' '#!/bin/sh'
        printf '# The Forgel engine this source installed; answers its own reports.\n'
        printf "VERSION='%s'\n" "$version"
        cat <<'ENGINE'
STATE=${FORGEL_STUB_WORKER_STATE:-${HOME:-}/.local/share/forgel/worker-state}
WORKER_LOG=${FORGEL_STUB_WORKER_LOG:-}

record() {
    [ -n "$WORKER_LOG" ] || return 0
    printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >>"$WORKER_LOG"
}

escape_json() {
    printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g'
}

unsupported() {
    printf '{"ok": false, "code": "unsupported_command", "error": {"code": "unsupported_command", "message": "unsupported command"}}\n'
    exit 2
}

state_pid() { sed -n '1p' "$STATE" 2>/dev/null; }
state_engine() { sed -n '2p' "$STATE" 2>/dev/null; }
state_version() { sed -n '3p' "$STATE" 2>/dev/null; }

alive() {
    case ${1:-} in
        ''|*[!0-9]*) return 1 ;;
    esac
    kill -0 "$1" 2>/dev/null
}

running() {
    pid=$(state_pid) || pid=
    [ -n "$pid" ] && alive "$pid"
}

write_state() {
    parent=${STATE%/*}
    if [ -n "$parent" ] && [ "$parent" != "$STATE" ]; then
        mkdir -p "$parent" 2>/dev/null || true
    fi
    tmp="$STATE.$$"
    printf '%s\n%s\n%s\n' "$1" "$2" "$3" >"$tmp"
    mv "$tmp" "$STATE"
}

daemon_status() {
    code=${FORGEL_STUB_WORKER_STATUS_EXIT:-0}
    if [ "$code" != "0" ]; then
        printf '{"ok": false, "kind": "daemon", "error": {"code": "worker_status_failed", "message": "the engine cannot report its background worker"}}\n'
        exit "$code"
    fi
    if running; then
        pid=$(state_pid)
        engine=$(escape_json "$(state_engine)")
        version=$(escape_json "$(state_version)")
        printf '{"ok": true, "kind": "daemon", "text": "The background worker is running.", "error": "", "running": true, "pid": %s, "engine": "%s", "version": "%s"}\n' "$pid" "$engine" "$version"
    else
        printf '{"ok": true, "kind": "daemon", "text": "No background worker is running.", "error": "", "running": false, "pid": null, "engine": "", "version": ""}\n'
    fi
    exit 0
}

daemon_ensure() {
    code=${FORGEL_STUB_WORKER_ENSURE_EXIT:-0}
    if [ "$code" != "0" ]; then
        printf '{"ok": false, "kind": "daemon", "error": {"code": "worker_start_failed", "message": "the engine could not start its background worker"}}\n'
        exit "$code"
    fi
    if running; then
        printf '{"ok": true, "kind": "daemon", "text": "The background worker is already running.", "error": "", "running": true}\n'
        exit 0
    fi
    rm -f "$STATE"
    if [ "${FORGEL_STUB_WORKER_IGNORE_TERM:-}" = "1" ]; then
        ( trap '' TERM INT; while :; do sleep 1; done ) </dev/null >/dev/null 2>&1 &
    else
        sleep 3600 </dev/null >/dev/null 2>&1 &
    fi
    pid=$!
    engine=$0
    write_state "$pid" "$engine" "$VERSION"
    record start "$pid" "$engine" "$VERSION"
    printf '{"ok": true, "kind": "daemon", "text": "The background worker started.", "error": "", "running": true, "pid": %s}\n' "$pid"
    exit 0
}

daemon_stop() {
    if ! running; then
        rm -f "$STATE"
        printf '{"ok": true, "kind": "daemon", "text": "No background worker is running.", "error": "", "running": false}\n'
        exit 0
    fi
    pid=$(state_pid)
    engine=$(state_engine)
    version=$(state_version)
    code=${FORGEL_STUB_WORKER_STOP_EXIT:-0}
    if [ "$code" != "0" ]; then
        printf '{"ok": false, "kind": "daemon", "error": {"code": "worker_stop_failed", "message": "the background worker could not be ended"}}\n'
        exit "$code"
    fi
    if [ "${FORGEL_STUB_WORKER_STOP_NOOP:-}" = "1" ]; then
        printf '{"ok": true, "kind": "daemon", "text": "The background worker ended.", "error": "", "running": false}\n'
        exit 0
    fi
    kill -TERM "$pid" 2>/dev/null || true
    tries=0
    while alive "$pid" && [ "$tries" -lt 20 ]; do
        sleep 0.1
        tries=$((tries + 1))
    done
    if alive "$pid"; then
        kill -KILL "$pid" 2>/dev/null || true
        tries=0
        while alive "$pid" && [ "$tries" -lt 50 ]; do
            sleep 0.1
            tries=$((tries + 1))
        done
    fi
    if alive "$pid"; then
        printf '{"ok": false, "kind": "daemon", "error": {"code": "worker_stop_failed", "message": "the background worker could not be ended"}}\n'
        exit 1
    fi
    rm -f "$STATE"
    record stop "$pid" "$engine" "$version"
    printf '{"ok": true, "kind": "daemon", "text": "The background worker ended.", "error": "", "running": false}\n'
    exit 0
}

if [ "$1" = "version" ]; then
    printf '{"ok": true, "kind": "version", "text": "%s", "error": "", "version": "%s"}\n' "$VERSION" "$VERSION"
    exit 0
fi
if [ "$1" = "daemon" ]; then
    shift
    case ${1:-} in
        --status) daemon_status ;;
        --stop) daemon_stop ;;
        --ensure) daemon_ensure ;;
        *) unsupported ;;
    esac
fi
unsupported
ENGINE
    } >"$BIN/forgel"
    chmod 755 "$BIN/forgel"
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
