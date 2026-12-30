#!/usr/bin/env python3
"""A stand-in engine for the whole-session delivery proof.

It speaks only what the recorded engine contract permits
(``docs/engine-contract.md``): it answers ``version``, ``tasks`` and ``status``
with one JSON object, answers ``say`` while it works — printing one JSON object
per line for the text, the actions and the file changes the agent produces —
and closes the request with the envelope. A proposal keeps the request open and
is answered on the request's own input as one JSON object on one line; only an
accepted proposal is applied, a rejected one changes nothing. A question keeps
the request open in the same way, is answered on the request's own input as one
JSON object on one line, and the agent continues with what the owner decided.

The project a request acts on is named with ``--project <key>``, which the
engine declares only for the commands that act on a project; ``use`` selects
one, and a project key on any other command is refused as a usage error, with
the message on standard error and no answer object. ``resume`` acts on the
installation and takes no project key; it answers that the work is resumed, or
refuses in plain words when the environment asks for that refusal.

The scenario is deterministic and follows the owner's message, so one session
exercises every behaviour the release audit has to observe. It is run as a child
process exactly like the real ``forgel`` executable and is never imported by the
client or by the tests.

Scenario state, so the proof can see what happened:

* ``DELIVERY_ENGINE_VERSION`` — the version the report states;
* ``DELIVERY_SAY_LOG`` — one JSON record per request when it starts and ends,
  carrying the request text the client sent;
* ``DELIVERY_ANSWER_LOG`` — every proposal and question answer exactly as it
  arrived;
* ``DELIVERY_OPEN_MARKER`` — present while a request is still being answered;
* ``DELIVERY_APPLY_ROOT`` — the working place an accepted proposal is applied to;
* ``DELIVERY_FOLDER_PROJECT`` — the project the startup folder belongs to;
* ``DELIVERY_REFUSE_RESUME`` — present when a resume is refused;
* ``DELIVERY_STALL_COMMAND`` — the command that does not answer until the file
  ``DELIVERY_RELEASE_COMMAND`` names exists, so the proof can leave the session
  while a command of the engine's own still runs;
* ``DELIVERY_LIVE_STATE`` — the work a running request reports while it works:
  the project's tasks and the stage its release reached, so a read made
  meanwhile sees the work moving.
"""

import json
import os
import sys
import time

VERSION = os.environ.get("DELIVERY_ENGINE_VERSION", "0.5.0")

# Where the running request publishes the work it is doing, so a request for the
# project's state made meanwhile reports it.
LIVE = os.environ.get("DELIVERY_LIVE_STATE") or ""

# How long one stage of a scripted piece of work lasts, so a read made while the
# request runs catches every stage it passes through.
STAGE = 1.5

# The work of the project the proof selects through the session's own
# interface, told apart from the work of no project.
SELECTED = "acme"

# The project the engine holds as its current work. Reading it selects nothing,
# so it never becomes the session's project.
ENGINE_PROJECT = "engine-work"

SELECTED_TASKS = [
    {"id": "a-1", "state": "running", "title": "acme entry point"},
    {"id": "a-2", "state": "done", "title": "acme settings"},
    {"id": "a-3", "state": "queued", "title": "acme release notes"},
]

TASKS = [
    {"id": "t-1", "state": "ready", "title": "open the entry point"},
]

TASKS_OF = {SELECTED: SELECTED_TASKS}

# The commands that take a project key, as the recorded engine contract says.
PROJECT_COMMANDS = frozenset(
    ["say", "status", "tasks", "task", "plan", "session", "use", "answer"]
)

# Where the engine keeps the questions it is waiting for, and the projects the
# daemon reports: state that survives the request which asked, so a question is
# shown and answered with no request in flight.
QUESTIONS = os.environ.get("DELIVERY_QUESTIONS") or ""
PROJECTS = os.environ.get("DELIVERY_PROJECTS") or ""

# What a resume answers, and what it states when the engine refuses it.
RESUMED = "The work is resumed."
REFUSED = "The work cannot be resumed: the installation owner has stopped it."

RELEASE = {"version": "0.4.0", "state": "open"}

# The reply that carries every construct the session draws as structure.
MARKUP = [
    "# Release notes\n\n",
    "The entry point now reads `forgel-code` **structured** output with some\n",
    "*emphasis* and a list.\n\n",
    "- the heading is a heading\n",
    "- the list is a list\n\n",
    "```python\n",
    "def greet(name):\n",
    "    return 'hello ' + name\n",
    "```\n\n",
    "| name | kind  |\n",
    "|:-----|------:|\n",
    "| a    | first |\n",
    "| b    | second |\n\n",
    "> a quoted line of advice\n",
]

# What the first proposal changes, and the content an accepted proposal writes.
TWO_FILES = [
    {"file": "src/app.py", "added": ["print('hello')"], "removed": ["print('goodbye')"]},
    {"file": "docs/readme.md", "added": ["the introduction"], "removed": []},
]
APPLIED = {
    "src/app.py": "print('hello')\n",
    "docs/readme.md": "the introduction\n",
}

ONE_FILE = [
    {"file": "notes.md", "added": ["a note"], "removed": ["the old note"]},
]


# The project the request being answered acts on. Everything a request reports
# belongs to that project, so the engine names it on each message it reports.
REQUEST_PROJECT = ""

# The kinds of event that carry a message of the work.
MESSAGE_KINDS = frozenset(
    ["text", "delta", "reply", "chunk", "token", "message", "output"]
)


# The environment and streams this scenario runs against. A standalone run
# uses the process environment and standard streams; the daemon fixture points
# them at one request's environment, output and answer input.
ENV = os.environ
OUT = None
IN = None


def _out():
    return OUT if OUT is not None else sys.stdout


def _in():
    return IN if IN is not None else sys.stdin


def emit(payload):
    if (
        REQUEST_PROJECT
        and "project" not in payload
        and str(payload.get("kind") or "").lower() in MESSAGE_KINDS
    ):
        payload = dict(payload, project=REQUEST_PROJECT)
    stream = _out()
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def publish(tasks=None, stage=""):
    """State the work the running request is doing, for a read made meanwhile."""
    if not LIVE:
        return
    # The work belongs to the project the request being answered names, so a
    # read of another project never reports it as its own.
    value = {"project": REQUEST_PROJECT}
    if tasks is not None:
        value["tasks"] = list(tasks)
    if stage:
        value["stage"] = stage
    temporary = LIVE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(value, handle)
    os.replace(temporary, LIVE)


def published():
    """The work the running request last stated."""
    if not LIVE:
        return {}
    try:
        with open(LIVE, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def record(name, payload):
    path = ENV.get(name)
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        handle.flush()


def load(path):
    """A state file the engine keeps, or nothing when it holds nothing yet."""
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return []
    return loaded if isinstance(loaded, list) else []


def project_entry(project):
    """The entry the daemon holds for one project, when it holds one."""
    for entry in load(PROJECTS):
        if not isinstance(entry, dict):
            continue
        if project and project in (entry.get("id"), entry.get("name")):
            return entry
    return {}


def project_tasks(project):
    """The work one project holds, read on that project's own key."""
    if not project:
        return TASKS
    entry = project_entry(project)
    if entry:
        return entry.get("tasks") or []
    return TASKS_OF.get(project, TASKS)


def save(path, value):
    """Keep a state file the engine reports again later."""
    if not path:
        return
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False)
    os.replace(temporary, path)


def pending_questions():
    """The questions the engine still waits for, in the order they were asked."""
    return [
        dict(question)
        for question in load(QUESTIONS)
        if str(question.get("state") or "pending") == "pending"
    ]


def keep_question(question):
    """Keep one question in the engine's own record, with its own project."""
    questions = load(QUESTIONS)
    questions.append(question)
    save(QUESTIONS, questions)


def answer_question(argv):
    """Record one answer the owner gave, on the question it was given for."""
    identifier = value_of(argv, "--question")
    selected = [
        argv[index + 1]
        for index, argument in enumerate(argv)
        if argument == "--option" and index + 1 < len(argv)
    ]
    text = value_of(argv, "--text")
    known = [
        question
        for question in load(QUESTIONS)
        if str(question.get("id") or "") == identifier
        and str(question.get("state") or "pending") == "pending"
    ]
    if not known:
        message = "no question with id %s" % (identifier or "(empty)")
        sys.stderr.write("forgel answer: " + message + "\n")
        sys.stderr.flush()
        emit({"ok": False, "kind": "answer", "text": "", "error": message}, 1)
    answer = {"question": identifier, "selected": selected, "text": text}
    record("DELIVERY_ANSWER_LOG", answer)
    questions = load(QUESTIONS)
    for question in questions:
        if question is known[0] or (
            str(question.get("id") or "") == identifier
            and str(question.get("state") or "pending") == "pending"
        ):
            question["state"] = "answered"
            break
    save(QUESTIONS, questions)
    emit(
        {
            "ok": True,
            "kind": "answer",
            "text": "The answer to %s is recorded." % identifier,
        }
    )


def value_of(argv, name):
    for index, argument in enumerate(argv):
        if argument == name and index + 1 < len(argv):
            return argv[index + 1]
        if argument.startswith(name + "="):
            return argument.split("=", 1)[1]
    return ""


def mark_open(open_request):
    path = ENV.get("DELIVERY_OPEN_MARKER")
    if path:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(open_request)


def mark_closed():
    path = ENV.get("DELIVERY_OPEN_MARKER")
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def apply(files, content):
    """Apply an accepted proposal in the working place, as the agent would."""
    root = ENV.get("DELIVERY_APPLY_ROOT")
    if not root:
        return
    for entry in files:
        name = entry.get("file")
        if not name or name not in content:
            continue
        target = os.path.join(root, name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(content[name])


def decide():
    """Wait for the owner's answer to one proposal, exactly as the contract says."""
    source = _in()
    line = source.readline() if source is not None else ""
    try:
        answer = json.loads(line)
    except ValueError:
        answer = line.rstrip("\n")
    record("DELIVERY_ANSWER_LOG", answer)
    decision = answer.get("decision") if isinstance(answer, dict) else ""
    if decision == "accept":
        return True
    if decision == "reject":
        emit({"kind": "text", "text": "\nNothing was applied; the files stay as they were."})
        return False
    # Leaving a proposal undecided sends no answer at all: nothing is applied.
    emit({"kind": "text", "text": "\nThe proposal was left undecided; nothing was applied."})
    return False


def hear():
    """Wait for the owner's answer to one question, exactly as the contract says."""
    source = _in()
    line = source.readline() if source is not None else ""
    try:
        answer = json.loads(line)
    except ValueError:
        answer = {"text": line.rstrip("\n")}
    record("DELIVERY_ANSWER_LOG", answer)
    return answer if isinstance(answer, dict) else {}


def described(answer):
    """What the owner decided, as the agent repeats it back to continue."""
    parts = [str(item) for item in answer.get("selected") or []]
    text = str(answer.get("text") or "")
    if text:
        parts.append(text)
    return ", ".join(parts) or "nothing"


def inspect():
    """Actions in order, each settling into its outcome, and an answer arriving."""
    emit({"kind": "action", "tool": "read_file", "target": "src/entry.py",
          "state": "running", "id": "a-1"})
    time.sleep(0.3)
    emit({"kind": "action", "tool": "read_file", "target": "src/entry.py",
          "state": "done", "id": "a-1"})
    emit({"kind": "action", "tool": "run_tests", "target": "tests/test_entry.py",
          "state": "running", "id": "a-2"})
    time.sleep(0.3)
    emit({"kind": "action", "tool": "run_tests", "target": "tests/test_entry.py",
          "state": "failed", "reason": "2 checks failed", "id": "a-2"})
    # This action is never given an outcome: the session has to mark it as not
    # completed when the request ends.
    emit({"kind": "action", "tool": "search", "target": "docs",
          "state": "running", "id": "a-3"})
    emit({"kind": "text",
          "text": "The entry point opens the settings file and hands it to the session. "})
    time.sleep(3.0)
    emit({"kind": "text", "text": "The tests around it still need work."})


def write_it_down():
    """A marked-up reply, then a proposed change the owner decides in the session."""
    for piece in MARKUP:
        emit({"kind": "text", "text": piece})
    emit({"kind": "proposal", "id": "p-1", "files": TWO_FILES})
    if decide():
        apply(TWO_FILES, APPLIED)
        emit({"kind": "text", "text": "\nThe change is applied and the conversation continues."})


def change_the_notes():
    """A proposal the owner rejects: nothing is applied and the session goes on."""
    emit({"kind": "text", "text": "A small change to the notes.\n"})
    emit({"kind": "proposal", "id": "p-2", "files": ONE_FILE})
    if decide():
        apply(ONE_FILE, {"notes.md": "a note\n"})
        emit({"kind": "text", "text": "\nThe note is written."})


def ask_for_the_database():
    """One question with ready-made answers and their explanations."""
    emit(
        {
            "kind": "question",
            "id": "q-database",
            "question": "which database should the service use?",
            "options": [
                {
                    "id": "postgres",
                    "label": "Postgres",
                    "description": "the managed instance",
                },
                {
                    "id": "sqlite",
                    "label": "SQLite",
                    "description": "one file beside the code",
                },
            ],
        }
    )
    decision = hear()
    emit({"kind": "text", "text": "The database decision is %s." % described(decision)})


def ask_about_the_service_settings():
    """Three questions asked in one call, under the identifier of that call.

    An engine that asks several questions in one call may name them all with
    one identifier and read one answer per question in the order it asked them,
    so the session has to keep every question in its own place: taking the
    latest one for the first, or the first answer for the last question, sends
    a decision to a question that never asked for it.
    """
    asked = [
        (
            "which port should it listen on?",
            [
                {"id": "8080", "label": "8080", "description": "the default port"},
                {"id": "9090", "label": "9090", "description": "a second service"},
            ],
        ),
        (
            "which host should it bind to?",
            [
                {
                    "id": "localhost",
                    "label": "localhost",
                    "description": "this machine only",
                },
                {
                    "id": "any",
                    "label": "0.0.0.0",
                    "description": "every interface",
                },
            ],
        ),
        (
            "which database should the service use?",
            [
                {
                    "id": "postgres",
                    "label": "Postgres",
                    "description": "the managed instance",
                },
                {
                    "id": "sqlite",
                    "label": "SQLite",
                    "description": "one file beside the code",
                },
            ],
        ),
    ]
    for text, options in asked:
        emit(
            {
                "kind": "question",
                "id": "q-settings",
                "question": text,
                "options": options,
            }
        )
    for position, (text, _options) in enumerate(asked, 1):
        decision = hear()
        emit(
            {
                "kind": "text",
                "text": "decision %d (%s): %s."
                % (position, text, described(decision)),
            }
        )


def ask_which_checks():
    """One question that accepts several answers at once."""
    emit(
        {
            "kind": "question",
            "id": "q-checks",
            "question": "which checks should run?",
            "multiple": True,
            "options": [
                {"id": "lint", "label": "Lint"},
                {"id": "unit", "label": "Unit tests"},
                {"id": "e2e", "label": "End-to-end tests"},
            ],
        }
    )
    decision = hear()
    emit({"kind": "text", "text": "The checks are %s." % described(decision)})


def ask_one_and_leave_one():
    """Two questions asked together, one answered, and the request ends.

    An engine may end its request while a question it asked still waits for the
    owner. That question then waits with no request in flight: it keeps its place
    on the screen and its answer is never delivered to another request.
    """
    for text, options in (
        (
            "which release should follow this one?",
            [
                {
                    "id": "patch",
                    "label": "a patch release",
                    "description": "the same feature set",
                },
                {
                    "id": "minor",
                    "label": "a minor release",
                    "description": "one new feature",
                },
            ],
        ),
        (
            "which notes should be published?",
            [
                {
                    "id": "short",
                    "label": "the short notes",
                    "description": "one paragraph",
                },
                {
                    "id": "full",
                    "label": "the full notes",
                    "description": "every change",
                },
            ],
        ),
    ):
        emit(
            {
                "kind": "question",
                "id": "q-next-release",
                "question": text,
                "options": options,
            }
        )
    decision = hear()
    emit({"kind": "text", "text": "The release decision is %s." % described(decision)})


def ask_and_hold_the_answer():
    """Two questions; the request's answer is printed and its input stays open.

    An engine may print the answer of its request and still be listening for the
    owner's decision on a question it asked. That decision stays in the engine's
    own record, so the request is not over while its question waits.
    """
    for text, options in (
        (
            "which release should follow this one?",
            [
                {
                    "id": "patch",
                    "label": "a patch release",
                    "description": "the same feature set",
                },
                {
                    "id": "minor",
                    "label": "a minor release",
                    "description": "one new feature",
                },
            ],
        ),
        (
            "which notes should be published?",
            [
                {
                    "id": "short",
                    "label": "the short notes",
                    "description": "one paragraph",
                },
                {
                    "id": "full",
                    "label": "the full notes",
                    "description": "every change",
                },
            ],
        ),
    ):
        emit(
            {
                "kind": "question",
                "id": "q-held",
                "question": text,
                "options": options,
            }
        )
    first = hear()
    emit({"kind": "text", "text": "The release decision is %s." % described(first)})
    # The request's own answer is printed and its output ends here; only the
    # input that carries the decisions of the questions asked stays open.
    emit({"ok": True})
    if OUT is not None:
        # In the daemon fixture the request stays open until its second answer
        # arrives; the terminal outcome was already delivered with the output.
        hear()
        return
    sys.stdout.flush()
    os.close(1)
    hear()
    os._exit(0)


def report_the_news():
    """The daemon's messages, each naming the project it belongs to."""
    emit({"kind": "text", "project": "acme", "text": "the acme work moved"})
    emit({"kind": "text", "project": "other", "text": "the other work moved"})
    # This one names no project at all, so it belongs to none of them.
    emit({"kind": "text", "project": None, "text": "a message of no project"})


def leave_the_questions_with_the_engine():
    """Two questions the request leaves in the engine's own record.

    The request is over once it has asked them, and the engine keeps them: the
    client shows them from the state it reads and answers them with the engine's
    own answer command, naming the question each answer belongs to.
    """
    for text, options in (
        (
            "which port should it listen on?",
            [
                {"id": "8080", "label": "8080", "description": "the default port"},
                {"id": "9090", "label": "9090", "description": "a second service"},
            ],
        ),
        (
            "which host should it bind to?",
            [
                {"id": "localhost", "label": "localhost", "description": "this machine only"},
                {"id": "any", "label": "0.0.0.0", "description": "every interface"},
            ],
        ),
    ):
        keep_question(
            {
                "project": SELECTED,
                "id": "q-waiting",
                "question": text,
                "options": options,
                "state": "pending",
            }
        )
    emit({"kind": "text", "text": "The work waits for your two decisions."})


def leave_the_checks_with_the_engine():
    """One question that accepts several answers, kept in the engine's record."""
    keep_question(
        {
            "project": SELECTED,
            "id": "q-waiting-checks",
            "question": "which checks should run?",
            "multiple": True,
            "state": "pending",
            "options": [
                {"id": "lint", "label": "Lint"},
                {"id": "unit", "label": "Unit tests"},
                {"id": "e2e", "label": "End-to-end tests"},
            ],
        }
    )
    emit({"kind": "text", "text": "The checks wait for your decision."})


def start_the_new_work():
    """Two projects the daemon takes on; the next state read reports both."""
    save(
        PROJECTS,
        [
            {
                "id": "acme-1",
                "name": "acme",
                "tasks": [
                    {"id": "a-1", "state": "pending", "title": "acme entry point"},
                ],
            },
            {
                "id": "beta-1",
                "name": "beta",
                "tasks": [
                    {"id": "b-1", "state": "pending", "title": "beta entry point"},
                ],
            },
        ],
    )
    emit({"kind": "text", "text": "Two projects have new work."})


def move_one_projects_work():
    """One project's work moves on; the other project's work stays as it is."""
    save(
        PROJECTS,
        [
            {
                "id": "acme-1",
                "name": "acme",
                "tasks": [
                    {"id": "a-1", "state": "running", "title": "acme entry point"},
                ],
            },
            {
                "id": "beta-1",
                "name": "beta",
                "tasks": [
                    {"id": "b-1", "state": "pending", "title": "beta entry point"},
                ],
            },
        ],
    )
    emit({"kind": "text", "text": "acme moved on."})


def run_the_release():
    """A release whose stage advances while the request is open."""
    for stage in ("audit", "finalize", "publish"):
        publish(stage=stage)
        time.sleep(STAGE)
    publish()
    emit({"kind": "text", "text": "\nThe release is published."})


def move_the_work():
    """The task being worked on moving from one task to the next."""
    publish(
        tasks=[
            {"id": "a-1", "state": "running", "title": "acme entry point"},
            {"id": "a-2", "state": "done", "title": "acme settings"},
            {"id": "a-3", "state": "queued", "title": "acme release notes"},
        ]
    )
    time.sleep(STAGE)
    publish(
        tasks=[
            {"id": "a-1", "state": "done", "title": "acme entry point"},
            {"id": "a-2", "state": "done", "title": "acme settings"},
            {"id": "a-3", "state": "running", "title": "acme release notes"},
        ]
    )
    time.sleep(STAGE)
    publish(
        tasks=[
            {"id": "a-1", "state": "done", "title": "acme entry point"},
            {"id": "a-2", "state": "done", "title": "acme settings"},
            {"id": "a-3", "state": "done", "title": "acme release notes"},
        ]
    )
    emit({"kind": "text", "text": "\nBoth tasks are done."})


def stopped():
    """Whether the owner stopped the request this scenario runs for."""
    check = getattr(IN, "stopped", None)
    if check is None:
        return False
    try:
        return bool(check())
    except Exception:
        return False


def fail_the_work():
    """Work that starts, is shown as running, and then ends in failure."""
    publish(
        tasks=[
            {"id": "a-1", "state": "running", "title": "acme entry point"},
            {"id": "a-3", "state": "queued", "title": "acme release notes"},
        ]
    )
    time.sleep(STAGE)
    # The ended work is no longer being worked on, so the engine stops
    # reporting a running task before the failure reaches the client.
    publish(tasks=[])
    emit(
        {
            "ok": False,
            "error": {"code": "work_failed", "message": "the work cannot be finished"},
        }
    )
    return 1


def wait_for_the_lock():
    """Work that keeps running until the owner stops it."""
    publish(
        tasks=[
            {"id": "a-1", "state": "running", "title": "acme entry point"},
            {"id": "a-3", "state": "queued", "title": "acme release notes"},
        ]
    )
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        if stopped():
            break
        time.sleep(0.05)
    if stopped():
        # The stopped work is no longer being worked on, so the engine stops
        # reporting a running task.
        publish(tasks=[])
    return 0


def answer(argv):
    global REQUEST_PROJECT
    REQUEST_PROJECT = value_of(argv, "--project") or ""
    request = value_of(argv, "--text")
    record("DELIVERY_SAY_LOG", {"event": "start", "text": request, "time": time.time()})
    mark_open(request)
    message = request.split("\n", 1)[0]
    code = 0
    if "inspect the entry point" in message:
        inspect()
    elif "write it down" in message:
        write_it_down()
    elif "change the notes" in message:
        change_the_notes()
    elif "ask for the database" in message:
        ask_for_the_database()
    elif "ask about the settings" in message:
        ask_about_the_service_settings()
    elif "ask which checks" in message:
        ask_which_checks()
    elif "ask one and leave one" in message:
        ask_one_and_leave_one()
    elif "ask and hold the answer" in message:
        ask_and_hold_the_answer()
    elif "report the news" in message:
        report_the_news()
    elif "leave the questions with the engine" in message:
        leave_the_questions_with_the_engine()
    elif "leave the checks with the engine" in message:
        leave_the_checks_with_the_engine()
    elif "start the new work" in message:
        start_the_new_work()
    elif "move one project's work" in message:
        move_one_projects_work()
    elif "run the release" in message:
        run_the_release()
    elif "move the work" in message:
        move_the_work()
    elif "fail the work" in message:
        code = fail_the_work()
    elif "wait for the lock" in message:
        code = wait_for_the_lock()
        if stopped():
            mark_closed()
            record(
                "DELIVERY_SAY_LOG",
                {"event": "end", "text": request, "time": time.time()},
            )
            raise SystemExit(0)
    elif "keep going" in message:
        emit({"kind": "text", "text": "Continuing the same conversation after the restart."})
    elif "hello elsewhere" in message:
        emit({"kind": "text", "text": "This working place has no earlier turns."})
    else:
        emit({"kind": "text", "text": "Understood."})
    mark_closed()
    record("DELIVERY_SAY_LOG", {"event": "end", "text": request, "time": time.time()})
    if code:
        raise SystemExit(code)
    emit({"ok": True})


def usage_error(command, option):
    """Refuse an option a command does not declare, exactly as the engine does."""
    sys.stderr.write("usage: forgel %s [--json]\n" % command)
    sys.stderr.write(
        "forgel %s: error: unrecognized arguments: %s\n" % (command, option)
    )
    sys.stderr.flush()
    raise SystemExit(2)


def main(argv):
    if not argv:
        emit({"ok": True})
        return
    command = argv[0]
    if command == "version":
        emit({"ok": True, "kind": "version", "text": VERSION, "version": VERSION})
        return
    project = value_of(argv, "--project")
    if project and command not in PROJECT_COMMANDS:
        usage_error(command, "--project")
    if command == "tasks":
        live = published()
        owner = live.get("project") or ""
        if project != owner:
            # The work one project holds is that project's own; the work of the
            # request being answered belongs to the project that request names.
            live = {}
        if "tasks" in live:
            tasks = live.get("tasks") or []
        else:
            tasks = project_tasks(project)
        emit({"ok": True, "tasks": tasks})
        return
    if command == "session":
        emit(
            {
                "ok": True,
                "kind": "session",
                "text": "Session local selects %s." % (project or "no project"),
                "session": "local",
                "project": {"id": project, "name": project} if project else None,
                "questions": pending_questions(),
            }
        )
        return
    if command == "projects":
        entries = load(PROJECTS)
        lines = ["Projects: %d" % len(entries)]
        lines.extend(
            "* %s (%s)" % (entry.get("id") or "?", entry.get("name") or "?")
            for entry in entries
            if isinstance(entry, dict)
        )
        emit(
            {
                "ok": True,
                "kind": "projects",
                "text": "\n".join(lines),
                "projects": [
                    {"id": entry.get("id"), "name": entry.get("name")}
                    for entry in entries
                    if isinstance(entry, dict)
                ],
            }
        )
        return
    if command == "answer":
        answer_question(argv)
        return
    if command == "status":
        release = dict(RELEASE)
        live = published()
        if project == (live.get("project") or ""):
            stage = live.get("stage")
            if stage:
                release["stage"] = stage
        emit({"ok": True, "release": release})
        return
    stall = ENV.get("DELIVERY_STALL_COMMAND")
    if stall and command == stall:
        # A command of the engine's own that does not answer: it goes on until
        # the scenario releases it, or until the stand-in itself gives up.
        release = ENV.get("DELIVERY_RELEASE_COMMAND")
        deadline = time.monotonic() + 120.0
        while release and not os.path.exists(release):
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        emit({"ok": True, "kind": "control", "text": RESUMED, "paused": False})
        return
    if command == "resume":
        if ENV.get("DELIVERY_REFUSE_RESUME"):
            emit(
                {
                    "ok": False,
                    "error": {"code": "work_disabled", "message": REFUSED},
                }
            )
            return
        emit({"ok": True, "kind": "control", "text": RESUMED, "paused": False})
        return
    if command == "use":
        key = argv[1] if len(argv) > 1 else ""
        emit(
            {
                "ok": True,
                "kind": "project",
                "text": "Using the project %s." % key,
                "project": key,
            }
        )
        return
    if command == "project-for":
        folder = argv[1] if len(argv) > 1 else ""
        key = ENV.get("DELIVERY_FOLDER_PROJECT", "")
        emit(
            {
                "ok": True,
                "kind": "project_for",
                "text": "Folder %s belongs to %s." % (folder, key or "no project"),
                "folder": folder,
                "project": {"id": key, "name": key} if key else None,
            }
        )
        return
    if command == "active":
        emit(
            {
                "ok": True,
                "kind": "active",
                "text": "The engine is working on %s." % ENGINE_PROJECT,
                "project": {"id": ENGINE_PROJECT, "name": ENGINE_PROJECT},
            }
        )
        return
    if command == "say":
        answer(argv)
        return
    emit({"ok": True, "command": command})


if __name__ == "__main__":
    main(sys.argv[1:])
