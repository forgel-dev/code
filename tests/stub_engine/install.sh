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
# top-level 'version' field carries the installed version. An unsupported
# command answers exit code 2 with code 'unsupported_command'.
#
# Scenario state, so a test can force any case:
#
#   FORGEL_STUB_ENGINE_LOG             file that records one JSON argv per call
#   FORGEL_STUB_ENGINE_AVAILABLE       version the source offers (default: ./version)
#   FORGEL_STUB_ENGINE_AVAILABLE_EXIT  exit code of --resolve
#   FORGEL_STUB_ENGINE_INSTALL_EXIT    exit code of an install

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
    cat >"$BIN/forgel" <<ENGINE
#!/bin/sh
# The Forgel engine this source installed; answers its own version report.
VERSION='$version'
if [ "\$1" = "version" ]; then
    printf '{"ok": true, "kind": "version", "text": "%s", "error": "", "version": "%s"}\n' "\$VERSION" "\$VERSION"
    exit 0
fi
printf '{"ok": false, "code": "unsupported_command", "error": {"code": "unsupported_command", "message": "unsupported command"}}\n'
exit 2
ENGINE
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
