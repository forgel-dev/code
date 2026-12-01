#!/usr/bin/env python3
"""A stand-in engine that answers while it works.

It is run as a child process exactly like the real ``forgel`` executable and it
prints one JSON object per line: output text in pieces, the actions it performs,
the files it changes and the decision it withholds a change for. A decision is
read back from standard input, so the change is applied only when the answer
arrives and never when it is refused.

``STREAM_SCRIPT`` holds the steps of the answer; ``STREAM_LOG`` records the argv,
``STREAM_SAY_LOG`` the request text, ``STREAM_DECISIONS`` the decisions and
``STREAM_APPLY`` the file a confirmed change is written to.
"""

import json
import os
import sys
import time

VERSION = os.environ.get("STREAM_VERSION", "0.1.1")

TASKS = [
    {"id": "t-1", "state": "ready", "title": "add a login screen"},
    {"id": "t-2", "state": "done", "title": "write the docs"},
]

RELEASE = {"version": "0.1.1", "state": "open"}


def emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def record(path, payload):
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def value_of(argv, name):
    for index, argument in enumerate(argv):
        if argument == name and index + 1 < len(argv):
            return argv[index + 1]
        if argument.startswith(name + "="):
            return argument.split("=", 1)[1]
    return ""


def read_decision():
    line = sys.stdin.readline()
    if not line:
        return None
    try:
        return json.loads(line)
    except ValueError:
        return None


def steps():
    path = os.environ.get("STREAM_SCRIPT")
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return []
    return loaded if isinstance(loaded, list) else []


def answer(argv):
    record(os.environ.get("STREAM_LOG"), argv)
    request = value_of(argv, "--text")
    path = os.environ.get("STREAM_SAY_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"text": request}, ensure_ascii=False) + "\n")
    reply = ""
    for step in steps():
        if "sleep" in step:
            time.sleep(float(step["sleep"]))
            continue
        if "text" in step:
            emit({"kind": "text", "text": step["text"]})
            reply += step["text"]
            continue
        if "action" in step:
            emit({"kind": "action", **step["action"]})
            continue
        if "change" in step:
            emit({"kind": "change", **step["change"]})
            continue
        if "decision" in step:
            decision = dict(step["decision"])
            emit({"kind": "decision", **decision})
            given = read_decision()
            record(os.environ.get("STREAM_DECISIONS"), given)
            accepted = bool(given) and given.get("decision") == "accept"
            target = decision.get("path") or "answer.txt"
            if accepted and os.environ.get("STREAM_APPLY"):
                with open(os.environ["STREAM_APPLY"], "w", encoding="utf-8") as handle:
                    handle.write(decision.get("content") or "applied\n")
            emit(
                {
                    "kind": "action",
                    "action": "apply",
                    "target": target,
                    "result": "applied" if accepted else "rejected",
                }
            )
            continue
        if "final" in step:
            emit(dict(step["final"]))
            raise SystemExit(0)
        if "exit" in step:
            if step.get("error"):
                emit({"ok": False, "error": step["error"]})
            sys.stderr.write((step.get("stderr") or "the engine refused") + "\n")
            raise SystemExit(int(step["exit"]))
    emit({"ok": True, "reply": reply})


def main(argv):
    if not argv:
        emit({"ok": True})
        return
    command = argv[0]
    record(os.environ.get("STREAM_LOG"), argv)
    if command == "version":
        emit({"ok": True, "kind": "version", "text": VERSION, "version": VERSION})
        return
    if command == "tasks":
        emit({"ok": True, "tasks": TASKS})
        return
    if command == "status":
        emit({"ok": True, "release": RELEASE})
        return
    if command == "say":
        answer(argv)
        return
    emit({"ok": True, "command": command, "reply": "done"})


if __name__ == "__main__":
    main(sys.argv[1:])
