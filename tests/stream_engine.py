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

# Where the engine keeps the questions it still waits for. They survive the
# request that asked them, so a question is shown and answered with no request
# in flight.
QUESTIONS = os.environ.get("STREAM_QUESTIONS") or ""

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


def kept_questions():
    """The questions the engine still waits for, in the order they were asked."""
    if not QUESTIONS:
        return []
    try:
        with open(QUESTIONS, encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return []
    return [question for question in loaded if question.get("state", "pending") == "pending"]


def record_answer(argv):
    """Record one answer against the question it was given for."""
    identifier = value_of(argv, "--question")
    selected = [
        argv[index + 1]
        for index, argument in enumerate(argv)
        if argument == "--option" and index + 1 < len(argv)
    ]
    text = value_of(argv, "--text")
    known = [q for q in kept_questions() if str(q.get("id") or "") == identifier]
    if not known:
        message = "no question with id %s" % (identifier or "(empty)")
        sys.stderr.write("forgel answer: " + message + "\n")
        sys.stderr.flush()
        emit({"ok": False, "kind": "answer", "text": "", "error": message}, 1)
    record(
        os.environ.get("STREAM_ANSWER_LOG"),
        {"question": identifier, "selected": selected, "text": text},
    )
    if QUESTIONS:
        with open(QUESTIONS, encoding="utf-8") as handle:
            loaded = json.load(handle)
        for question in loaded:
            if question.get("state", "pending") == "pending" and str(
                question.get("id") or ""
            ) == identifier:
                question["state"] = "answered"
                break
        with open(QUESTIONS, "w", encoding="utf-8") as handle:
            json.dump(loaded, handle)
    emit({"ok": True, "kind": "answer", "text": "The answer is recorded."})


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
    if command == "session":
        emit(
            {
                "ok": True,
                "kind": "session",
                "text": "Session local reports its waiting questions.",
                "session": "local",
                "questions": kept_questions(),
            }
        )
        return
    if command == "answer":
        record_answer(argv)
        return
    if command == "say":
        answer(argv)
        return
    if command == "answer":
        # This stand-in keeps no record of the questions it asks: an answer is
        # delivered only on the input of the request that asked it.
        message = "no question with id %s" % (value_of(argv, "--question") or "(empty)")
        sys.stderr.write("forgel answer: " + message + "\n")
        sys.stderr.flush()
        emit({"ok": False, "kind": "answer", "text": "", "error": message}, 1)
    emit({"ok": True, "command": command, "reply": "done"})


if __name__ == "__main__":
    main(sys.argv[1:])
