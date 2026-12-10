#!/usr/bin/env python3
"""A stand-in engine that answers while it works.

It is run as a child process exactly like the real ``forgel`` executable and it
prints one JSON object per line: the actions the agent performs, output text in
pieces, then the envelope that closes the request.

``STREAM_SCRIPT`` holds the steps of the answer and ``STREAM_LOG`` records the
argv, ``STREAM_SAY_LOG`` the request text. A step may report a proposal of file
changes or a question, and then wait for the owner's answer on the request's
input, which is recorded in ``STREAM_ANSWER_LOG`` exactly as it arrived.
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
            emit(dict(step["action"]))
            continue
        if "proposal" in step:
            emit(dict(step["proposal"]))
            continue
        if "question" in step:
            emit(dict(step["question"]))
            continue
        if "await_answer" in step:
            # The request is answered on its own input, one line per answer.
            line = sys.stdin.readline() if sys.stdin is not None else ""
            try:
                answer = json.loads(line)
            except ValueError:
                answer = line.rstrip("\n")
            record(os.environ.get("STREAM_ANSWER_LOG"), answer)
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
