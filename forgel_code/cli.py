"""``forgel-code`` command line entry point.

Every client command is a thin wrapper over one documented operation of the
daemon's published API invoked through the project's client library. The client
never imports the engine and never invents behaviour the daemon does not
provide. Starting the client with no arguments opens the interactive session
instead of printing usage text.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import MIN_ENGINE_VERSION, __version__, compat, config, remote
from .daemon import Daemon
from .engine import Engine, EngineError
from .render import render_human
from .session import Session

# Commands from the Pareto scope, in help order.
COMMANDS = [
    "say",
    "status",
    "tasks",
    "task",
    "rework",
    "resume",
    "pause",
    "plan",
    "history",
    "projects",
    "session",
    "use",
    "config",
]

# Keys the engine may use for the identifier of a task in its JSON answer.
TASK_ID_KEYS = ("id", "task_id")

# ``rework`` acts through the daemon's ``task`` operation, whose action names
# the decision: ``reject``. The client offers no action that accepts a task.
TASK_ACTIONS = {"rework": "reject"}

# The structured codes that report an operation the daemon does not offer for
# the requested action. Any other code describes a failure of an operation the
# daemon knows, not a missing one.
USAGE_CODES = frozenset(
    [
        "unsupported_operation",
        "unsupported_command",
        "unknown_command",
        "unknown_action",
        "usage",
        "invalid_choice",
    ]
)


class _ParserError(Exception):
    """An argument-parse error, raised instead of ``SystemExit``."""


class _ParserExit(Exception):
    """A parser request to stop (help or version), instead of ``SystemExit``."""

    def __init__(self, status: int = 0, message: Optional[str] = None) -> None:
        super().__init__(message or "")
        self.status = status
        self.message = message


class _Parser(argparse.ArgumentParser):
    """An ``ArgumentParser`` whose exits become exceptions the caller handles."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise _ParserError(message)

    def exit(
        self, status: int = 0, message: Optional[str] = None
    ) -> None:  # type: ignore[override]
        raise _ParserExit(status, message)


def _global_options() -> argparse.ArgumentParser:
    """The parser that declares the global options exactly once.

    Every command parser inherits it through ``parents``, so ``--json`` and
    ``--engine`` are accepted before and after the command
    while being declared in a single place. ``SUPPRESS`` keeps a subparser from
    overwriting a value the main parser already stored.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        default=argparse.SUPPRESS,
        help="print exactly one JSON object to stdout",
    )
    parser.add_argument(
        "--engine",
        metavar="PATH",
        default=argparse.SUPPRESS,
        help="engine executable to run (default: $FORGEL_ENGINE or 'forgel')",
    )
    parser.add_argument(
        "--remote",
        metavar="URL",
        default=argparse.SUPPRESS,
        help=(
            "protected https address of a remote daemon "
            "(default: $FORGEL_CODE_REMOTE)"
        ),
    )
    parser.add_argument(
        "--token",
        metavar="TOKEN",
        default=argparse.SUPPRESS,
        help=(
            "access token for the remote daemon "
            "(default: $FORGEL_CODE_TOKEN)"
        ),
    )
    return parser


def build_parser() -> argparse.ArgumentParser:
    global_options = _global_options()
    parser = _Parser(
        prog="forgel-code",
        description=(
            "Thin console client for Forgel over the engine's machine-readable "
            "commands."
        ),
        parents=[global_options],
    )
    parser.add_argument(
        "--version", action="version", version="forgel-code %s" % __version__
    )

    sub = parser.add_subparsers(dest="command", metavar="command")

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(
            name,
            help=help_text,
            description=help_text,
            parents=[global_options],
        )

    say = add("say", "turn a free phrase into a task")
    say.add_argument("phrase", nargs="+", metavar="phrase", help="free phrase")

    add("status", "show the state of the task and the milestone")
    add("tasks", "list tasks")

    task = add("task", "show the state of one task")
    task.add_argument("task_id", metavar="task")

    rework = add("rework", "send a task back for rework with remarks")
    rework.add_argument("task_id", metavar="task")
    rework.add_argument("remarks", nargs="+", metavar="remarks")

    add("resume", "start or resume work")
    add("pause", "pause work")

    plan = add("plan", "decompose the milestone goal into tasks")
    plan.add_argument("goal", nargs="*", metavar="goal", help="milestone goal")
    plan.add_argument(
        "--milestone",
        metavar="KEY",
        default=None,
        help="milestone key the goal belongs to",
    )

    add("history", "show the short session history")
    add("projects", "list projects")
    add("session", "show the session the engine reports")

    use = add("use", "select the active project")
    use.add_argument("key", metavar="key")

    cfg = add("config", "show or change the engine's runtime settings")
    cfg_actions = cfg.add_subparsers(dest="config_action", metavar="action")

    def config_action(name: str, help_text: str) -> argparse.ArgumentParser:
        return cfg_actions.add_parser(
            name,
            help=help_text,
            description=help_text,
            parents=[global_options],
        )

    config_action("list", "list every setting the engine knows")
    config_get = config_action("get", "read one setting")
    config_get.add_argument("key", metavar="key")
    config_set = config_action("set", "give one setting a value")
    config_set.add_argument("key", metavar="key")
    config_set.add_argument("value", nargs="*", metavar="value")
    config_unset = config_action("unset", "remove a setting's stored value")
    config_unset.add_argument("key", metavar="key")

    return parser


def operation_request(
    args: argparse.Namespace, project: Optional[str]
) -> Tuple[str, Dict[str, Any]]:
    """Translate parsed client arguments into one daemon operation and params.

    ``project`` is the project key the daemon accepted through ``forgel-code
    use``. While no project has been selected it stays ``None`` and no project
    parameter is sent at all.
    """
    command = args.command

    def scoped(
        operation: str, params: Optional[Dict[str, Any]] = None
    ) -> Tuple[str, Dict[str, Any]]:
        values = dict(params or {})
        if project and operation in {
            "say",
            "status",
            "tasks",
            "task",
            "plan",
            "session",
            "answer",
        }:
            values["project"] = project
        return operation, values

    if command == "say":
        return scoped("say", {"text": " ".join(args.phrase)})
    if command == "task":
        # The daemon reads tasks through its list operation; the client picks
        # the requested one out of that structured answer.
        return scoped("tasks")
    if command == "rework":
        remarks = " ".join(args.remarks).strip()
        if not remarks:
            raise ValueError("rework needs remarks")
        return scoped(
            "task",
            {"action": "reject", "task_id": args.task_id, "notes": remarks},
        )
    if command == "plan":
        goal = " ".join(args.goal).strip()
        if args.milestone:
            # A milestone is a positional of the daemon's own plan command, so
            # that command is forwarded through the daemon's command operation.
            argv = ["plan", args.milestone]
            if goal:
                argv.extend(["--goal", goal])
            if project:
                argv.extend(["--project", project])
            return "command", {"argv": argv}
        params: Dict[str, Any] = {}
        if goal:
            params["goal"] = goal
        return scoped("plan", params)
    if command == "use":
        return "use", {"project": args.key}
    return scoped(command)


def _listing_entries(payload: Any) -> List[Any]:
    """The top-level entries of the engine's task listing."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("tasks", "items", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return []


def select_task(payload: Any, task_id: str) -> Dict[str, Any]:
    """Pick the requested task out of the top-level entries of the listing."""
    matches: List[Dict[str, Any]] = []
    for entry in _listing_entries(payload):
        if not isinstance(entry, dict):
            continue
        for key in TASK_ID_KEYS:
            if key in entry and str(entry[key]) == task_id:
                matches.append(entry)
                break
    if not matches:
        raise EngineError(
            "task %s is not in the daemon's task list; run `forgel-code tasks` "
            "to see the tasks" % task_id,
            1,
            {"code": "task_not_found", "message": "task %s is not in the daemon's task list" % task_id},
        )
    if len(matches) > 1:
        raise EngineError(
            "task %s is ambiguous: the daemon's task list has %d entries with "
            "that id; name the task by its unique id" % (task_id, len(matches)),
            1,
            {"code": "ambiguous_task", "message": "task %s is ambiguous" % task_id},
        )
    return matches[0]


def missing_engine_command(command: str, exc: EngineError) -> Optional[str]:
    """Return an explicit report when the daemon lacks the action, else ``None``.

    The decision rests on the daemon's structured failure code and fields, never
    on the human-readable wording of its message, so it is locale-independent.
    A code that describes something other than an unsupported operation means
    the daemon knows the operation and it failed; that is not a missing action.
    """
    action = TASK_ACTIONS.get(command)
    if action is None:
        return None
    payload = exc.payload or {}
    code = exc.code or payload.get("code") or payload.get("kind")
    if code is not None and str(code) not in USAGE_CODES:
        return None
    if code is None and exc.returncode != 2:
        return None
    return (
        "forgel-code %s: the daemon reports no operation for this action "
        "(task %s is not available: %s)" % (command, action, exc.message)
    )


def _report_failure(
    command: Optional[str],
    project: Optional[str],
    message: str,
    as_json: bool,
    returncode: int,
    engine_error: Optional[Dict[str, Any]] = None,
) -> int:
    print(message, file=sys.stderr)
    if as_json:
        payload: Dict[str, Any] = {
            "command": command,
            "project": project,
            "ok": False,
            "error": message,
        }
        if engine_error is not None:
            payload["engine_error"] = engine_error
        print(json.dumps(payload, ensure_ascii=False))
    return returncode


def _json_requested(raw: Sequence[str]) -> bool:
    """Whether the caller asked for JSON even when parsing did not get that far.

    Nothing is removed from argv here; this only decides the shape of the
    error report for an argv that failed to parse.
    """
    return "--json" in raw


def version_requested(raw: Sequence[str]) -> bool:
    """Whether the caller asked for the version rather than for a command.

    Only the words before the command decide: a ``--version`` inside a
    command's own arguments belongs to that command and is never read here.
    """
    for argument in raw:
        if argument in COMMANDS or argument == "--":
            return False
        if argument == "--version":
            return True
    return False


def report_version() -> int:
    """Print the client's version together with its minimum engine version.

    Both values are the client's own declaration, so the report is produced
    without discovering, configuring or running an engine and without the
    network.
    """
    print("forgel-code %s" % __version__)
    print("minimum supported engine version: %s" % MIN_ENGINE_VERSION)
    return 0


def run_interactive(
    engine: Optional[Engine] = None,
    remote_address: Optional[str] = None,
    token: Optional[str] = None,
) -> int:
    """Open the interactive session the client falls into with no command."""
    from .interactive import run

    return run(engine=engine, remote_address=remote_address, token=token)


def config_failure(
    message: str, as_json: bool, returncode: int, payload: Any = None
) -> int:
    """Report a refused or unusable configuration command."""
    engine_error = payload if isinstance(payload, dict) else None
    return _report_failure("config", None, message, as_json, returncode, engine_error)


def run_config_command(
    args: argparse.Namespace,
    engine: Engine,
    settings: remote.Settings,
    as_json: bool,
) -> int:
    """Carry out one non-interactive configuration operation."""
    action = getattr(args, "config_action", None)
    usage = (
        "usage: forgel-code config [list | get <key> | set <key> <value> | "
        "unset <key>]"
    )
    if action is None:
        return config_failure(
            "forgel-code config needs an action: list, get, set or unset\n" + usage,
            as_json,
            2,
        )
    hint = (
        "Run `forgel-code config list` to see the settings and what each one "
        "expects."
    )
    labels = config.DEFAULT_LABELS
    daemon = Daemon(engine, settings.address, settings.token)
    secret: Optional[str] = None
    try:
        if not daemon.is_remote:
            compat.confirm(engine)
        if action == "list":
            result = daemon.call(*config.request("list"))
            lines = config.list_lines(result, labels)
        elif action == "get":
            if not getattr(args, "key", None):
                return config_failure(
                    "forgel-code config get needs a setting name\n" + usage,
                    as_json,
                    2,
                )
            result = daemon.call(*config.request("get", key=args.key))
            lines = config.outcome_lines(result, labels) or [
                labels["config_empty"]
            ]
        elif action == "unset":
            if not getattr(args, "key", None):
                return config_failure(
                    "forgel-code config unset needs a setting name\n" + usage,
                    as_json,
                    2,
                )
            result = daemon.call(*config.request("unset", key=args.key))
            lines = config.outcome_lines(result, labels)
        elif action == "set":
            key = getattr(args, "key", None)
            if not key:
                return config_failure(
                    "forgel-code config set needs a setting name\n" + usage,
                    as_json,
                    2,
                )
            words = list(getattr(args, "value", None) or [])
            supplied = " ".join(words) if words else None
            metadata = daemon.call(*config.request("get", key=key))
            setting = config.one_setting(metadata) or {}
            if config.is_secret(setting):
                if supplied is not None:
                    secret = supplied
                else:
                    prompt = (
                        "value for %s (hidden; nothing you type is shown): "
                        % key
                    )
                    secret = config.read_secret(prompt)
                    if secret is None:
                        return config_failure(
                            "no value was supplied for %s; nothing was changed"
                            % key,
                            as_json,
                            2,
                        )
                result = daemon.call(
                    *config.request("set", key=key, value=secret)
                )
                result = config.scrub_value(result, secret)
                lines = config.outcome_lines(result, labels)
                lines = [config.scrub_text(line, secret) for line in lines]
            else:
                if supplied is None:
                    return config_failure(
                        "config set needs a value: forgel-code config set "
                        "<key> <value>",
                        as_json,
                        2,
                    )
                result = daemon.call(
                    *config.request("set", key=key, value=supplied)
                )
                lines = config.outcome_lines(result, labels)
        else:
            return config_failure(
                "unknown configuration action %r\n%s" % (action, usage),
                as_json,
                2,
            )
    except EngineError as exc:
        message = config.refusal_text(exc, hint)
        payload = exc.payload
        if secret:
            message = config.scrub_text(message, secret)
            if isinstance(payload, dict):
                payload = config.scrub_value(payload, secret)
        return config_failure(message, as_json, exc.returncode or 1, payload)
    if as_json:
        print(
            json.dumps(
                {
                    "command": "config",
                    "project": None,
                    "ok": True,
                    "result": result,
                },
                ensure_ascii=False,
            )
        )
    else:
        for line in lines:
            print(line)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if version_requested(raw):
        # The report is the client's own declaration: no engine is discovered or
        # run, and no session or project takes part in it.
        return report_version()

    parser = build_parser()
    try:
        args = parser.parse_args(raw)
    except _ParserError as exc:
        return _report_failure(None, None, str(exc), _json_requested(raw), 2)
    except _ParserExit as exc:
        if exc.message:
            sys.stdout.write(exc.message)
        return exc.status

    as_json = bool(getattr(args, "json_output", False))
    command = args.command
    configured = getattr(args, "engine", None)
    binary = configured or os.environ.get("FORGEL_ENGINE") or "forgel"

    if command is None:
        # No command is the interactive session, with the global options the
        # client was started with, never a usage error.
        return run_interactive(
            Engine(binary),
            getattr(args, "remote", None),
            getattr(args, "token", None),
        )

    settings = remote.resolve(
        getattr(args, "remote", None), getattr(args, "token", None)
    )
    if settings.error is not None:
        return _report_failure(command, None, settings.error, as_json, 2)

    if command == "config":
        return run_config_command(args, Engine(binary), settings, as_json)

    session = Session()
    # Only a key the engine accepted is handed back to the engine.
    engine_project = session.project() if session.selected() else None

    try:
        operation, params = operation_request(args, engine_project)
    except ValueError as exc:
        return _report_failure(command, engine_project, str(exc), as_json, 2)

    engine = Engine(binary)
    daemon = Daemon(engine, settings.address, settings.token)
    # The project the JSON envelope reports: the key actually handed to the
    # daemon, never the client's local session label.
    reported_project = engine_project
    try:
        # An engine older than the client's floor, or one that cannot say which
        # version it runs, is refused before the requested work is attempted.
        # A remote target is decided by the remote daemon's interface version,
        # never by the locally installed engine.
        if not daemon.is_remote:
            compat.confirm(engine)
        if operation == "command":
            result = daemon.command(params.get("argv") or [])
        else:
            result = daemon.call(operation, params)
        if command == "task":
            try:
                result = select_task(result, args.task_id)
            except EngineError as exc:
                # The daemon answered; finding the task in its answer failed.
                raise daemon.failure(exc.message, exc.payload, exc.returncode) from None
        if command == "use":
            session.save_project(args.key)
            reported_project = args.key
    except EngineError as exc:
        message = missing_engine_command(command, exc) or exc.message
        return _report_failure(
            command,
            engine_project,
            message,
            as_json,
            exc.returncode or 1,
            exc.payload,
        )

    if as_json:
        payload = {
            "command": command,
            "project": reported_project,
            "ok": True,
            "result": result,
        }
        print(json.dumps(payload, ensure_ascii=False))
    else:
        for line in render_human(result):
            print(line)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
