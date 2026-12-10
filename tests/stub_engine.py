#!/usr/bin/env python3
"""The deterministic fake engine from the task's dependency contract.

It is never imported by the client and never imported by the tests: they run it
as a child process, exactly like the real ``forgel`` executable. Its version
report is the form the recorded engine contract permits and nothing else.

``FORGEL_STUB_LOG`` records the argv it received, ``FORGEL_STUB_SLEEP`` makes it
hang past a client timeout, and ``FORGEL_STUB_STDOUT`` / ``FORGEL_STUB_EXIT``
replay a canned answer with a chosen exit code.
"""

import json
import os
import sys
import time

COMMANDS = {
    "status",
    "tasks",
    "task",
    "say",
    "plan",
    "resume",
    "pause",
    "history",
    "projects",
    "session",
    "answer",
    "accept",
    "rework",
}

# What the stand-in names itself in the answers that are not its version report.
ENGINE = {"name": "forgel-stub"}

# The commands that take a project key, as the recorded engine contract says.
# The engine refuses the option for every other command, so the stand-in does
# too: a request that carries it is a usage error with no answer object.
PROJECT_COMMANDS = frozenset(
    ["say", "status", "tasks", "task", "plan", "session", "use", "answer"]
)

VERSION = os.environ.get("FORGEL_STUB_VERSION", "0.1.0")


def version_report():
    """The installed engine's version report, in the recorded permitted form."""
    return {
        "ok": True,
        "kind": "version",
        "text": VERSION,
        "error": "",
        "version": VERSION,
    }


def emit(obj, code=0):
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True), flush=True)
    raise SystemExit(code)


def project_of(args):
    for i, a in enumerate(args):
        if a == "--project" and i + 1 < len(args):
            return args[i + 1]
        if a.startswith("--project="):
            return a.split("=", 1)[1]
    return None


def main(argv):
    log = os.environ.get("FORGEL_STUB_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            print(json.dumps(argv, ensure_ascii=False), file=f)
    sleep = os.environ.get("FORGEL_STUB_SLEEP")
    if sleep:
        time.sleep(float(sleep))
    if argv[:1] == ["version"]:
        emit(version_report())
    canned = os.environ.get("FORGEL_STUB_STDOUT")
    if canned is not None:
        sys.stdout.write(canned)
        sys.stdout.flush()
        raise SystemExit(int(os.environ.get("FORGEL_STUB_EXIT", "0")))
    if not argv or argv == ["--help"]:
        emit({"ok": True, "engine": ENGINE, "commands": sorted(COMMANDS)})
    cmd = argv[0]
    if cmd not in COMMANDS:
        msg = "unsupported command: " + cmd
        emit(
            {
                "ok": False,
                "engine": ENGINE,
                "code": "unsupported_command",
                "unsupported_command": True,
                "error": {"code": "unsupported_command", "description": msg},
                "description": msg,
            },
            2,
        )
    if cmd not in PROJECT_COMMANDS and project_of(argv[1:]) is not None:
        # The engine declares no project key for this command: the option is a
        # usage error, stated on standard error with no answer object.
        print("usage: forgel %s [--json]" % cmd, file=sys.stderr)
        print(
            "forgel %s: error: unrecognized arguments: --project" % cmd,
            file=sys.stderr,
        )
        sys.stderr.flush()
        raise SystemExit(2)
    emit(
        {
            "ok": True,
            "engine": ENGINE,
            "command": cmd,
            "args": argv[1:],
            "project": project_of(argv[1:]),
        }
    )


if __name__ == "__main__":
    main(sys.argv[1:])
