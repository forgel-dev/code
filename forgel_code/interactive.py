"""The interactive session of Forgel Code.

The owner writes sentences. The client hands one sentence to the daemon over
its published API through the client library, shows what the daemon answered,
and reads the task and release state from the daemon when the session opens,
while one of its requests runs and after every request, so what a request
produced is shown with it. The questions the daemon waits for, and its report
with no project set, are read while the owner waits as well, so both reach the
owner without a request of their own. It never calls a model, never reads a
project and never runs a check.

The session speaks the owner's language: its own wording exists in English,
Russian, French and Spanish, and the owner's sentence reaches the engine
unaltered so a model-composed answer arrives in that same language.
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, TextIO, Tuple

from . import __version__, commands, compat, config, markup, remote, screen, slash, stream
from .daemon import Daemon
from .editor import Composer
from .engine import Engine, EngineError
from .keys import Key, KeyDecoder, as_pasted
from .project import (
    FOLDER,
    NONE,
    SELECTION,
    UNKNOWN,
    project_key,
    resolve as resolve_project,
)
from .render import render_human
from .screen import (
    ACTION,
    ACTION_DONE,
    ACTION_FAILED,
    ACTION_NOT_COMPLETED,
    ACTION_STARTED,
    ACTIVITY,
    BLOCK_ROWS,
    DONE,
    FAILED,
    INTERRUPTED,
    LIVE,
    MAX_SECTION_ROWS,
    NOTICE,
    PROPOSAL,
    TEXT,
    Block,
    Composition,
    Item,
    LogPainter,
    ScreenPainter,
    cell_width,
    input_room,
    plain_lines,
    row_text,
)
from .session import Session
from .terminal import READ_TIMEOUT, Terminal
from .transcript import Transcript
from .work_feed import EVENT, FAILURE, RESET, SNAPSHOT, WorkFeed

# What the session prints while it waits for the owner.
PROMPT = "forgel> "

# The startup identity: an ASCII logo drawn from text characters alone and both
# product versions under it. The logo is small enough for an ordinary window; a
# window too narrow for it shows the compact wordmark instead, so the block is
# never a logo wrapped into noise.
LOGO = (
    "      .",
    "     / \\",
    "    / . \\",
    "   / / \\ \\",
    "  /_/   \\_\\",
)
COMPACT_LOGO = "FORGEL CODE"
PRODUCT_NAME = "Forgel Code"
ENGINE_VERSION_UNAVAILABLE = "Engine version unavailable"

# Failure codes that only repeat that an operation failed; the owner reads the
# message itself instead of the envelope's internal code.
GENERIC_FAILURE_CODES = frozenset(
    ["operation_failed", "operation_error", "malformed_reply"]
)


def failure_statement(exc: EngineError) -> str:
    """The readable statement of a failed request: what failed, not its envelope."""
    message = exc.message
    if message.startswith(("the Forgel daemon is unavailable", "the remote ")):
        return message
    payload = exc.payload if isinstance(exc.payload, dict) else {}
    error = payload.get("error")
    detail = payload.get("message")
    code = payload.get("code")
    if not isinstance(detail, str) or not detail.strip():
        if isinstance(error, dict):
            detail = error.get("message")
            code = code or error.get("code")
        elif isinstance(error, str):
            detail = error
    text = detail.strip() if isinstance(detail, str) else ""
    if not text:
        return message
    code_text = str(code).strip() if code else ""
    if (
        code_text
        and code_text not in GENERIC_FAILURE_CODES
        and code_text not in text
    ):
        return "%s: %s" % (code_text, text)
    return text


# How a request states the turns that came before the message being sent. The
# message itself comes first and unaltered; the earlier turns follow it in
# order, so an answer given after a restart relies on what was said before it.
CONTEXT_OPENING = "Earlier turns of this conversation, in order:"
CONTEXT_OWNER = "you: "
CONTEXT_AGENT = "agent: "
CONTEXT_ACTION = "action: "
CONTEXT_CHANGES = "proposes changes to: "
CONTEXT_LEFT_OUT = "%d earlier turn(s) of this conversation are not carried here."

# How much of the conversation one request carries. The engine receives a
# request as one process argument, and the operating system refuses such an
# argument beyond a fixed size, so the turns nearest the message are carried
# within a size every platform accepts and the count of the ones left out is
# stated: a long conversation never grows into a request the client cannot
# send, and the message itself always travels whole.
CONTEXT_BUDGET_BYTES = 96 * 1024
CONTEXT_ENVELOPE_BYTES = 256

# The width a captured stream is written at: not a screen, so a line of the
# session is one line of the output.
LOG_WIDTH = 100000

# Keys of an engine answer that are envelope, never part of the agent's reply.
META_KEYS = frozenset(["ok", "engine", "command", "args", "project"])

# Keys an engine answer may use for the collections the session shows.
TASK_KEYS = ("tasks", "items", "result")
# The fields of a task entry that may carry its requirements document and the
# release it belongs to. The engine's task data names them; the client reads
# them and never invents a document or a membership.
TASK_DOCUMENT_KEYS = (
    "requirements_document",
    "requirements_doc",
    "requirements_text",
    "requirements_markdown",
    "requirements_body",
    "requirements",
    "requirement",
    "task_requirements",
    "task_spec",
    "specification",
    "specification_text",
    "spec_text",
    "spec_markdown",
    "spec",
    "document_text",
    "document",
    "body",
    "content",
    "markdown",
)
TASK_RELEASE_FIELDS = (
    "release",
    "milestone",
    "release_id",
    "release_key",
    "release_version",
    "release_name",
    "current_release",
    "current_milestone",
    "in_current_release",
    "in_release",
    "current",
)
RELEASE_ID_FIELDS = (
    "id",
    "key",
    "version",
    "name",
    "title",
    "tag",
    "release",
    "release_id",
    "release_key",
    "release_version",
    "release_name",
    "milestone",
)
PLAN_KEYS = ("tasks", "plan", "steps", "items")
REPLY_KEYS = ("reply", "answer", "text", "message")
RELEASE_KEYS = ("release", "milestone", "status")

# The fields a release answer may use for the stage the release has reached.
RELEASE_STAGE_KEYS = ("release_stage", "stage", "step")

# The field a project snapshot and a release progress report carry the release's
# concrete stage in. The stage field beside it carries the recorded status of
# the work, which is not the stage the release has reached.
RELEASE_STAGE_FIELD = "release_stage"

# The fields a task entry and a task progress report carry the concrete stage
# the task is passing through in. The state fields beside them carry the task's
# coarse state, which is never stated as its stage.
TASK_STAGE_FIELD = "task_stage"
TASK_STAGE_FIELDS = (TASK_STAGE_FIELD, "stage", "step")

# How many tasks of a release are finished out of how many it has, as the
# engine reports it on the release record and on a project snapshot.
RELEASE_FINISHED_FIELDS = ("finished", "tasks_finished", "done")
RELEASE_TOTAL_FIELDS = ("total", "tasks_total")

# The name the owner reads for a release, in the order it is chosen: a
# readable name wins over a version or tag, and an identifier is the last
# resort, so the same release reads the same way whichever report names it.
RELEASE_NAME_FIELDS = (
    ("name", "title"),
    ("version", "tag"),
    ("id", "key", "release_id"),
)

# The states a task reports while it is being worked on, when it is finished
# and while it waits for its turn. A task in any other state — a failed or a
# cancelled one — is neither in progress, completed nor queued, so the section
# never counts it as any of them.
TASK_WORKING_STATES = frozenset(
    [
        "active",
        "executing",
        "in_progress",
        "processing",
        "review",
        "running",
        "start",
        "started",
        "working",
    ]
)
TASK_DONE_STATES = frozenset(
    ["accepted", "complete", "completed", "done", "finished", "succeeded", "success"]
)
TASK_QUEUED_STATES = frozenset(
    [
        "new",
        "pending",
        "planned",
        "queue",
        "queued",
        "ready",
        "scheduled",
        "todo",
        "waiting",
    ]
)

# What separates the parts of one row of the working-state section.
SECTION_SEPARATOR = " · "

# The rule that closes the daemon's own listing in the work area of no project,
# so the listing stays one whole block of its own beside the per-project rows.
# It opens with the corner that closes a frame, so the list reads as one block
# above the work rows and no row of the work below is taken for part of it.
LISTING_RULE = "└" + "─" * 9

# How often the state of the running work is read while a request runs, so the
# working-state section follows the work as it moves.
LIVE_STATE_INTERVAL = 0.4

# How often what the engine reports is read while the owner waits, so a question
# the agent needs decided and a daemon message reach the owner as they arrive.
IDLE_STATE_INTERVAL = 1.0

# How long a session the owner left waits for the work it stopped before it
# gives the terminal back. Work the session cannot stop, such as a command of
# the engine's own that has no interrupt handle, is given this long and no
# more, so leaving always ends the session however long that command takes.
LEAVING_GRACE = 2.0

LEAVE_WORDS = frozenset(
    [
        "exit",
        "quit",
        "leave",
        "bye",
        "logout",
        "выход",
        "выйти",
        "пока",
        "хватит",
        "конец",
        "завершить",
        "заверши сеанс",
    ]
)

# The keys that take the decision of a whole proposal, offered by the hint the
# session shows while it waits.
ACCEPT_KEYS = frozenset(["a"])
REJECT_KEYS = frozenset(["r"])

# Keys that keep working while a proposal waits for its decision: the dialog
# stays readable, and Ctrl+O shows the whole diff of every file.
DECISION_PASSTHROUGH_KEYS = frozenset(
    ["page-up", "page-down", "dialog-top", "dialog-bottom", "redraw", "action-details"]
)

# Keys the terminal itself acts on: it scrolls what the session wrote, so the
# session acts on none of them and writes nothing for them.
SCREEN_KEYS = frozenset(["page-up", "page-down", "dialog-top", "dialog-bottom"])

# Words that name key material. A label is one word or a compound name whose
# segments are joined by "_", "." or "-", and a compound label is
# secret-bearing when one of its segments is one of these words.
SECRET_WORDS = frozenset(
    [
        "token",
        "tokens",
        "secret",
        "secrets",
        "password",
        "passwords",
        "passwd",
        "passphrase",
        "passphrases",
        "apikey",
        "apikeys",
        "authorization",
        "bearer",
        "credential",
        "credentials",
        "key",
        "keys",
    ]
)

# Russian inflects its labels, so a Russian label is recognised by its stem.
SECRET_STEMS = ("парол", "секрет", "токен", "ключ")

# French and Spanish write their labels in their own words. They are compared
# without diacritics, so the accented and the unaccented spelling are one
# label, and in the plural as well as in the singular.
SECRET_WORDS_FOLDED = frozenset(
    [
        "cle",
        "cles",
        "clef",
        "clefs",
        "jeton",
        "jetons",
        "secret",
        "secrets",
        "clave",
        "claves",
        "contrasena",
        "contrasenas",
        "contrasenia",
        "contrasenias",
        "secreto",
        "secretos",
    ]
)

# A label may also be several words: French writes its password label that way.
SECRET_PHRASES = (
    ("mot", "de", "passe"),
    ("mots", "de", "passe"),
)

# An authorization scheme word stays visible; the credential after it does not.
AUTH_SCHEMES = frozenset(
    [
        "apikey",
        "aws4-hmac-sha256",
        "basic",
        "bearer",
        "digest",
        "hawk",
        "hmac",
        "jwt",
        "negotiate",
        "ntlm",
        "oauth",
        "oauth2",
        "scram-sha-1",
        "scram-sha-256",
        "sso",
    ]
)

# A word that carries a value to the word after it: ``the token is VALUE``.
COPULAS = frozenset(
    [
        "am",
        "are",
        "be",
        "been",
        "being",
        "can",
        "could",
        "did",
        "do",
        "does",
        "had",
        "has",
        "have",
        "is",
        "may",
        "might",
        "must",
        "shall",
        "should",
        "was",
        "were",
        "will",
        "would",
        "был",
        "была",
        "были",
        "было",
        "будет",
        "быть",
        "есть",
        "это",
    ]
)

# Function words and pronouns: a label followed by one of them never binds it.
FUNCTION_WORDS = frozenset(
    [
        "a",
        "about",
        "above",
        "after",
        "again",
        "against",
        "all",
        "also",
        "an",
        "and",
        "another",
        "any",
        "as",
        "at",
        "because",
        "before",
        "below",
        "between",
        "both",
        "but",
        "by",
        "down",
        "during",
        "each",
        "either",
        "else",
        "every",
        "few",
        "for",
        "from",
        "further",
        "here",
        "how",
        "however",
        "if",
        "in",
        "into",
        "it",
        "its",
        "just",
        "less",
        "many",
        "me",
        "more",
        "most",
        "much",
        "my",
        "neither",
        "never",
        "no",
        "nor",
        "not",
        "of",
        "off",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "out",
        "over",
        "own",
        "per",
        "please",
        "same",
        "she",
        "so",
        "some",
        "still",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "though",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "us",
        "very",
        "via",
        "we",
        "what",
        "when",
        "where",
        "whether",
        "which",
        "while",
        "who",
        "whom",
        "whose",
        "why",
        "with",
        "within",
        "without",
        "yet",
        "you",
        "your",
        "а",
        "без",
        "бы",
        "в",
        "вам",
        "вас",
        "весь",
        "во",
        "вот",
        "все",
        "вы",
        "где",
        "да",
        "даже",
        "для",
        "до",
        "его",
        "если",
        "же",
        "за",
        "здесь",
        "и",
        "из",
        "или",
        "им",
        "их",
        "к",
        "как",
        "ко",
        "когда",
        "кто",
        "ли",
        "между",
        "мы",
        "на",
        "над",
        "не",
        "него",
        "нет",
        "ни",
        "но",
        "о",
        "об",
        "однако",
        "он",
        "она",
        "они",
        "оно",
        "от",
        "перед",
        "по",
        "под",
        "после",
        "при",
        "про",
        "с",
        "со",
        "так",
        "там",
        "те",
        "тем",
        "то",
        "тоже",
        "только",
        "тот",
        "тут",
        "у",
        "уже",
        "что",
        "чтобы",
        "эта",
        "эти",
        "этот",
        "я",
    ]
)

# The function words French and Spanish write in ordinary prose. A label
# followed by one of them names the label instead of binding a value to it, so
# a sentence such as ``la clé du projet`` stays readable.
FRENCH_SPANISH_FUNCTION_WORDS = frozenset(
    [
        "al",
        "algo",
        "au",
        "aux",
        "avec",
        "car",
        "ce",
        "ces",
        "cet",
        "cette",
        "como",
        "con",
        "dans",
        "de",
        "del",
        "des",
        "du",
        "el",
        "elle",
        "elles",
        "ellos",
        "en",
        "es",
        "esa",
        "esas",
        "ese",
        "eso",
        "esos",
        "est",
        "esta",
        "estas",
        "este",
        "estos",
        "et",
        "fue",
        "ha",
        "han",
        "hasta",
        "il",
        "ils",
        "je",
        "la",
        "las",
        "le",
        "les",
        "leur",
        "lo",
        "los",
        "lui",
        "ma",
        "mais",
        "mes",
        "mi",
        "mis",
        "moi",
        "mon",
        "muy",
        "más",
        "ne",
        "ni",
        "nos",
        "notre",
        "nous",
        "o",
        "ou",
        "où",
        "par",
        "para",
        "pas",
        "pero",
        "por",
        "pour",
        "que",
        "qui",
        "sa",
        "se",
        "ser",
        "ses",
        "si",
        "sin",
        "sobre",
        "son",
        "sont",
        "su",
        "sur",
        "sus",
        "ta",
        "te",
        "tes",
        "toi",
        "ton",
        "tu",
        "tus",
        "un",
        "una",
        "uno",
        "unos",
        "unas",
        "vos",
        "votre",
        "vous",
        "y",
        "ya",
        "yo",
    ]
)
FUNCTION_WORDS = FUNCTION_WORDS | FRENCH_SPANISH_FUNCTION_WORDS

# Ordinary verbs and nouns that narrate work: a label followed by one of them
# reports on the label instead of binding a value to it.
NARRATIVE_WORDS = frozenset(
    [
        "active",
        "added",
        "available",
        "broken",
        "changed",
        "checked",
        "clean",
        "complete",
        "completed",
        "configured",
        "correct",
        "created",
        "current",
        "disabled",
        "done",
        "empty",
        "enabled",
        "expired",
        "failed",
        "fine",
        "found",
        "fresh",
        "generated",
        "given",
        "gone",
        "hidden",
        "invalid",
        "later",
        "loaded",
        "lost",
        "matching",
        "missing",
        "moved",
        "needed",
        "new",
        "next",
        "none",
        "old",
        "open",
        "passed",
        "pending",
        "present",
        "provided",
        "ready",
        "received",
        "removed",
        "renewed",
        "reported",
        "requested",
        "required",
        "reset",
        "rotated",
        "rotation",
        "saved",
        "scheduled",
        "selected",
        "sent",
        "set",
        "shown",
        "stale",
        "stored",
        "success",
        "unchanged",
        "updated",
        "uploaded",
        "used",
        "valid",
        "verified",
        "written",
        "wrong",
        "готов",
        "готова",
        "готово",
        "готовы",
        "запланирован",
        "изменен",
        "изменён",
        "истек",
        "истёк",
        "найден",
        "обновлен",
        "обновлён",
        "отправлен",
        "позже",
        "получен",
        "потерян",
        "проверен",
        "сброшен",
        "создан",
        "сохранен",
        "сохранён",
        "удален",
        "удалён",
        "установлен",
        "oublie",
        "oublié",
        "oubliee",
        "oubliée",
        "oublies",
        "oubliés",
        "olvidado",
        "olvidada",
        "olvidados",
        "olvidadas",
    ]
)

# Everyday prose: a label followed by one of these words is merely mentioned.
PROSE_WORDS = FUNCTION_WORDS | NARRATIVE_WORDS

# The one marker a hidden value turns into.
REDACTED = "[redacted]"

# A label is one word, or a compound name whose segments are joined by "_",
# "." or "-".
_LABEL_JOINERS = "._-"
# The joiners that keep a several-word secret label one label.
_JOINED_LABEL_JOINERS = "_-"
# Whitespace between a label and its value; a line break separates them too.
_WHITESPACE = " \t\r\n\f\v"
# Whitespace that keeps the line: a line break closes the clause.
_INLINE_WHITESPACE = " \t\r\f\v"
# Punctuation that closes a clause right after the word before it.
_CLAUSE_END = frozenset(",;.!?)]}>»\"'`")
# Quote characters that open a value and the character that closes it.
_QUOTE_PAIRS = {'"': '"', "'": "'", "`": "`", "«": "»"}
# Quote characters that dress a value; stripping them compares the bare word.
_QUOTES = "\"'`«»"
# A value never starts with punctuation that merely closes a clause.
_NOT_A_VALUE = frozenset(",;:!?)]}>»[")
# Brackets that may enclose the value written after an explicit separator; the
# whole run is hidden, the brackets included.
_VALUE_BRACKETS = {"[": "]"}
# Punctuation after a value closes the clause; it is not part of the value.
_TRAILING = frozenset(",;:!?.)]}>»\"'`")
# Characters that mark a bare word as key material rather than as prose.
VALUE_MARKS = "!@#$%^&*+=~/\\?"

# A setting name and a web address name where the model is configured, never
# key material: masking leaves them visible so the setting and the address an
# explanation names stay readable.
_SETTING_NAME = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+"
)
_WEB_ADDRESS_PREFIXES = ("http://", "https://")

# Letters only one of the two Latin languages of the session writes.
FRENCH_LETTERS = frozenset("àâçèêëîïôùûœ")
SPANISH_LETTERS = frozenset("áíñóú¿¡")

# Words characteristic of French and of Spanish. A word belonging to both
# languages, or to English, is left out, so one listed word is a signal.
FRENCH_WORDS = frozenset(
    [
        "affiche",
        "afficher",
        "affichez",
        "aide",
        "ainsi",
        "alors",
        "arrête",
        "arrêter",
        "arrêtez",
        "au",
        "aussi",
        "autre",
        "autres",
        "aux",
        "avec",
        "beaucoup",
        "bien",
        "bientôt",
        "bonjour",
        "car",
        "ce",
        "ces",
        "cet",
        "cette",
        "changer",
        "changez",
        "combien",
        "comment",
        "continuer",
        "continuez",
        "dans",
        "demain",
        "demande",
        "demander",
        "depuis",
        "des",
        "donc",
        "du",
        "elle",
        "elles",
        "encore",
        "ensemble",
        "est",
        "et",
        "état",
        "être",
        "fait",
        "faire",
        "faut",
        "fois",
        "il",
        "ils",
        "je",
        "lancer",
        "lancez",
        "le",
        "les",
        "lequel",
        "leur",
        "leurs",
        "lui",
        "ma",
        "maintenant",
        "mais",
        "merci",
        "mes",
        "mettre",
        "mon",
        "montre",
        "montrer",
        "montrez",
        "mot",
        "ne",
        "ni",
        "nos",
        "notre",
        "nous",
        "nouveau",
        "nouvelle",
        "où",
        "oui",
        "par",
        "parce",
        "pas",
        "pendant",
        "personne",
        "peu",
        "peut",
        "peux",
        "plus",
        "plusieurs",
        "pour",
        "pourquoi",
        "projet",
        "projets",
        "quand",
        "quel",
        "quelle",
        "quelles",
        "quels",
        "qui",
        "quoi",
        "refuse",
        "refuser",
        "refusez",
        "reprendre",
        "reprise",
        "retravailler",
        "revoir",
        "réessayer",
        "réessayez",
        "rien",
        "sans",
        "savoir",
        "se",
        "selon",
        "ses",
        "sont",
        "sous",
        "souvent",
        "sur",
        "ta",
        "tant",
        "te",
        "tel",
        "telle",
        "terminer",
        "tes",
        "toi",
        "ton",
        "toujours",
        "tous",
        "tout",
        "toute",
        "toutes",
        "très",
        "trop",
        "tâche",
        "tâches",
        "un",
        "une",
        "vais",
        "veux",
        "veut",
        "voici",
        "voir",
        "vois",
        "vos",
        "votre",
        "voudrais",
        "vous",
    ]
)

SPANISH_WORDS = frozenset(
    [
        "ahora",
        "allí",
        "aquí",
        "así",
        "ayuda",
        "ayer",
        "buenas",
        "buenos",
        "cambiar",
        "cambie",
        "compruebe",
        "con",
        "cuando",
        "cuánto",
        "cuál",
        "del",
        "después",
        "días",
        "dónde",
        "ejecute",
        "el",
        "entonces",
        "esa",
        "esas",
        "ese",
        "eso",
        "esos",
        "esta",
        "estas",
        "este",
        "estos",
        "está",
        "están",
        "favor",
        "gracias",
        "hasta",
        "hay",
        "haz",
        "hecho",
        "hola",
        "hoy",
        "lance",
        "lanzar",
        "luego",
        "mañana",
        "menos",
        "mostrar",
        "muestre",
        "mucho",
        "muy",
        "más",
        "nada",
        "ninguna",
        "ninguno",
        "noche",
        "nosotras",
        "nosotros",
        "nunca",
        "para",
        "pero",
        "petición",
        "por",
        "porque",
        "proyecto",
        "proyectos",
        "puede",
        "puedes",
        "puedo",
        "qué",
        "quién",
        "rechace",
        "rechazar",
        "reintentar",
        "reintente",
        "salir",
        "sesión",
        "siempre",
        "siguiente",
        "solicitud",
        "sí",
        "también",
        "tardes",
        "tarea",
        "tareas",
        "tengo",
        "tiene",
        "tienes",
        "todo",
        "todos",
        "trabajo",
        "usted",
        "ustedes",
        "ver",
        "versión",
        "vez",
        "ya",
        "yo",
    ]
)

# Action words that also signal the owner's language, so an ordinary message
# using one of them is answered in that language even when every other word
# belongs to both Latin languages at once.
FRENCH_WORDS = FRENCH_WORDS | frozenset(
    ["créer", "cree", "définir", "definis", "définis", "changer", "configurer"]
)
SPANISH_WORDS = SPANISH_WORDS | frozenset(
    [
        "asignar",
        "clave",
        "crea",
        "crear",
        "nueva",
        "nuevas",
        "nuevo",
        "nuevos",
    ]
)

# The elided words of French: ``l'état``, ``qu'il``, ``c'est``. English
# contractions elide a whole word that is never one of these.
FRENCH_ELISIONS = frozenset(
    ["c", "d", "j", "jusqu", "l", "lorsqu", "m", "n", "puisqu", "qu", "s", "t"]
)
APOSTROPHES = "'’"

# The session's own wording, in every language it speaks. The set of sentences
# is the same in all four: a key is never missing from one of them.
MESSAGES = {
    "project": {
        "en": "project: %s",
        "ru": "проект: %s",
        "fr": "projet : %s",
        "es": "proyecto: %s",
    },
    "project_selected": {
        "en": "project: %s (your own selection)",
        "ru": "проект: %s (ваш собственный выбор)",
        "fr": "projet : %s (votre propre sélection)",
        "es": "proyecto: %s (su propia selección)",
    },
    "project_from_folder": {
        "en": "project: %s (from the startup folder)",
        "ru": "проект: %s (из папки запуска)",
        "fr": "projet : %s (depuis le dossier de démarrage)",
        "es": "proyecto: %s (desde la carpeta de inicio)",
    },
    "project_none": {
        "en": "project: none (no project is set)",
        "ru": "проект: нет (проект не задан)",
        "fr": "projet : aucun (aucun projet n'est défini)",
        "es": "proyecto: ninguno (no hay ningún proyecto definido)",
    },
    "project_unknown": {
        "en": "the active project could not be determined",
        "ru": "не удалось определить активный проект",
        "fr": "le projet actif n'a pas pu être déterminé",
        "es": "no se pudo determinar el proyecto activo",
    },
    "project_folder_unreadable": {
        "en": "the startup folder could not be consulted: %s",
        "ru": "папку запуска не удалось прочитать: %s",
        "fr": "le dossier de démarrage n'a pas pu être consulté : %s",
        "es": "no se pudo consultar la carpeta de inicio: %s",
    },
    "tasks": {
        "en": "tasks:",
        "ru": "задачи:",
        "fr": "tâches :",
        "es": "tareas:",
    },
    "tasks_empty": {
        "en": "(no tasks)",
        "ru": "(задач нет)",
        "fr": "(aucune tâche)",
        "es": "(no hay tareas)",
    },
    "release": {
        "en": "release: %s",
        "ru": "релиз: %s",
        "fr": "publication : %s",
        "es": "publicación: %s",
    },
    "release_unknown": {
        "en": "unknown",
        "ru": "неизвестно",
        "fr": "inconnue",
        "es": "desconocida",
    },
    "section_working": {
        "en": "in progress: %s",
        "ru": "в работе: %s",
        "fr": "en cours : %s",
        "es": "en curso: %s",
    },
    "section_failed": {
        "en": "failed: %s",
        "ru": "не выполнено: %s",
        "fr": "échec : %s",
        "es": "falló: %s",
    },
    "section_interrupted": {
        "en": "interrupted: %s",
        "ru": "прервано: %s",
        "fr": "interrompu : %s",
        "es": "interrumpido: %s",
    },
    "section_failed_alone": {
        "en": "the work failed",
        "ru": "работа не выполнена",
        "fr": "le travail a échoué",
        "es": "el trabajo falló",
    },
    "section_interrupted_alone": {
        "en": "the work was interrupted",
        "ru": "работа прервана",
        "fr": "le travail a été interrompu",
        "es": "el trabajo se interrumpió",
    },
    "section_stage": {
        "en": "release stage: %s",
        "ru": "этап релиза: %s",
        "fr": "étape de publication : %s",
        "es": "etapa de la publicación: %s",
    },
    "activity_task_change": {
        "en": "task %s: %s → %s",
        "ru": "задача %s: %s → %s",
        "fr": "tâche %s : %s → %s",
        "es": "tarea %s: %s → %s",
    },
    "activity_task_stage": {
        "en": "task %s: stage %s → %s",
        "ru": "задача %s: этап %s → %s",
        "fr": "tâche %s : étape %s → %s",
        "es": "tarea %s: etapa %s → %s",
    },
    "activity_task_state": {
        "en": "task %s: %s",
        "ru": "задача %s: %s",
        "fr": "tâche %s : %s",
        "es": "tarea %s: %s",
    },
    "section_completed": {
        "en": "completed %d, last: %s",
        "ru": "завершено %d, последняя: %s",
        "fr": "terminé %d, dernier : %s",
        "es": "completadas %d, última: %s",
    },
    "section_queued": {
        "en": "queued %d, next: %s",
        "ru": "в очереди %d, следующая: %s",
        "fr": "en attente %d, prochaine : %s",
        "es": "en cola %d, siguiente: %s",
    },
    "section_empty": {
        "en": "no task in progress, nothing completed and nothing queued",
        "ru": "нет задачи в работе, ничего не завершено и ничего не в очереди",
        "fr": "aucune tâche en cours, rien de terminé et rien en attente",
        "es": "ninguna tarea en curso, nada completado y nada en cola",
    },
    "stage_planning": {
        "en": "planning the work",
        "ru": "планирование работы",
        "fr": "planification du travail",
        "es": "planificación del trabajo",
    },
    "stage_requirements": {
        "en": "writing the requirements",
        "ru": "написание требований",
        "fr": "rédaction des exigences",
        "es": "redacción de los requisitos",
    },
    "stage_coding": {
        "en": "coding",
        "ru": "написание кода",
        "fr": "écriture du code",
        "es": "escritura del código",
    },
    "stage_verification": {
        "en": "quality verification",
        "ru": "проверка качества",
        "fr": "vérification de la qualité",
        "es": "verificación de la calidad",
    },
    "stage_review": {
        "en": "review",
        "ru": "рецензирование",
        "fr": "revue",
        "es": "revisión",
    },
    "stage_execution": {
        "en": "carrying out the work",
        "ru": "выполнение работы",
        "fr": "réalisation du travail",
        "es": "realización del trabajo",
    },
    "stage_audit": {
        "en": "auditing the release",
        "ru": "аудит релиза",
        "fr": "audit de la publication",
        "es": "auditoría de la publicación",
    },
    "stage_finalization": {
        "en": "finalizing the release",
        "ru": "завершение релиза",
        "fr": "finalisation de la publication",
        "es": "finalización de la publicación",
    },
    "block_project": {
        "en": "project: %s",
        "ru": "проект: %s",
        "fr": "projet : %s",
        "es": "proyecto: %s",
    },
    "block_no_project": {
        "en": "none (no project is set)",
        "ru": "нет (проект не задан)",
        "fr": "aucun (aucun projet n'est défini)",
        "es": "ninguno (no hay ningún proyecto definido)",
    },
    "block_no_project_note": {
        "en": "no project is set",
        "ru": "проект не задан",
        "fr": "aucun projet n'est défini",
        "es": "no hay ningún proyecto definido",
    },
    "block_project_unknown": {
        "en": "the active project could not be determined",
        "ru": "не удалось определить активный проект",
        "fr": "le projet actif n'a pas pu être déterminé",
        "es": "no se pudo determinar el proyecto activo",
    },
    "block_release": {
        "en": "release: %s",
        "ru": "релиз: %s",
        "fr": "publication : %s",
        "es": "publicación: %s",
    },
    "block_stage": {
        "en": "stage: %s",
        "ru": "этап: %s",
        "fr": "étape : %s",
        "es": "etapa: %s",
    },
    "block_tasks": {
        "en": "tasks: %d of %d finished",
        "ru": "задачи: %d из %d завершено",
        "fr": "tâches : %d sur %d terminées",
        "es": "tareas: %d de %d terminadas",
    },
    "block_no_release": {
        "en": "no release under way",
        "ru": "релиз не выполняется",
        "fr": "aucune publication en cours",
        "es": "ninguna publicación en curso",
    },
    "block_task": {
        "en": "task: %s",
        "ru": "задача: %s",
        "fr": "tâche : %s",
        "es": "tarea: %s",
    },
    "block_no_task": {
        "en": "no task under way",
        "ru": "задача не выполняется",
        "fr": "aucune tâche en cours",
        "es": "ninguna tarea en curso",
    },
    "left": {
        "en": "session ended",
        "ru": "сеанс завершён",
        "fr": "session terminée",
        "es": "sesión terminada",
    },
    "failure": {
        "en": "failed: the engine did not complete the request.",
        "ru": "не удалось: движок не выполнил запрос.",
        "fr": "échec : le moteur n'a pas terminé la demande.",
        "es": "fallo: el motor no completó la solicitud.",
    },
    "engine_quote": {
        "en": 'the engine said: "%s"',
        "ru": "движок ответил: «%s»",
        "fr": "le moteur a répondu : « %s »",
        "es": "el motor respondió: «%s»",
    },
    "next_step": {
        "en": (
            "next step: the session is still open. Check the engine with "
            "`forgel-code status` and send the request again."
        ),
        "ru": (
            "дальше: сеанс продолжается. Проверьте движок командой "
            "`forgel-code status` и повторите запрос."
        ),
        "fr": (
            "étape suivante : la session reste ouverte. Vérifiez le moteur avec "
            "`forgel-code status` et renvoyez la demande."
        ),
        "es": (
            "siguiente paso: la sesión sigue abierta. Compruebe el motor con "
            "`forgel-code status` y envíe la solicitud de nuevo."
        ),
    },
    "no_reply": {
        "en": "(the engine sent no reply)",
        "ru": "(движок не прислал ответа)",
        "fr": "(le moteur n'a pas envoyé de réponse)",
        "es": "(el motor no envió ninguna respuesta)",
    },
    "dialog": {
        "en": "dialog",
        "ru": "диалог",
        "fr": "dialogue",
        "es": "diálogo",
    },
    "answer": {
        "en": "answer",
        "ru": "ответ",
        "fr": "réponse",
        "es": "respuesta",
    },
    "state": {
        "en": "state",
        "ru": "состояние",
        "fr": "état",
        "es": "estado",
    },
    "you": {
        "en": "you",
        "ru": "вы",
        "fr": "vous",
        "es": "usted",
    },
    "result": {
        "en": "result:",
        "ru": "результат:",
        "fr": "résultat :",
        "es": "resultado:",
    },
    "interrupted": {
        "en": "(interrupted, the shown part stays)",
        "ru": "(прервано, показанная часть остаётся)",
        "fr": "(interrompu, la partie affichée reste)",
        "es": "(interrumpido, la parte mostrada permanece)",
    },
    "earlier_left_out": {
        "en": (
            "note: %d earlier turn(s) of this conversation are not carried with "
            "this message."
        ),
        "ru": (
            "примечание: в этом запросе не передано более ранних ходов "
            "разговора: %d."
        ),
        "fr": (
            "note : %d tour(s) plus ancien(s) de cette conversation ne sont pas "
            "transmis avec ce message."
        ),
        "es": (
            "nota: %d turno(s) anterior(es) de esta conversación no se envían "
            "con este mensaje."
        ),
    },
    "state_idle": {
        "en": "state: ready for the next message",
        "ru": "состояние: готов к следующему запросу",
        "fr": "état : prêt pour le message suivant",
        "es": "estado: listo para el siguiente mensaje",
    },
    "state_working": {
        "en": "state: the agent is working, the answer arrives as it is written",
        "ru": "состояние: агент работает, ответ появляется по мере написания",
        "fr": "état : l'agent travaille, la réponse arrive au fil de l'écriture",
        "es": "estado: el agente trabaja, la respuesta llega mientras se escribe",
    },
    "indicator_generic": {
        "en": "current action: working on the request",
        "ru": "текущее действие: работа над запросом",
        "fr": "action en cours : traitement de la demande",
        "es": "acción actual: procesando la solicitud",
    },
    "indicator_action": {
        "en": "current action: %s",
        "ru": "текущее действие: %s",
        "fr": "action en cours : %s",
        "es": "acción actual: %s",
    },
    "state_queued": {
        "en": "state: %d more message(s) accepted, waiting for the engine",
        "ru": "состояние: принято ещё запросов: %d, ждём движок",
        "fr": "état : %d message(s) de plus accepté(s), en attente du moteur",
        "es": "estado: %d mensaje(s) más aceptado(s), esperando al motor",
    },
    "accepted_message": {
        "en": "accepted: %s",
        "ru": "принято: %s",
        "fr": "accepté : %s",
        "es": "aceptado: %s",
    },
    "above": {
        "en": "… %d earlier lines (End returns to the newest)",
        "ru": "… выше строк: %d (End возвращает к новому)",
        "fr": "… %d lignes plus haut (Fin revient au plus récent)",
        "es": "… %d líneas antes (Fin vuelve a lo más reciente)",
    },
    "failed": {
        "en": "(the answer failed)",
        "ru": "(ответ не удался)",
        "fr": "(la réponse a échoué)",
        "es": "(la respuesta falló)",
    },
    "action_outcome_started": {
        "en": "running",
        "ru": "выполняется",
        "fr": "en cours",
        "es": "en curso",
    },
    "action_outcome_done": {
        "en": "done",
        "ru": "готово",
        "fr": "terminé",
        "es": "terminado",
    },
    "action_outcome_failed": {
        "en": "failed",
        "ru": "ошибка",
        "fr": "échec",
        "es": "falló",
    },
    "action_outcome_not_completed": {
        "en": "not completed",
        "ru": "не завершено",
        "fr": "non terminé",
        "es": "sin terminar",
    },
    "action_unknown": {
        "en": "(unnamed action)",
        "ru": "(действие без названия)",
        "fr": "(action sans nom)",
        "es": "(acción sin nombre)",
    },
    "action_target": {
        "en": "target:",
        "ru": "цель:",
        "fr": "cible :",
        "es": "objetivo:",
    },
    "action_progress": {
        "en": "progress:",
        "ru": "ход:",
        "fr": "progression :",
        "es": "progreso:",
    },
    "action_retry": {
        "en": "retry of %s",
        "ru": "повтор %s",
        "fr": "reprise de %s",
        "es": "repetición de %s",
    },
    "action_stage": {
        "en": "stage %s",
        "ru": "этап %s",
        "fr": "étape %s",
        "es": "etapa %s",
    },
    "action_release": {
        "en": "release %s",
        "ru": "релиз %s",
        "fr": "publication %s",
        "es": "publicación %s",
    },
    "action_task": {
        "en": "task %s",
        "ru": "задача %s",
        "fr": "tâche %s",
        "es": "tarea %s",
    },
    "action_project": {
        "en": "project %s",
        "ru": "проект %s",
        "fr": "projet %s",
        "es": "proyecto %s",
    },
    "actions_unfinished": {
        "en": (
            "the actions above did not complete: the request ended before they "
            "reported an outcome. The session is still open; send the request "
            "again to continue."
        ),
        "ru": (
            "действия выше не завершились: запрос закончился раньше, чем они "
            "сообщили результат. Сеанс продолжается; отправьте запрос снова, "
            "чтобы продолжить."
        ),
        "fr": (
            "les actions ci-dessus ne sont pas terminées : la demande s'est "
            "arrêtée avant qu'elles ne signalent un résultat. La session reste "
            "ouverte ; renvoyez la demande pour continuer."
        ),
        "es": (
            "las acciones anteriores no terminaron: la solicitud acabó antes de "
            "que informaran de un resultado. La sesión sigue abierta; envíe la "
            "solicitud de nuevo para continuar."
        ),
    },
    "proposal_title": {
        "en": "proposed changes",
        "ru": "предлагаемые изменения",
        "fr": "modifications proposées",
        "es": "cambios propuestos",
    },
    "proposal_summary": {
        "en": "%d file(s), +%d / -%d lines",
        "ru": "файлов: %d, строк +%d / -%d",
        "fr": "fichiers : %d, lignes +%d / -%d",
        "es": "archivos: %d, líneas +%d / -%d",
    },
    "proposal_file_counts": {
        "en": "+%d / -%d",
        "ru": "+%d / -%d",
        "fr": "+%d / -%d",
        "es": "+%d / -%d",
    },
    "proposal_total": {
        "en": "total: %d file(s), +%d / -%d lines",
        "ru": "итого: файлов: %d, строк +%d / -%d",
        "fr": "total : fichiers : %d, lignes +%d / -%d",
        "es": "total: archivos: %d, líneas +%d / -%d",
    },
    "proposal_hidden": {
        "en": "… %d more line(s) not shown (Ctrl+O shows them)",
        "ru": "… не показано строк: %d (Ctrl+O покажет их)",
        "fr": "… %d ligne(s) de plus non affichée(s) (Ctrl+O les affiche)",
        "es": "… %d línea(s) más sin mostrar (Ctrl+O las muestra)",
    },
    "proposal_all_shown": {
        "en": "… all %d line(s) shown",
        "ru": "… показаны все строки: %d",
        "fr": "… toutes les %d ligne(s) sont affichées",
        "es": "… se muestran las %d línea(s)",
    },
    "proposal_missing": {
        "en": "(this file's change cannot be shown: %s)",
        "ru": "(изменение этого файла нельзя показать: %s)",
        "fr": "(la modification de ce fichier ne peut pas être affichée : %s)",
        "es": "(el cambio de este archivo no se puede mostrar: %s)",
    },
    "proposal_missing_generic": {
        "en": "the agent gave no lines this session can read",
        "ru": "движок не прислал строк, которые можно прочитать",
        "fr": "le moteur n'a envoyé aucune ligne lisible",
        "es": "el motor no envió líneas legibles",
    },
    "proposal_unnamed": {
        "en": "(file name not given)",
        "ru": "(имя файла не указано)",
        "fr": "(nom du fichier non fourni)",
        "es": "(no se indicó el nombre del archivo)",
    },
    "state_deciding": {
        "en": "state: waiting for your decision on %d file(s)",
        "ru": "состояние: ждём вашего решения по файлам: %d",
        "fr": "état : en attente de votre décision sur %d fichier(s)",
        "es": "estado: esperando su decisión sobre %d archivo(s)",
    },
    "decision_hint": {
        "en": (
            "decide: a — accept, r — reject, Esc — leave it undecided. Nothing "
            "is applied before your decision, and Ctrl+O shows the whole diff."
        ),
        "ru": (
            "решение: a — принять, r — отклонить, Esc — оставить без решения. До "
            "решения ничего не применяется, а Ctrl+O показывает весь дифф."
        ),
        "fr": (
            "décision : a — accepter, r — refuser, Échap — laisser sans "
            "décision. Rien n'est appliqué avant votre décision, et Ctrl+O "
            "affiche tout le diff."
        ),
        "es": (
            "decisión: a — aceptar, r — rechazar, Esc — dejarlo sin decidir. No "
            "se aplica nada antes de su decisión, y Ctrl+O muestra todo el diff."
        ),
    },
    "decision_accepted": {
        "en": "accepted: %d file(s) — the agent may now apply this change.",
        "ru": "принято: файлов: %d — агент может применить это изменение.",
        "fr": "accepté : %d fichier(s) — l'agent peut maintenant appliquer cette modification.",
        "es": "aceptado: %d archivo(s) — el agente puede aplicar ahora este cambio.",
    },
    "decision_rejected": {
        "en": "rejected: %d file(s) — nothing was applied.",
        "ru": "отклонено: файлов: %d — ничего не применено.",
        "fr": "refusé : %d fichier(s) — rien n'a été appliqué.",
        "es": "rechazado: %d archivo(s) — no se aplicó nada.",
    },
    "decision_cancelled": {
        "en": (
            "nothing was applied: the proposal was left undecided and the "
            "session is still open for the next request."
        ),
        "ru": (
            "ничего не применено: запрос оставлен без решения, сеанс продолжается "
            "и готов к следующему запросу."
        ),
        "fr": (
            "rien n'a été appliqué : la proposition est restée sans décision et "
            "la session reste ouverte pour la demande suivante."
        ),
        "es": (
            "no se aplicó nada: la propuesta quedó sin decidir y la sesión sigue "
            "abierta para la siguiente solicitud."
        ),
    },
    "decision_ended": {
        "en": (
            "nothing was applied: the proposal was left undecided because the "
            "session ended."
        ),
        "ru": (
            "ничего не применено: предложение осталось без решения, потому что "
            "сеанс завершён."
        ),
        "fr": (
            "rien n'a été appliqué : la proposition est restée sans décision "
            "parce que la session s'est terminée."
        ),
        "es": (
            "no se aplicó nada: la propuesta quedó sin decidir porque la sesión "
            "terminó."
        ),
    },
    "decision_gone": {
        "en": "the agent is no longer waiting for it",
        "ru": "агент уже не ждёт его",
        "fr": "l'agent ne l'attend plus",
        "es": "el agente ya no lo espera",
    },
    "decision_undelivered": {
        "en": (
            "the decision could not be delivered: %s. The proposal is not "
            "accepted and nothing was applied; the session is still open, so "
            "send the request again."
        ),
        "ru": (
            "решение не удалось передать: %s. Запрос не принят, ничего не "
            "применено; сеанс продолжается, поэтому отправьте запрос снова."
        ),
        "fr": (
            "la décision n'a pas pu être transmise : %s. La proposition n'est pas "
            "acceptée et rien n'a été appliqué ; la session reste ouverte, "
            "renvoyez la demande."
        ),
        "es": (
            "la decisión no se pudo entregar: %s. La propuesta no se acepta y no "
            "se aplicó nada; la sesión sigue abierta, así que envíe la solicitud "
            "de nuevo."
        ),
    },
    "decision_error_undecided": {
        "en": (
            "the agent answered with an error while the proposal waited for your "
            "decision, so nothing was applied. The session is still open; send "
            "the request again to continue."
        ),
        "ru": (
            "движок ответил ошибкой, пока запрос ждал вашего решения, поэтому "
            "ничего не применено. Сеанс продолжается; отправьте запрос снова, "
            "чтобы продолжить."
        ),
        "fr": (
            "le moteur a répondu par une erreur pendant que la proposition "
            "attendait votre décision, donc rien n'a été appliqué. La session "
            "reste ouverte ; renvoyez la demande pour continuer."
        ),
        "es": (
            "el motor respondió con un error mientras la propuesta esperaba su "
            "decisión, así que no se aplicó nada. La sesión sigue abierta; envíe "
            "la solicitud de nuevo para continuar."
        ),
    },
    "decision_error_after": {
        "en": (
            "the agent answered with an error after your decision, so nothing was "
            "applied. The session is still open; send the request again to "
            "continue."
        ),
        "ru": (
            "движок ответил ошибкой после вашего решения, поэтому ничего не "
            "применено. Сеанс продолжается; отправьте запрос снова, чтобы "
            "продолжить."
        ),
        "fr": (
            "le moteur a répondu par une erreur après votre décision, donc rien "
            "n'a été appliqué. La session reste ouverte ; renvoyez la demande "
            "pour continuer."
        ),
        "es": (
            "el motor respondió con un error después de su decisión, así que no "
            "se aplicó nada. La sesión sigue abierta; envíe la solicitud de nuevo "
            "para continuar."
        ),
    },
    "question_title": {
        "en": "question from the agent",
        "ru": "вопрос от агента",
        "fr": "question de l'agent",
        "es": "pregunta del agente",
    },
    "question_count": {
        "en": "%d of %d · %d still waiting",
        "ru": "%d из %d · ещё ждут: %d",
        "fr": "%d sur %d · %d en attente",
        "es": "%d de %d · %d en espera",
    },
    "question_multiple": {
        "en": "several answers allowed",
        "ru": "можно выбрать несколько ответов",
        "fr": "plusieurs réponses possibles",
        "es": "se permiten varias respuestas",
    },
    "question_free": {
        "en": "your own answer: %s",
        "ru": "свой ответ: %s",
        "fr": "votre propre réponse : %s",
        "es": "su propia respuesta: %s",
    },
    "question_free_empty": {
        "en": "(type it here)",
        "ru": "(напишите здесь)",
        "fr": "(écrivez-la ici)",
        "es": "(escríbala aquí)",
    },
    "question_required": {
        "en": (
            "nothing was sent: check at least one option or type your own answer."
        ),
        "ru": (
            "ничего не отправлено: отметьте хотя бы один вариант или напишите "
            "свой ответ."
        ),
        "fr": (
            "rien n'a été envoyé : cochez au moins une option ou écrivez votre "
            "propre réponse."
        ),
        "es": (
            "no se envió nada: marque al menos una opción o escriba su propia "
            "respuesta."
        ),
    },
    "question_hint": {
        "en": "↑/↓ choose · enter confirm · esc leave it unanswered",
        "ru": "↑/↓ — выбор · enter — подтвердить · esc — оставить без ответа",
        "fr": "↑/↓ choisir · entrée confirmer · échap laisser sans réponse",
        "es": "↑/↓ elegir · enter confirmar · esc dejar sin respuesta",
    },
    "question_hint_multiple": {
        "en": "↑/↓ move · tab check · enter confirm · esc leave it unanswered",
        "ru": (
            "↑/↓ — переход · tab — отметить · enter — подтвердить · "
            "esc — оставить без ответа"
        ),
        "fr": (
            "↑/↓ se déplacer · tab cocher · entrée confirmer · "
            "échap laisser sans réponse"
        ),
        "es": (
            "↑/↓ moverse · tab marcar · enter confirmar · "
            "esc dejar sin respuesta"
        ),
    },
    "suggest_none": {
        "en": "no command begins with this text",
        "ru": "ни одна команда не начинается с этого текста",
        "fr": "aucune commande ne commence par ce texte",
        "es": "ningún comando empieza por este texto",
    },
    "question_taken": {
        "en": "answer taken: %s — %s",
        "ru": "ответ принят: %s — %s",
        "fr": "réponse prise en compte : %s — %s",
        "es": "respuesta recibida: %s — %s",
    },
    "question_undelivered": {
        "en": (
            "the answer could not be delivered: the agent is no longer waiting for "
            "it. Nothing was sent, so the question still waits for an answer."
        ),
        "ru": (
            "ответ не удалось передать: агент его уже не ждёт. Ничего не "
            "отправлено, поэтому вопрос по-прежнему ждёт ответа."
        ),
        "fr": (
            "la réponse n'a pas pu être transmise : l'agent ne l'attend plus. Rien "
            "n'a été envoyé, la question attend donc toujours une réponse."
        ),
        "es": (
            "la respuesta no se pudo entregar: el agente ya no la espera. No se "
            "envió nada, así que la pregunta sigue esperando una respuesta."
        ),
    },
    "question_left": {
        "en": (
            "the question was left unanswered: nothing was sent and the session is "
            "still open for the next request."
        ),
        "ru": (
            "вопрос оставлен без ответа: ничего не отправлено, сеанс продолжается "
            "и готов к следующему запросу."
        ),
        "fr": (
            "la question est restée sans réponse : rien n'a été envoyé et la "
            "session reste ouverte pour la demande suivante."
        ),
        "es": (
            "la pregunta quedó sin respuesta: no se envió nada y la sesión sigue "
            "abierta para la solicitud siguiente."
        ),
    },
    "question_ended": {
        "en": "the session ended with the question unanswered: nothing was sent.",
        "ru": "сеанс завершён, вопрос остался без ответа: ничего не отправлено.",
        "fr": (
            "la session s'est terminée avec la question sans réponse : rien n'a "
            "été envoyé."
        ),
        "es": "la sesión terminó con la pregunta sin respuesta: no se envió nada.",
    },
    "question_error_undecided": {
        "en": (
            "the agent answered with an error while the question waited for your "
            "answer, so nothing was sent. The session is still open; send the "
            "request again to continue."
        ),
        "ru": (
            "движок ответил ошибкой, пока вопрос ждал вашего ответа, поэтому "
            "ничего не отправлено. Сеанс продолжается; отправьте запрос снова, "
            "чтобы продолжить."
        ),
        "fr": (
            "le moteur a répondu par une erreur pendant que la question attendait "
            "votre réponse, donc rien n'a été envoyé. La session reste ouverte ; "
            "renvoyez la demande pour continuer."
        ),
        "es": (
            "el motor respondió con un error mientras la pregunta esperaba su "
            "respuesta, así que no se envió nada. La sesión sigue abierta; envíe "
            "la solicitud de nuevo para continuar."
        ),
    },
    "state_answering": {
        "en": "state: waiting for your answer to %d question(s)",
        "ru": "состояние: ждём вашего ответа на вопросов: %d",
        "fr": "état : en attente de votre réponse à %d question(s)",
        "es": "estado: esperando su respuesta a %d pregunta(s)",
    },
    "task_list_title": {
        "en": "tasks",
        "ru": "задачи",
        "fr": "tâches",
        "es": "tareas",
    },
    "task_list_hint": {
        "en": "↑/↓ move · enter open task · esc close list",
        "ru": "↑/↓ — переход · enter — открыть задачу · esc — закрыть список",
        "fr": "↑/↓ se déplacer · entrée ouvrir la tâche · échap fermer la liste",
        "es": "↑/↓ moverse · enter abrir tarea · esc cerrar la lista",
    },
    "task_detail_hint": {
        "en": "↑/↓ scroll · esc back to the list",
        "ru": "↑/↓ — прокрутка · esc — назад к списку",
        "fr": "↑/↓ défiler · échap revenir à la liste",
        "es": "↑/↓ desplazar · esc volver a la lista",
    },
    "task_list_empty": {
        "en": "no tasks in the current release",
        "ru": "в текущем релизе нет задач",
        "fr": "aucune tâche dans la publication en cours",
        "es": "no hay tareas en la publicación actual",
    },
    "task_no_release": {
        "en": "there is no current release",
        "ru": "текущего релиза нет",
        "fr": "aucune publication en cours",
        "es": "no hay publicación actual",
    },
    "task_detail_name": {
        "en": "name",
        "ru": "название",
        "fr": "nom",
        "es": "nombre",
    },
    "task_detail_status": {
        "en": "status",
        "ru": "статус",
        "fr": "statut",
        "es": "estado",
    },
    "task_detail_requirements": {
        "en": "requirements document",
        "ru": "документ требований",
        "fr": "document d'exigences",
        "es": "documento de requisitos",
    },
    "task_no_document": {
        "en": "no requirements document is available",
        "ru": "документ с требованиями недоступен",
        "fr": "aucun document d'exigences n'est disponible",
        "es": "no hay documento de requisitos disponible",
    },
    "task_active": {
        "en": "active",
        "ru": "активна",
        "fr": "active",
        "es": "activa",
    },
    "config_value_unset": {
        "en": "(not set)",
        "ru": "(не задано)",
        "fr": "(non défini)",
        "es": "(no definido)",
    },
    "config_setting_line": {
        "en": "%s = %s (source: %s)",
        "ru": "%s = %s (источник: %s)",
        "fr": "%s = %s (source : %s)",
        "es": "%s = %s (origen: %s)",
    },
    "config_description": {
        "en": "description: %s",
        "ru": "описание: %s",
        "fr": "description : %s",
        "es": "descripción: %s",
    },
    "config_meta": {
        "en": "scope: %s; secret: %s; restart: %s",
        "ru": "область: %s; секрет: %s; перезапуск: %s",
        "fr": "portée : %s ; secret : %s ; redémarrage : %s",
        "es": "ámbito: %s; secreto: %s; reinicio: %s",
    },
    "config_yes": {
        "en": "yes",
        "ru": "да",
        "fr": "oui",
        "es": "sí",
    },
    "config_no": {
        "en": "no",
        "ru": "нет",
        "fr": "non",
        "es": "no",
    },
    "config_override": {
        "en": "overridden from the environment",
        "ru": "переопределено из окружения",
        "fr": "remplacé par l'environnement",
        "es": "reemplazado desde el entorno",
    },
    "config_stored": {
        "en": "stored value: %s",
        "ru": "сохранённое значение: %s",
        "fr": "valeur enregistrée : %s",
        "es": "valor guardado: %s",
    },
    "config_restart_required": {
        "en": "this change takes effect only after the engine restarts",
        "ru": "изменение вступит в силу только после перезапуска движка",
        "fr": "ce changement ne prend effet qu'après le redémarrage du moteur",
        "es": "este cambio surte efecto solo después de reiniciar el motor",
    },
    "config_list_title": {
        "en": "settings:",
        "ru": "настройки:",
        "fr": "réglages :",
        "es": "ajustes:",
    },
    "config_group": {
        "en": "%s:",
        "ru": "%s:",
        "fr": "%s :",
        "es": "%s:",
    },
    "config_group_engine": {
        "en": "engine",
        "ru": "движок",
        "fr": "moteur",
        "es": "motor",
    },
    "config_group_project": {
        "en": "project",
        "ru": "проект",
        "fr": "projet",
        "es": "proyecto",
    },
    "config_group_secret": {
        "en": "secret",
        "ru": "секрет",
        "fr": "secret",
        "es": "secreto",
    },
    "config_empty": {
        "en": "(no settings)",
        "ru": "(настроек нет)",
        "fr": "(aucun réglage)",
        "es": "(no hay ajustes)",
    },
    "config_changed": {
        "en": "the setting was changed",
        "ru": "настройка изменена",
        "fr": "le réglage a été modifié",
        "es": "el ajuste se ha cambiado",
    },
    "config_removed": {
        "en": "the stored value was removed",
        "ru": "сохранённое значение удалено",
        "fr": "la valeur enregistrée a été supprimée",
        "es": "el valor guardado se ha eliminado",
    },
    "config_panel_title": {
        "en": "settings",
        "ru": "настройки",
        "fr": "réglages",
        "es": "ajustes",
    },
    "config_panel_hint": {
        "en": "↑/↓ move · enter change · r reset · esc close",
        "ru": "↑/↓ — переход · enter — изменить · r — сбросить · esc — закрыть",
        "fr": "↑/↓ se déplacer · entrée modifier · r réinitialiser · échap fermer",
        "es": "↑/↓ moverse · enter cambiar · r restablecer · esc cerrar",
    },
    "config_panel_edit_hint": {
        "en": "type the new value and press enter · esc cancels",
        "ru": "введите новое значение и нажмите enter · esc — отмена",
        "fr": "saisissez la nouvelle valeur puis entrée · échap annule",
        "es": "escriba el nuevo valor y pulse enter · esc cancela",
    },
    "config_usage": {
        "en": "/config [list | get <key> | set <key> <value> | unset <key>]",
        "ru": "/config [list | get <key> | set <key> <value> | unset <key>]",
        "fr": "/config [list | get <key> | set <key> <value> | unset <key>]",
        "es": "/config [list | get <key> | set <key> <value> | unset <key>]",
    },
    "config_error_unknown_action": {
        "en": "unknown configuration action '%s'; usage: %s",
        "ru": "неизвестное действие конфигурации '%s'; использование: %s",
        "fr": "action de configuration inconnue '%s' ; usage : %s",
        "es": "acción de configuración desconocida '%s'; uso: %s",
    },
    "config_error_missing_key": {
        "en": "config %s needs a setting name; usage: %s",
        "ru": "config %s требуется имя настройки; использование: %s",
        "fr": "config %s a besoin d'un nom de réglage ; usage : %s",
        "es": "config %s necesita un nombre de ajuste; uso: %s",
    },
    "config_error_extra": {
        "en": "config %s takes only one setting name; usage: %s",
        "ru": "config %s принимает только одно имя настройки; использование: %s",
        "fr": "config %s ne prend qu'un seul nom de réglage ; usage : %s",
        "es": "config %s acepta solo un nombre de ajuste; uso: %s",
    },
    "config_missing_value": {
        "en": "config set needs a value: /config set <key> <value>",
        "ru": "config set требуется значение: /config set <key> <value>",
        "fr": "config set a besoin d'une valeur : /config set <key> <value>",
        "es": "config set necesita un valor: /config set <key> <value>",
    },
    "config_hint_list": {
        "en": "Run /config list to see the settings and what each one expects.",
        "ru": "Выполните /config list, чтобы увидеть настройки и их допустимые значения.",
        "fr": "Exécutez /config list pour voir les réglages et ce que chacun attend.",
        "es": "Ejecute /config list para ver los ajustes y lo que espera cada uno.",
    },
    "unconfigured_notice": {
        "en": (
            "the engine is not configured: no model key is set.\n"
            "Set a model key (%s) with /config (for example "
            "/config set model.api_key); the model endpoint and model name "
            "have defaults or stored values, and every other setting is "
            "optional.\n"
            "Available commands: /config, /help, /exit."
        ),
        "ru": (
            "движок не настроен: ключ модели не задан.\n"
            "Задайте ключ модели (%s) командой /config (например, "
            "/config set model.api_key); адрес модели и имя модели имеют "
            "значения по умолчанию или сохранённые значения, а все остальные "
            "настройки необязательны.\n"
            "Доступные команды: /config, /help, /exit."
        ),
        "fr": (
            "le moteur n'est pas configuré : aucune clé de modèle n'est définie.\n"
            "Définissez une clé de modèle (%s) avec /config (par exemple "
            "/config set model.api_key) ; l'adresse du modèle et le nom du "
            "modèle ont des valeurs par défaut ou enregistrées, et tous les "
            "autres réglages sont facultatifs.\n"
            "Commandes disponibles : /config, /help, /exit."
        ),
        "es": (
            "el motor no está configurado: no hay una clave de modelo definida.\n"
            "Defina una clave de modelo (%s) con /config (por ejemplo "
            "/config set model.api_key); la dirección del modelo y el nombre "
            "del modelo tienen valores predeterminados o guardados, y todos "
            "los demás ajustes son opcionales.\n"
            "Comandos disponibles: /config, /help, /exit."
        ),
    },
    "unconfigured_free_text": {
        "en": (
            "this message was not sent to the model because the engine is not "
            "configured.\n"
            "Set a model key (%s) with /config (for example "
            "/config set model.api_key), then send the message again."
        ),
        "ru": (
            "это сообщение не отправлено модели, потому что движок не настроен.\n"
            "Задайте ключ модели (%s) командой /config (например, "
            "/config set model.api_key), затем отправьте сообщение снова."
        ),
        "fr": (
            "ce message n'a pas été envoyé au modèle car le moteur n'est pas "
            "configuré.\n"
            "Définissez une clé de modèle (%s) avec /config (par exemple "
            "/config set model.api_key), puis envoyez le message de nouveau."
        ),
        "es": (
            "este mensaje no se envió al modelo porque el motor no está "
            "configurado.\n"
            "Defina una clave de modelo (%s) con /config (por ejemplo "
            "/config set model.api_key) y envíe el mensaje de nuevo."
        ),
    },
    "unconfigured_command": {
        "en": (
            "this command is unavailable until the engine is configured; "
            "nothing was sent to the engine.\n"
            "Set a model key (%s) with /config (for example "
            "/config set model.api_key), or use /help and /exit."
        ),
        "ru": (
            "эта команда недоступна, пока движок не настроен; в движок ничего "
            "не отправлено.\n"
            "Задайте ключ модели (%s) командой /config (например, "
            "/config set model.api_key) или используйте /help и /exit."
        ),
        "fr": (
            "cette commande n'est pas disponible tant que le moteur n'est pas "
            "configuré ; rien n'a été envoyé au moteur.\n"
            "Définissez une clé de modèle (%s) avec /config (par exemple "
            "/config set model.api_key), ou utilisez /help et /exit."
        ),
        "es": (
            "este comando no está disponible hasta que el motor esté "
            "configurado; no se envió nada al motor.\n"
            "Defina una clave de modelo (%s) con /config (por ejemplo "
            "/config set model.api_key), o use /help y /exit."
        ),
    },
    "unconfigured_notice_bare": {
        "en": (
            "the engine is not configured.\n"
            "Run /config list to see the settings the engine expects and set "
            "them with /config.\n"
            "Available commands: /config, /help, /exit."
        ),
        "ru": (
            "движок не настроен.\n"
            "Выполните /config list, чтобы увидеть настройки, которые ожидает "
            "движок, и задайте их командой /config.\n"
            "Доступные команды: /config, /help, /exit."
        ),
        "fr": (
            "le moteur n'est pas configuré.\n"
            "Exécutez /config list pour voir les réglages attendus par le "
            "moteur et définissez-les avec /config.\n"
            "Commandes disponibles : /config, /help, /exit."
        ),
        "es": (
            "el motor no está configurado.\n"
            "Ejecute /config list para ver los ajustes que espera el motor y "
            "defínalos con /config.\n"
            "Comandos disponibles: /config, /help, /exit."
        ),
    },
    "unconfigured_free_text_bare": {
        "en": (
            "this message was not sent to the model because the engine is not "
            "configured.\n"
            "Run /config list to see the settings the engine expects and set "
            "them with /config, then send the message again."
        ),
        "ru": (
            "это сообщение не отправлено модели, потому что движок не настроен.\n"
            "Выполните /config list, чтобы увидеть настройки, которые ожидает "
            "движок, задайте их командой /config и отправьте сообщение снова."
        ),
        "fr": (
            "ce message n'a pas été envoyé au modèle car le moteur n'est pas "
            "configuré.\n"
            "Exécutez /config list pour voir les réglages attendus par le "
            "moteur, définissez-les avec /config, puis envoyez le message de "
            "nouveau."
        ),
        "es": (
            "este mensaje no se envió al modelo porque el motor no está "
            "configurado.\n"
            "Ejecute /config list para ver los ajustes que espera el motor, "
            "defínalos con /config y envíe el mensaje de nuevo."
        ),
    },
    "unconfigured_command_bare": {
        "en": (
            "this command is unavailable until the engine is configured; "
            "nothing was sent to the engine.\n"
            "Run /config list to see the settings the engine expects, or use "
            "/help and /exit."
        ),
        "ru": (
            "эта команда недоступна, пока движок не настроен; в движок ничего "
            "не отправлено.\n"
            "Выполните /config list, чтобы увидеть настройки, которые ожидает "
            "движок, или используйте /help и /exit."
        ),
        "fr": (
            "cette commande n'est pas disponible tant que le moteur n'est pas "
            "configuré ; rien n'a été envoyé au moteur.\n"
            "Exécutez /config list pour voir les réglages attendus par le "
            "moteur, ou utilisez /help et /exit."
        ),
        "es": (
            "este comando no está disponible hasta que el motor esté "
            "configurado; no se envió nada al motor.\n"
            "Ejecute /config list para ver los ajustes que espera el motor, o "
            "use /help y /exit."
        ),
    },
    "unconfigured_notice_missing": {
        "en": (
            "the engine is not configured: missing or unusable: %s.\n"
            "Set %s with /config (for example %s); the model endpoint and "
            "model name have defaults or stored values, and every other "
            "setting is optional.\n"
            "Available commands: /config, /help, /exit."
        ),
        "ru": (
            "движок не настроен; отсутствуют или непригодны: %s.\n"
            "Задайте %s командой /config (например, %s); адрес модели и имя "
            "модели имеют значения по умолчанию или сохранённые значения, а "
            "все остальные настройки необязательны.\n"
            "Доступные команды: /config, /help, /exit."
        ),
        "fr": (
            "le moteur n'est pas configuré ; manquants ou inutilisables : %s.\n"
            "Définissez %s avec /config (par exemple %s) ; l'adresse du "
            "modèle et le nom du modèle ont des valeurs par défaut ou "
            "enregistrées, et tous les autres réglages sont facultatifs.\n"
            "Commandes disponibles : /config, /help, /exit."
        ),
        "es": (
            "el motor no está configurado; faltan o no son utilizables: %s.\n"
            "Defina %s con /config (por ejemplo %s); la dirección del modelo "
            "y el nombre del modelo tienen valores predeterminados o "
            "guardados, y todos los demás ajustes son opcionales.\n"
            "Comandos disponibles: /config, /help, /exit."
        ),
    },
    "unconfigured_free_text_missing": {
        "en": (
            "this message was not sent to the model because the engine is not "
            "configured: missing or unusable: %s.\n"
            "Set %s with /config (for example %s), then send the message "
            "again."
        ),
        "ru": (
            "это сообщение не отправлено модели, потому что движок не "
            "настроен; отсутствуют или непригодны: %s.\n"
            "Задайте %s командой /config (например, %s), затем отправьте "
            "сообщение снова."
        ),
        "fr": (
            "ce message n'a pas été envoyé au modèle car le moteur n'est pas "
            "configuré ; manquants ou inutilisables : %s.\n"
            "Définissez %s avec /config (par exemple %s), puis envoyez le "
            "message de nouveau."
        ),
        "es": (
            "este mensaje no se envió al modelo porque el motor no está "
            "configurado; faltan o no son utilizables: %s.\n"
            "Defina %s con /config (por ejemplo %s) y envíe el mensaje de "
            "nuevo."
        ),
    },
    "unconfigured_command_missing": {
        "en": (
            "this command is unavailable until the engine is configured; "
            "nothing was sent to the engine: missing or unusable: %s.\n"
            "Set %s with /config (for example %s), or use /help and /exit."
        ),
        "ru": (
            "эта команда недоступна, пока движок не настроен; в движок ничего "
            "не отправлено; отсутствуют или непригодны: %s.\n"
            "Задайте %s командой /config (например, %s) или используйте "
            "/help и /exit."
        ),
        "fr": (
            "cette commande n'est pas disponible tant que le moteur n'est "
            "pas configuré ; rien n'a été envoyé au moteur ; manquants ou "
            "inutilisables : %s.\n"
            "Définissez %s avec /config (par exemple %s), ou utilisez /help "
            "et /exit."
        ),
        "es": (
            "este comando no está disponible hasta que el motor esté "
            "configurado; no se envió nada al motor; faltan o no son "
            "utilizables: %s.\n"
            "Defina %s con /config (por ejemplo %s), o use /help y /exit."
        ),
    },
    "config_secret_ask": {
        "en": "value for %s (hidden; nothing you type is shown):",
        "ru": "значение для %s (скрыто; введённое не отображается):",
        "fr": "valeur pour %s (masquée ; ce que vous saisissez ne s'affiche pas) :",
        "es": "valor para %s (oculto; lo que escribe no se muestra):",
    },
    "config_secret_prompt": {
        "en": "hidden value> ",
        "ru": "скрытое значение> ",
        "fr": "valeur masquée> ",
        "es": "valor oculto> ",
    },
    "config_secret_cancelled": {
        "en": "no value was entered; nothing was changed",
        "ru": "значение не введено; ничего не изменено",
        "fr": "aucune valeur saisie ; rien n'a été modifié",
        "es": "no se introdujo ningún valor; no se cambió nada",
    },
    "config_secret_cancelled_key": {
        "en": "no value was entered for %s; nothing was changed",
        "ru": "значение для %s не введено; ничего не изменено",
        "fr": "aucune valeur saisie pour %s ; rien n'a été modifié",
        "es": "no se introdujo ningún valor para %s; no se cambió nada",
    },
    "config_editing": {
        "en": "changing %s: type the new value in the input window and press enter; esc cancels",
        "ru": "изменение %s: введите новое значение в окно ввода и нажмите enter; esc — отмена",
        "fr": "modification de %s : saisissez la nouvelle valeur dans la fenêtre de saisie puis entrée ; échap annule",
        "es": "cambiando %s: escriba el nuevo valor en la ventana de entrada y pulse enter; esc cancela",
    },
    "help_title": {
        "en": "commands:",
        "ru": "команды:",
        "fr": "commandes :",
        "es": "comandos:",
    },
    "help_config": {
        "en": "show or change the engine's runtime settings",
        "ru": "показать или изменить настройки движка",
        "fr": "afficher ou modifier les réglages du moteur",
        "es": "mostrar o cambiar los ajustes del motor",
    },
    "help_help": {
        "en": "list the commands this session offers",
        "ru": "показать команды, доступные в этом сеансе",
        "fr": "lister les commandes proposées par cette session",
        "es": "listar los comandos que ofrece esta sesión",
    },
    "help_exit": {
        "en": "end the session",
        "ru": "завершить сеанс",
        "fr": "quitter la session",
        "es": "terminar la sesión",
    },
    "help_command_pause": {
        "en": "pause the engine's work",
        "ru": "приостановить работу движка",
        "fr": "mettre le travail du moteur en pause",
        "es": "pausar el trabajo del motor",
    },
    "help_command_plan": {
        "en": "ask the engine to plan the work",
        "ru": "попросить движок спланировать работу",
        "fr": "demander au moteur de planifier le travail",
        "es": "pedir al motor que planifique el trabajo",
    },
    "help_command_resume": {
        "en": "start or resume the engine's work",
        "ru": "запустить или возобновить работу движка",
        "fr": "démarrer ou reprendre le travail du moteur",
        "es": "iniciar o reanudar el trabajo del motor",
    },
    "help_command_status": {
        "en": "show the engine's work status",
        "ru": "показать состояние работы движка",
        "fr": "afficher l'état du travail du moteur",
        "es": "mostrar el estado del trabajo del motor",
    },
    "help_command_task": {
        "en": "show one task from the engine",
        "ru": "показать одну задачу движка",
        "fr": "afficher une tâche du moteur",
        "es": "mostrar una tarea del motor",
    },
    "help_command_tasks": {
        "en": "list the tasks from the engine",
        "ru": "показать список задач движка",
        "fr": "lister les tâches du moteur",
        "es": "listar las tareas del motor",
    },
    "help_command_use": {
        "en": "select the active project in the engine",
        "ru": "выбрать активный проект в движке",
        "fr": "sélectionner le projet actif dans le moteur",
        "es": "seleccionar el proyecto activo en el motor",
    },
    "help_leave_words": {
        "en": "end the session with a session-ending word",
        "ru": "завершить сеанс словом завершения",
        "fr": "quitter la session avec un mot de fin de session",
        "es": "terminar la sesión con una palabra de cierre",
    },
}


def _alpha_runs(text: str) -> List[str]:
    """The runs of letters in ``text``, in order."""
    runs: List[str] = []
    current: List[str] = []
    for character in text:
        if character.isalpha():
            current.append(character)
        elif current:
            runs.append("".join(current))
            current = []
    if current:
        runs.append("".join(current))
    return runs


# The plain letter each accented letter of the Latin languages of the session
# stands for, so a phrase written without diacritics compares equal to the same
# phrase written with them.
_FOLD_CHARACTERS = {
    "à": "a", "á": "a", "â": "a", "ã": "a", "ä": "a", "å": "a",
    "ā": "a", "ă": "a", "ą": "a",
    "ç": "c", "ć": "c", "č": "c",
    "è": "e", "é": "e", "ê": "e", "ë": "e", "ē": "e", "ė": "e",
    "ę": "e", "ě": "e",
    "ì": "i", "í": "i", "î": "i", "ï": "i", "ī": "i", "į": "i",
    "ñ": "n", "ń": "n", "ň": "n",
    "ò": "o", "ó": "o", "ô": "o", "õ": "o", "ö": "o", "ø": "o",
    "ō": "o",
    "ù": "u", "ú": "u", "û": "u", "ü": "u", "ū": "u", "ů": "u",
    "ý": "y", "ÿ": "y",
    "œ": "oe", "æ": "ae", "ß": "ss",
    "ё": "е",
}
for _point in range(0x0300, 0x0370):
    _FOLD_CHARACTERS[chr(_point)] = ""
_FOLD_TABLE = str.maketrans(_FOLD_CHARACTERS)


def _fold(text: str) -> str:
    """The text lower-cased, without diacritics, its whitespace collapsed."""
    return " ".join(text.lower().translate(_FOLD_TABLE).split())


def _plain(text: str) -> str:
    """The text lower-cased and without diacritics, nothing else."""
    return text.lower().translate(_FOLD_TABLE)


def _elides(lowered: str) -> bool:
    """Whether the text carries an elision characteristic of French."""
    for index, character in enumerate(lowered):
        if character not in APOSTROPHES:
            continue
        if index + 1 >= len(lowered) or not lowered[index + 1].isalpha():
            continue
        start = index
        while start > 0 and lowered[start - 1].isalpha():
            start -= 1
        if lowered[start:index] in FRENCH_ELISIONS:
            return True
    return False


def language_of(text: str, current: str = "en") -> str:
    """The language of the owner's message, as far as a reply must follow it.

    Russian is the language of Cyrillic text, French and Spanish are recognised
    by the letters, words and elisions only they use, and other Latin text is
    English. A message that carries no language signal at all keeps the
    language the session is already using.
    """
    if any("\u0400" <= character <= "\u04ff" for character in text):
        return "ru"
    lowered = text.lower()
    french = sum(1 for character in lowered if character in FRENCH_LETTERS)
    spanish = sum(1 for character in lowered if character in SPANISH_LETTERS)
    for run in _alpha_runs(lowered):
        if run in FRENCH_WORDS:
            french += 1
        elif run in SPANISH_WORDS:
            spanish += 1
    if _elides(lowered):
        french += 1
    if french > spanish:
        return "fr"
    if spanish > french:
        return "es"
    if any(len(run) > 1 for run in _alpha_runs(text)):
        return "en"
    return current


def _word_end(text: str, start: int) -> int:
    """The end of the word characters that start at ``start``."""
    end = start
    while end < len(text) and (text[end].isalnum() or text[end] == "_"):
        end += 1
    return end


def _label_end(text: str, start: int) -> Optional[int]:
    """The end of the label that starts at ``start``, if one does."""
    end = _word_end(text, start)
    if end == start:
        return None
    while end < len(text) and text[end] in _LABEL_JOINERS:
        following = _word_end(text, end + 1)
        if following == end + 1:
            break
        end = following
    return end


def _labels(text: str):
    """Every label in ``text``, as ``(start, end)`` pairs."""
    position = 0
    while position < len(text):
        end = _label_end(text, position)
        if end is None:
            position += 1
            continue
        yield position, end
        position = end


def _segments(label: str) -> List[str]:
    """The segments of a label, as split by its joiners."""
    parts: List[str] = []
    current: List[str] = []
    for character in label:
        if character in _LABEL_JOINERS:
            parts.append("".join(current))
            current = []
        else:
            current.append(character)
    parts.append("".join(current))
    return parts


def _joined_phrase(label: str) -> bool:
    """Whether a label joins the words of a several-word secret label."""
    joiners = {character for character in label if character in _LABEL_JOINERS}
    if not joiners or not joiners <= set(_JOINED_LABEL_JOINERS):
        return False
    return tuple(_segments(label)) in SECRET_PHRASES


def _secret_label(label: str) -> bool:
    """Whether a label word or compound name bears a secret."""
    lowered = label.lower()
    if lowered in SECRET_WORDS or _plain(lowered) in SECRET_WORDS_FOLDED:
        return True
    if _joined_phrase(_plain(lowered)):
        return True
    for segment in _segments(lowered):
        if segment in SECRET_WORDS or segment.startswith(SECRET_STEMS):
            return True
        if _plain(segment) in SECRET_WORDS_FOLDED:
            return True
    return False


def _phrase_end(text: str, start: int, end: int) -> Optional[int]:
    """The end of a several-word secret label at ``start``, if one starts there.

    The words of such a label may be separated by any amount of whitespace, so
    a line break inside it does not make the label unrecognised.
    """
    first = _plain(text[start:end])
    for phrase in SECRET_PHRASES:
        if phrase[0] != first:
            continue
        position = end
        matched = True
        for word in phrase[1:]:
            after = _skip_gap(text, position)
            following = _label_end(text, after)
            if following is None or _plain(text[after:following]) != word:
                matched = False
                break
            position = following
        if matched:
            return position
    return None


def _skip_gap(text: str, start: int) -> int:
    """The position after the whitespace that may separate a label and a value."""
    while start < len(text) and text[start] in _WHITESPACE:
        start += 1
    return start


def _bare(token: str) -> str:
    """A token without its quotes and closing punctuation, lower-cased."""
    return token.strip(_QUOTES).rstrip(",;:!?)]}>»").lower()


def _carries_markers(token: str) -> bool:
    """Whether a word carries a digit, mixed case or value punctuation."""
    core = token.strip(_QUOTES).rstrip(",;:!?)]}>»")
    if not core:
        return False
    if any(character.isdigit() for character in core):
        return True
    if core != core.lower() and core != core.upper():
        return True
    return any(character in VALUE_MARKS for character in core)


def _is_prose(token: str) -> bool:
    """Whether a word merely narrates work instead of naming a value."""
    return _bare(token) in PROSE_WORDS and not _carries_markers(token)


def _is_narrative(token: str) -> bool:
    """Whether a word reports on the work instead of naming a value."""
    return _bare(token) in NARRATIVE_WORDS and not _carries_markers(token)


def _closes_clause(text: str, start: int) -> bool:
    """Whether only a line break or clause punctuation follows ``start``."""
    position = start
    while position < len(text) and text[position] in _INLINE_WHITESPACE:
        position += 1
    if position >= len(text):
        return True
    if text[position] == "\n":
        return True
    return text[position] in _CLAUSE_END


def _span(text: str, start: int) -> Optional[Tuple[int, int]]:
    """The characters of the one value at ``start``, a quoted run included.

    The span is exactly what the marker replaces, so the quotation marks that
    dress a value stay visible around it.
    """
    if start >= len(text) or text[start].isspace():
        return None
    if text.startswith(REDACTED, start):
        return start, start + len(REDACTED)
    closing = _QUOTE_PAIRS.get(text[start])
    if closing is not None:
        limit = len(text)
        newline = text.find("\n", start)
        if newline >= 0:
            limit = newline
        found = text.find(closing, start + 1, limit)
        if found < 0:
            # An unclosed quote hides the rest of its line behind the quote.
            return start + 1, limit
        return start + 1, found
    if text[start] in _NOT_A_VALUE:
        return None
    end = start
    while end < len(text) and not text[end].isspace():
        end += 1
    while end > start + 1 and text[end - 1] in _TRAILING:
        end -= 1
    return start, end


def _marked_span(text: str, start: int) -> Tuple[int, int]:
    """The punctuation at ``start`` and the value it introduces.

    A bracketed run is hidden whole, the brackets included; any other
    punctuation belongs to the value that follows it, on the value's own line.
    """
    limit = len(text)
    newline = text.find("\n", start)
    if newline >= 0:
        limit = newline
    closing = _VALUE_BRACKETS.get(text[start])
    if closing is not None:
        found = text.find(closing, start + 1, limit)
        if found >= 0:
            return start, found + 1
    end = start
    while end < limit and not text[end].isspace():
        end += 1
    while end > start + 1 and text[end - 1] in _TRAILING:
        end -= 1
    return start, end


def _explicit_span(text: str, start: int) -> Optional[Tuple[int, int]]:
    """The value after an explicit ':' or '=' separator, if there is one.

    Quotation marks still stay visible around the marker; punctuation that
    introduces the value becomes part of it, so the marker replaces both.
    """
    if start >= len(text) or text[start].isspace():
        return None
    if text.startswith(REDACTED, start):
        return start, start + len(REDACTED)
    if text[start] in _QUOTE_PAIRS:
        return _span(text, start)
    if text[start].isalnum() or text[start] == "_":
        return _span(text, start)
    span = _marked_span(text, start)
    if not any(character.isalnum() for character in text[span[0]:span[1]]):
        # Punctuation alone carries no value: the label is merely punctuated.
        return None
    return span


def _separator_end(text: str, start: int) -> int:
    """The end of a run of ':' and '=' separators, whitespace included.

    Every separator character stays visible; only the value after the whole
    run is masked.
    """
    position = start
    while position < len(text) and (
        text[position] in "=:" or text[position] in _WHITESPACE
    ):
        position += 1
    return position


def _scheme_value(text: str, after: int) -> Optional[Tuple[int, int]]:
    """The credential after an authorization scheme word, if there is one."""
    span = _span(text, _skip_gap(text, after))
    if span is None:
        return None
    if _bare(text[span[0]:span[1]]) in PROSE_WORDS:
        # ``bearer of good news`` names no credential.
        return None
    return span


def _bound_value(
    text: str, start: int, explicit: bool = False
) -> Optional[Tuple[int, int]]:
    """The value a joiner at ``start`` binds, past an authorization scheme."""
    position = _skip_gap(text, start)
    span = _explicit_span(text, position) if explicit else _span(text, position)
    if span is None:
        return None
    if _bare(text[span[0]:span[1]]) in AUTH_SCHEMES:
        # The scheme word may stay visible; the credential after it may not.
        return _scheme_value(text, span[1])
    return span


def _copula_span(text: str, after: int) -> Optional[Tuple[int, int]]:
    """The value a copula hands to the word after it, if that word is one."""
    position = _skip_gap(text, after)
    if position >= len(text):
        return None
    if text[position] in "=:":
        return _bound_value(text, _separator_end(text, position), True)
    span = _bound_value(text, after)
    if span is None:
        return None
    token = text[span[0]:span[1]]
    if _is_narrative(token):
        # ``the token is missing`` names no credential.
        return None
    if _bare(token) in FUNCTION_WORDS and not _carries_markers(token):
        # An ordinary filler word still leaves the value after it.
        return _descriptor_span(text, span[0])
    return span


def _descriptor_span(text: str, start: int) -> Optional[Tuple[int, int]]:
    """The value behind the ordinary words that stand between label and value.

    ``token value is VALUE``, ``token value: VALUE`` and ``token label VALUE``
    keep the descriptor words visible and hide the value; a word that carries
    value markers is itself the key material.
    """
    end = _label_end(text, start)
    if end is None:
        return _bound_value(text, start)
    token = text[start:end]
    if _carries_markers(token):
        return _bound_value(text, start)
    word = _bare(token)
    if word in COPULAS:
        return _copula_span(text, end)
    if word in AUTH_SCHEMES:
        return _scheme_value(text, end)
    after = _skip_gap(text, end)
    if after >= len(text):
        # The word closes the sentence, so it is the value the label binds.
        return start, end
    if text.startswith(REDACTED, after):
        return after, after + len(REDACTED)
    if text[after] in "=:":
        return _bound_value(text, _separator_end(text, after), True)
    if text[after] in _QUOTE_PAIRS:
        return _span(text, after)
    following = _label_end(text, after)
    if following is None:
        return start, end
    if _bare(text[after:following]) in COPULAS:
        return _copula_span(text, following)
    if _is_narrative(text[after:following]):
        # The descriptor merely reports on the label; no value follows it.
        return None
    # Another ordinary word stands between the label and the value.
    return _descriptor_span(text, after)


def _label_quote_end(text: str, quote: int) -> Optional[int]:
    """The position after a quote that closes a quoted label.

    A label may be written inside quotation marks, as in ``'token': 'abc'``.
    The quote closes the label when no value character touches it: a quote
    glued to a word opens the value instead, so it stays the opening quote of
    the value. A separator after the quote still follows the label.
    """
    after = quote + 1
    if after >= len(text):
        return after
    following = text[after]
    if following in "=:":
        return after
    if following.isalnum() or following in VALUE_MARKS:
        return None
    return after


def _quoted_binding(text: str, after: int) -> Optional[Tuple[int, int]]:
    """The value bound to a quoted label, whose closing quote ends at ``after``.

    A quoted label binds its value through a separator, through a quoted run
    next to it, or through the bare word that follows it when that word is a
    value: one that closes the clause or carries value markers. A word that
    merely continues the sentence mentions the quoted label instead.
    """
    position = _skip_gap(text, after)
    if position >= len(text):
        return None
    if text[position] in "=:":
        return _bound_value(text, _separator_end(text, position), True)
    if text[position] in _QUOTE_PAIRS:
        return _span(text, position)
    end = _label_end(text, position)
    if end is None:
        return None
    token = text[position:end]
    word = _bare(token)
    if word in AUTH_SCHEMES:
        # ``'token' Bearer VALUE``: the scheme word stays, the value goes.
        return _scheme_value(text, end)
    if word in COPULAS:
        # ``'token' is VALUE``: the copula stays, the word after decides.
        return _copula_span(text, end)
    if _is_prose(token):
        # The quoted word is mentioned, not bound to a value.
        return None
    if not _carries_markers(token) and not _closes_clause(text, end):
        # A plain word still followed by the sentence mentions the label.
        return None
    return _span(text, position)


def _binding(text: str, start: int, label_end: int) -> Optional[Tuple[int, int]]:
    """The span of the value bound to the label that starts at ``start``."""
    while True:
        if label_end >= len(text):
            return None
        character = text[label_end]
        if character in _QUOTE_PAIRS:
            quoted = _label_quote_end(text, label_end)
            if quoted is not None:
                # The quote closes the label, so the binding starts after it.
                return _quoted_binding(text, quoted)
            return _span(text, label_end)
        if character in "=:":
            return _bound_value(text, _separator_end(text, label_end), True)
        if character not in _WHITESPACE:
            return None
        after = _skip_gap(text, label_end)
        if after >= len(text):
            return None
        if text[after] in "=:":
            label_end = after
            continue
        if text[after] in _QUOTE_PAIRS:
            # ``password "hunter2 and more"`` binds the quoted run.
            return _span(text, after)
        following = _label_end(text, after)
        if following is None:
            return None
        word = _bare(text[after:following])
        if word in AUTH_SCHEMES:
            # ``token Bearer VALUE``: the scheme word stays, the value goes.
            return _scheme_value(text, following)
        if _secret_label(text[after:following]):
            # A compound label may be written as several words.
            label_end = following
            continue
        if word in COPULAS:
            # ``the token is VALUE``: the copula stays, the word after decides.
            return _copula_span(text, following)
        if _is_prose(text[after:following]):
            # The label is mentioned, not bound to a value.
            return None
        # An ordinary descriptor may stand between the label and its value.
        return _descriptor_span(text, after)


def _names_place(value: str) -> bool:
    """Whether a span names a setting or a web address, never a secret."""
    text = value.strip().strip(_QUOTES).strip("([{<«").rstrip(",;:!?.)]}>»\"'`")
    if not text:
        return False
    if text.lower().startswith(_WEB_ADDRESS_PREFIXES):
        return True
    return bool(_SETTING_NAME.fullmatch(text))


def redact(text: str, keep_places: bool = False) -> str:
    """Never let key material reach the screen.

    ``keep_places`` leaves the setting names and web addresses an engine's own
    explanation carries visible: they name where the model is configured and
    are never key material, while every real value stays masked.
    """
    if not text:
        return text
    out: List[str] = []
    copied = 0
    for start, end in _labels(text):
        if start < copied:
            continue
        phrase = _phrase_end(text, start, end)
        if phrase is not None:
            end = phrase
        elif not _secret_label(text[start:end]):
            continue
        span = _binding(text, start, end)
        if span is None:
            continue
        if keep_places and _names_place(text[span[0]:span[1]]):
            continue
        out.append(text[copied:span[0]])
        out.append(REDACTED)
        copied = span[1]
    out.append(text[copied:])
    return "".join(out)


def _normalise(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _message(key: str, lang: str) -> str:
    return MESSAGES[key][lang]


# The words the composed screen draws with, in the owner's language.
SCREEN_WORDS = (
    "dialog",
    "answer",
    "state",
    "you",
    "interrupted",
    "above",
    "failed",
    "result",
    "action_unknown",
    "action_target",
    "action_progress",
    "action_retry",
    "action_stage",
    "action_release",
    "action_task",
    "action_project",
    "action_outcome_started",
    "action_outcome_done",
    "action_outcome_failed",
    "action_outcome_not_completed",
    "proposal_title",
    "proposal_summary",
    "proposal_file_counts",
    "proposal_total",
    "proposal_hidden",
    "proposal_all_shown",
    "proposal_missing",
    "proposal_missing_generic",
    "proposal_unnamed",
    "question_title",
    "question_count",
    "question_multiple",
    "question_free",
    "question_free_empty",
    "question_required",
    "question_hint",
    "question_hint_multiple",
    "suggest_none",
    "indicator_generic",
    "indicator_action",
    "task_list_title",
    "task_list_hint",
    "task_detail_hint",
    "task_list_empty",
    "task_no_release",
    "task_detail_name",
    "task_detail_status",
    "task_detail_requirements",
    "task_no_document",
    "task_active",
    "config_panel_title",
    "config_panel_hint",
    "config_panel_edit_hint",
    "config_empty",
)


def _screen_labels(lang: str) -> Dict[str, str]:
    """The session's own wording for the screen, in one language."""
    return {key: _message(key, lang) for key in SCREEN_WORDS}


def config_labels_for(lang: str) -> Dict[str, str]:
    """The session's own wording for the configuration surface, in one language."""
    return {key: _message(key, lang) for key in config.LABEL_KEYS}


HELP_COMMAND = "help"
EXIT_COMMAND = "exit"
HELP_SLASH = "/" + HELP_COMMAND
EXIT_SLASH = "/" + EXIT_COMMAND


def is_help_command(text: str) -> bool:
    """Whether a message is the client's help command, ignoring outer spaces."""
    return text.strip() == HELP_SLASH


def is_exit_command(text: str) -> bool:
    """Whether a message is the client's exit command, ignoring outer spaces."""
    return text.strip() == EXIT_SLASH


def is_client_command(text: str) -> bool:
    """Whether the client carries out this command itself, without the engine."""
    return (
        config.is_command(text) or is_help_command(text) or is_exit_command(text)
    )


def _unconfigured_text(
    template_key: str,
    default_key: str,
    bare_key: str,
    lang: str,
    missing: Optional[Sequence[str]] = None,
    requirements: Optional[Sequence[str]] = None,
) -> str:
    """One unconfigured explanation naming the settings the engine reported.

    The model key is the one setting an engine without any configuration needs
    first, so wording asked without any engine report speaks about it. An
    engine report that names a setting names that setting; one that names none
    names none, because the client never invents a missing setting. The
    engine's own explanation follows as the engine wrote it.
    """
    names = [str(name).strip() for name in (missing or ()) if str(name).strip()]
    if not names and missing is None:
        names = [config.MODEL_KEY]
    if not names:
        text = _message(bare_key, lang)
    elif names == [config.MODEL_KEY]:
        text = _message(default_key, lang) % config.MODEL_KEY
    else:
        listed = ", ".join(names)
        example = "/config set %s" % names[0]
        text = _message(template_key, lang) % (listed, listed, example)
    extra = "\n".join(
        str(item).strip() for item in (requirements or ()) if str(item).strip()
    )
    if extra:
        text = "%s\n%s" % (text, extra)
    return text


def unconfigured_notice_text(
    lang: str,
    missing: Optional[Sequence[str]] = None,
    requirements: Optional[Sequence[str]] = None,
) -> str:
    """What the session states when the engine reports it is not configured."""
    return _unconfigured_text(
        "unconfigured_notice_missing",
        "unconfigured_notice",
        "unconfigured_notice_bare",
        lang,
        missing,
        requirements,
    )


def unconfigured_free_text_text(
    lang: str,
    missing: Optional[Sequence[str]] = None,
    requirements: Optional[Sequence[str]] = None,
) -> str:
    """Why a free-text message was not sent while the engine is unconfigured."""
    return _unconfigured_text(
        "unconfigured_free_text_missing",
        "unconfigured_free_text",
        "unconfigured_free_text_bare",
        lang,
        missing,
        requirements,
    )


def unconfigured_command_text(
    lang: str,
    missing: Optional[Sequence[str]] = None,
    requirements: Optional[Sequence[str]] = None,
) -> str:
    """Why a command is unavailable while the engine is unconfigured."""
    return _unconfigured_text(
        "unconfigured_command_missing",
        "unconfigured_command",
        "unconfigured_command_bare",
        lang,
        missing,
        requirements,
    )


def help_lines(lang: str) -> List[str]:
    """The session's listing of the commands it offers, in one language.

    The listing is built from the same tables the session acts on, so a
    command that is offered is always named and a command the session cannot
    carry out is never promised. The syntax of every command is the form the
    session accepts: the configuration command includes its four operations,
    the engine's forwarded commands stand without arguments because the session
    hands none over, and the session-ending words are named as the other way to
    end the session.
    """
    entries: List[Tuple[str, str]] = [
        (_message("config_usage", lang), _message("help_config", lang)),
        (HELP_SLASH, _message("help_help", lang)),
        (EXIT_SLASH, _message("help_exit", lang)),
    ]
    for name in commands.FORWARDED:
        entries.append(
            (
                slash.SLASH + name,
                _message("help_command_" + name, lang),
            )
        )
    entries.append(
        (", ".join(sorted(LEAVE_WORDS)), _message("help_leave_words", lang))
    )
    lines = [_message("help_title", lang)]
    for syntax, description in entries:
        lines.append("  %s — %s" % (syntax, description))
    return lines


def help_text(lang: str) -> str:
    """The whole listing of the session's commands as one block of text."""
    return "\n".join(help_lines(lang))


def resolve(text: str) -> Dict[str, Any]:
    """Decide whether one sentence ends the session or goes to the engine.

    ``kind`` is ``leave`` for a session-ending word, or ``say`` for everything
    else; the engine's model reads every other sentence, exactly as written.
    """
    lowered = _normalise(text.strip())
    if lowered.strip(" !.?,:;") in LEAVE_WORDS or is_exit_command(text):
        return {"kind": "leave"}
    return {"kind": "say", "text": text}


def default_engine() -> Engine:
    """The engine the environment names."""
    binary = os.environ.get("FORGEL_ENGINE") or "forgel"
    return Engine(binary)


def _field(entry: Dict[str, Any], names: Sequence[str]) -> Optional[str]:
    for name in names:
        value = entry.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def task_entries(payload: Any) -> List[Dict[str, Any]]:
    """The tasks of an engine answer, in the engine's own order."""
    entries = commands.listing_entries(payload)
    if entries:
        return [entry for entry in entries if isinstance(entry, dict)]
    if isinstance(payload, dict):
        for key in TASK_KEYS:
            value = payload.get(key)
            if isinstance(value, dict):
                nested = task_entries(value)
                if nested:
                    return nested
    return []


def task_line(entry: Dict[str, Any]) -> str:
    parts = [
        _field(entry, ("id", "task_id")) or "?",
        _field(entry, ("state", "status", "phase")) or "?",
        _field(entry, ("title", "name", "summary")) or "",
    ]
    return "  - " + "  ".join(part for part in parts if part)


def task_state(entry: Dict[str, Any]) -> str:
    """The state a task reports, written one way for every spelling."""
    state = _field(entry, ("state", "status", "phase")) or ""
    return state.strip().lower().replace("-", "_").replace(" ", "_")


def task_name(entry: Dict[str, Any]) -> str:
    """A task as the owner recognises it: its reported name, with its id."""
    parts = [
        _field(entry, ("id", "task_id")) or "",
        _field(entry, ("title", "name", "summary")) or "",
    ]
    return " ".join(part for part in parts if part) or "?"


def task_key(entry: Dict[str, Any]) -> str:
    """What tells one reported task apart from another across reads."""
    return (
        _field(entry, ("id", "task_id"))
        or _field(entry, ("title", "name", "summary"))
        or ""
    )


def _document_text(value: Any, depth: int = 0) -> Optional[str]:
    """The readable text of one requirements document value, if it carries one."""
    if value is None or depth > 3:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (int, float, bool)):
        return None
    if isinstance(value, dict):
        if not value:
            return None
        for key in (
            "text",
            "content",
            "body",
            "markdown",
            "document",
            "requirements",
            "spec",
            "value",
            "lines",
        ):
            if key in value:
                found = _document_text(value.get(key), depth + 1)
                if found:
                    return found
        lines = render_human(value)
        return "\n".join(lines) if lines else None
    if isinstance(value, list):
        parts = [
            found
            for found in (_document_text(item, depth + 1) for item in value)
            if found
        ]
        return "\n".join(parts) if parts else None
    return None


def task_document(entry: Dict[str, Any]) -> Optional[str]:
    """The requirements document of one task as the engine reported it."""
    for key in TASK_DOCUMENT_KEYS:
        if key in entry:
            found = _document_text(entry.get(key))
            if found:
                return found
    return None


def _names_of(value: Any, depth: int = 0) -> set:
    """Every name a release or project value carries, folded for comparison."""
    if value is None or depth > 3:
        return set()
    if isinstance(value, bool):
        return set()
    if isinstance(value, (str, int, float)):
        text = str(value).strip().lower()
        return {text} if text else set()
    if isinstance(value, dict):
        names: set = set()
        for field in RELEASE_ID_FIELDS:
            if field in value:
                names |= _names_of(value.get(field), depth + 1)
        return names
    if isinstance(value, list):
        names = set()
        for item in value:
            names |= _names_of(item, depth + 1)
        return names
    return set()


def release_marker(payload: Any) -> Any:
    """The release an engine answer reports as the current one, if any."""
    if not isinstance(payload, dict):
        return None
    for key in ("release", "milestone", "current_release"):
        if key in payload:
            value = payload.get(key)
            if value not in (None, "", [], {}):
                return value
    value = payload.get("status")
    if isinstance(value, dict) and (
        "version" in value or "state" in value or "stage" in value
    ):
        return value
    return None


def release_present(marker: Any) -> bool:
    """Whether the engine reports a current release at all."""
    if marker is None:
        return False
    if isinstance(marker, str):
        text = marker.strip().lower()
        return bool(text) and text not in ("none", "no_release", "null")
    if isinstance(marker, dict):
        if not marker:
            return False
        state = str(marker.get("state") or marker.get("status") or "").strip().lower()
        if state in (
            "none",
            "no_release",
            "absent",
            "missing",
            "released",
            "published",
            "closed",
            "aborted",
            "cancelled",
            "canceled",
        ):
            return False
        return bool(_names_of(marker) or state)
    if isinstance(marker, (list, tuple)):
        return bool(marker)
    return True


def _task_release_info(entry: Dict[str, Any]) -> Optional[Tuple[str, Any]]:
    """How one task entry states the release it belongs to, if it does."""
    for field in TASK_RELEASE_FIELDS:
        if field not in entry:
            continue
        value = entry.get(field)
        if value is None or value == "":
            continue
        if field in (
            "current",
            "in_current_release",
            "in_release",
            "current_release",
            "current_milestone",
        ) and isinstance(value, bool):
            return ("bool", value)
        return ("names", _names_of(value))
    return None


def tasks_of_current_release(
    entries: Sequence[Dict[str, Any]], marker: Any
) -> List[Dict[str, Any]]:
    """The entries of one task listing that belong to the current release.

    A listing that states each task's release keeps only the tasks whose release
    matches the current one; a listing that already scoped its tasks to the
    current release keeps them as they are. A listing with no current release
    keeps none of them.
    """
    if not release_present(marker):
        return []
    current = _names_of(marker)
    infos = [(entry, _task_release_info(entry)) for entry in entries]
    if not any(info is not None for _entry, info in infos):
        return list(entries)
    kept: List[Dict[str, Any]] = []
    for entry, info in infos:
        if info is None:
            continue
        kind, value = info
        if kind == "bool":
            if value:
                kept.append(entry)
            continue
        if not current:
            kept.append(entry)
        elif value & current:
            kept.append(entry)
    return kept


def task_project_names(entry: Dict[str, Any]) -> set:
    """Every project name a task entry carries, folded for comparison."""
    names: set = set()
    for field in ("project", "project_key", "project_id"):
        if field not in entry:
            continue
        value = entry.get(field)
        if isinstance(value, dict):
            for name in ("id", "key", "name"):
                item = value.get(name)
                if item is not None and str(item).strip():
                    names.add(str(item).strip().lower())
        elif value is not None and str(value).strip():
            names.add(str(value).strip().lower())
    return names


def task_view_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """One task as the structured list and detail view show it."""
    state = _field(entry, ("state", "status", "phase")) or "?"
    normal = task_state(entry) or state
    document = task_document(entry)
    return {
        "name": redact(task_name(entry)),
        "status": redact(state),
        "state": normal,
        "active": normal in TASK_WORKING_STATES,
        "document": redact(document) if document else None,
    }


def indicator_action_text(data: Dict[str, Any]) -> str:
    """The current action as the engine reported it: its name and its target.

    Nothing is invented: an action report that names neither an action nor a
    target names no action the indicator may show, and the indicator keeps the
    last one the engine did report — or the clear in-progress label before any.
    """
    parts = [row_text(data.get(field)) for field in ("name", "target")]
    return " ".join(part for part in parts if part)


def entry_project(entry: Any) -> Optional[str]:
    """The project one object of an engine answer stands for, when it names one."""
    if not isinstance(entry, dict):
        return None
    named = project_key(entry)
    if named:
        return named
    return _field(entry, ("id", "key")) or _field(entry, ("name",))


def project_label(name: str, key: str) -> str:
    """One project as the owner tells it apart: its name and the key it is held by."""
    return "%s (%s)" % (name, key) if name and key and name != key else key


def report_state_text(entry: Any) -> str:
    """The work one project of a report states, as the report writes it.

    A project of the daemon's report states what it is doing in its state; a
    report that puts that in its own words carries them in the project's text.
    Either way the work is the one that project reports of itself, and a
    project that states neither carries no message of its own.
    """
    if not isinstance(entry, dict):
        return ""
    stated = None
    for name in ("state", "text", "message"):
        value = entry.get(name)
        if value not in (None, "", [], {}):
            stated = value
            break
    if isinstance(stated, (dict, list)):
        stated = " ".join(render_human(stated))
    return " ".join(str(stated or "").split())


def project_report(entry: Any) -> Tuple[str, str, str]:
    """One project the daemon holds: its key, its name and the work it reports.

    The key the report names first identifies the project, so a message that
    changes for it takes its own place and leaves the other projects' messages
    where they are. A report that carries the work of its project states it
    here; a report that names only the project carries no message of its own,
    and the work of that project is read on its own key instead.
    """
    if not isinstance(entry, dict):
        return "", "", ""
    key = _field(entry, ("id", "key")) or _field(entry, ("name",)) or ""
    name = _field(entry, ("name", "title")) or key
    text = report_state_text(entry)
    if not key or not text:
        return key, name, ""
    return key, name, "%s: %s" % (project_label(name, key), text)


def report_rows(text: str) -> str:
    """A report's text with the rows the daemon wrote it in.

    A project of a report stands on the row that names it by its own key, and
    the work it is in follows on the row beneath it, so the report keeps those
    rows instead of being run together into one. Each project's identity then
    stands whole on a row of its own wherever the screen breaks the text, and
    the row beneath it belongs to that project alone: no wrap can carry one
    project's state beside another project's identity. Only empty rows are
    dropped, and a row keeps its own alignment, so the state of a project
    stays where the report put it.
    """
    return "\n".join(
        row.rstrip() for row in str(text).split("\n") if row.strip()
    )


def lists_its_projects(text: str, entries: Sequence[Any]) -> bool:
    """Whether a report's own text already states every project it holds.

    A report that writes the list itself names each project it holds by its own
    key and states the work that project is in, so that text is the whole
    listing and is shown as the daemon reported it. A report that only names
    its projects does not say what any of them is doing, whoever carries that
    work: the work of each project is then read on that project's own key, so
    it reaches the screen instead of being taken for already stated.
    """
    stated = " ".join(text.split())
    if not stated or not entries:
        return False
    for entry in entries:
        if isinstance(entry, dict):
            key = entry_project(entry) or ""
            work = report_state_text(entry)
        elif isinstance(entry, str):
            key, work = entry.strip(), ""
        else:
            return False
        if not key or key not in stated or not work or work not in stated:
            return False
    return True


def _row_indent(row: str) -> int:
    """How far ``row`` is indented, in cells."""
    return len(row) - len(row.lstrip(" "))


def _key_span(row: str, key: str) -> int:
    """Where ``key`` stands in ``row`` as a whole name, or ``-1``."""
    start = row.find(key)
    while start >= 0:
        before = row[start - 1] if start else ""
        after_index = start + len(key)
        after = row[after_index] if after_index < len(row) else ""
        if not (
            (before and (before.isalnum() or before in "-_"))
            or (after and (after.isalnum() or after in "-_"))
        ):
            return start
        start = row.find(key, start + 1)
    return -1


def _listing_identity_row(rows: Sequence[str], key: str) -> Optional[int]:
    """The row of a listing that names ``key`` as a project identity."""
    for position, row in enumerate(rows):
        if row.lstrip().startswith("Projects:"):
            continue
        if _key_span(row, key) < 0:
            continue
        if row.lstrip().startswith("gen "):
            # A state row stands beneath an identity and does not name it.
            continue
        return position
    return None


def _names_any_project(row: str, keys: Sequence[str]) -> bool:
    """Whether ``row`` names any project of the listing by its own key."""
    return any(_key_span(row, key) >= 0 for key in keys if key)


def _listing_state_row(
    row: str, state: str, generation: str
) -> str:
    """The state row of one project, in the wording its own entry gives."""
    indent = row[: _row_indent(row)] or "    "
    head = ""
    stripped = row.lstrip(" ")
    if stripped.startswith("gen "):
        head, separator, _tail = stripped.partition("  ")
        if not separator:
            head = ""
    if generation:
        head = "gen %s" % generation
    if head:
        return "%s%s  %s" % (indent, head, state)
    return "%s%s" % (indent, state)


def _listing_state_text(row: str) -> str:
    """The state one listing row words, without its identity and generation."""
    stripped = row.strip()
    if stripped.startswith("gen "):
        _head, separator, tail = stripped.partition("  ")
        if separator:
            return tail.strip()
    return stripped


def _listing_state_follows(
    rows: Sequence[str], position: int, keys: Sequence[str]
) -> bool:
    """Whether the row after an identity row is that entry's own state row."""
    if position + 1 >= len(rows):
        return False
    current, following = rows[position], rows[position + 1]
    if following.lstrip().startswith("Projects:"):
        return False
    if _names_any_project(following, keys):
        # A row naming another project is that project's own entry, not a state
        # row of this one, however it is indented.
        return False
    if _row_indent(following) > _row_indent(current):
        return True
    # A daemon that writes its state rows at the identity's own indent still
    # writes them as state rows, marked by their generation.
    return following.lstrip().startswith("gen ")


def _listing_entry_end(row: str, key: str, name: str) -> int:
    """Where the identity and name of one listing entry end on its row."""
    start = _key_span(row, key)
    if start < 0:
        return -1
    end = start + len(key)
    if name:
        found = row.find(name, end)
        if found >= 0:
            end = found + len(name)
            while end < len(row) and row[end] in ")]}":
                end += 1
    return end


# The wording of the work rows: a project's work wording is shown in its own
# work rows below the listing and never inside the listing block.
WORK_WORDING = (
    "in progress:",
    "no task in progress",
    "completed ",
    "queued ",
    "release stage:",
    "failed:",
    "interrupted:",
)


def is_work_wording(text: str) -> bool:
    """Whether ``text`` carries the wording of work rather than a project name."""
    lowered = str(text or "").lower()
    return any(marker in lowered for marker in WORK_WORDING)


def _listing_entry_row(entry: Any) -> Optional[str]:
    """One row of the listing that names one project by its own identity."""
    if isinstance(entry, dict):
        key = entry_project(entry) or ""
        if not key:
            return None
        name = _field(entry, ("name", "title")) or key
        if name and name != key:
            return "* %s  %s" % (key, name)
        return "* %s" % key
    if isinstance(entry, str) and entry.strip():
        return "* %s" % entry.strip()
    return None


def listing_with_current_states(text: str, entries: Sequence[Any]) -> str:
    """The daemon's own listing with each project's own state kept current.

    The rows are the daemon's, in its order and its wording: the header row
    and the row naming each project by its own identity. Each project's state,
    as that project's own entry words it, stands on its entry as the daemon
    wrote it: a state the listing already carries is left exactly as the daemon
    wrote it, and a project whose work moved past that text has its own entry's
    state written there instead of the old one, so the unfiltered list stays
    current as work in any project changes. A state row of one entry is never
    another project's identity row, and a state is compared as the whole
    wording it is, so a shorter new wording is not mistaken for the longer old
    one. The wording of work never enters the listing block: an entry whose
    own state words work keeps only its identity and name, and a row of work
    wording is left out, because the work stands in each project's own work
    rows below the listing. A report that carries no listing text still names
    its projects in the listing, built from the projects it holds. A listing
    naming no project is left as it is.
    """
    rows = [row for row in report_rows(text).split("\n") if row]
    if not rows:
        rows = [
            row
            for row in (_listing_entry_row(entry) for entry in entries or [])
            if row
        ]
        if rows:
            rows.insert(0, "Projects: %d" % len(rows))
    keys = [
        entry_project(entry) or ""
        for entry in entries or []
        if isinstance(entry, dict)
    ]
    keys = [key for key in keys if key]
    names: Dict[str, str] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        key = entry_project(entry) or ""
        if not key:
            continue
        name = _field(entry, ("name", "title")) or ""
        names[key] = name
        state = report_state_text(entry)
        if is_work_wording(state):
            state = ""
        position = _listing_identity_row(rows, key)
        if position is None:
            continue
        generation = _field(entry, ("generation", "gen")) or ""
        if _listing_state_follows(rows, position, keys):
            if not state:
                following = rows[position + 1]
                stripped = following.strip()
                if stripped.startswith("gen ") and "  " in stripped:
                    head = stripped.partition("  ")[0]
                    rows[position + 1] = (
                        following[: _row_indent(following)] + head
                    )
                else:
                    rows[position + 1] = ""
                continue
            if _listing_state_text(rows[position + 1]) == state:
                continue
            rows[position + 1] = _listing_state_row(
                rows[position + 1], state, generation
            )
            continue
        end = _listing_entry_end(rows[position], key, name)
        if not state:
            if end >= 0 and is_work_wording(rows[position][end:]):
                rows[position] = rows[position][:end].rstrip()
            continue
        if end < 0 or rows[position][end:].strip() == state:
            continue
        rows[position] = rows[position][:end].rstrip() + "  " + state
    cleaned: List[str] = []
    for row in rows:
        if not row.strip():
            continue
        if is_work_wording(row):
            kept = None
            for key, name in names.items():
                if _key_span(row, key) >= 0 and not row.lstrip().startswith("gen "):
                    end = _listing_entry_end(row, key, name)
                    if end >= 0:
                        kept = row[:end].rstrip()
                    break
                if name and name in row and not row.lstrip().startswith("gen "):
                    end = row.find(name)
                    if end >= 0:
                        end += len(name)
                        while end < len(row) and row[end] in ")]}":
                            end += 1
                        kept = row[:end].rstrip()
                    break
            if kept is not None:
                cleaned.append(kept)
            continue
        cleaned.append(row)
    # The listing block keeps the header, each project's identity row and its
    # own state row, and drops any other row the report carried: the block is
    # one whole list of projects and never fills the screen with extra text.
    kept_rows: List[str] = []
    for row in cleaned:
        if row.lstrip().startswith("Projects:"):
            kept_rows.append(row)
            continue
        if row.lstrip().startswith("gen "):
            if kept_rows and not kept_rows[-1].lstrip().startswith("Projects:"):
                kept_rows.append(row)
            continue
        named = _names_any_project(row, keys) or any(
            name and name in row for name in names.values()
        )
        if named:
            kept_rows.append(row)
            continue
        if (
            kept_rows
            and not kept_rows[-1].lstrip().startswith("Projects:")
            and _row_indent(row) > _row_indent(kept_rows[-1])
        ):
            kept_rows.append(row)
    cleaned = kept_rows
    # Each entry under the header carries its own project's name.
    for position, row in enumerate(cleaned):
        if row.lstrip().startswith("Projects:") or row.lstrip().startswith("gen "):
            continue
        for key, name in names.items():
            if not name or name == key or name in row:
                continue
            if _key_span(row, key) >= 0:
                cleaned[position] = row.rstrip() + "  " + name
                break
    # Every project the report holds keeps its entry under the header, even
    # when the daemon's own text left one out or named none of them.
    listed = "\n".join(cleaned)
    for entry in entries or []:
        row = _listing_entry_row(entry)
        if not row:
            continue
        if isinstance(entry, dict):
            key = entry_project(entry) or ""
            name = _field(entry, ("name", "title")) or ""
        else:
            key = name = str(entry).strip()
        if key and _key_span(listed, key) >= 0:
            continue
        if name and key != name and name in listed:
            continue
        state = report_state_text(entry) if isinstance(entry, dict) else ""
        if state and not is_work_wording(state):
            row += "  " + state
        cleaned.append(row)
        listed += "\n" + row
    if cleaned and keys and not cleaned[0].lstrip().startswith("Projects:"):
        cleaned.insert(0, "Projects: %d" % len(keys))
    elif not cleaned and keys:
        cleaned = ["Projects: %d" % len(keys)]
        for entry in entries or []:
            row = _listing_entry_row(entry)
            if row:
                cleaned.append(row)
    return "\n".join(cleaned)


def work_section(
    entries: Sequence[Dict[str, Any]],
    lang: str,
    running: Optional[str] = None,
    stage: Optional[str] = None,
    outcome: Optional[str] = None,
) -> List[str]:
    """The working-state section of one project, as at most two rows.

    The first row names the work in progress — the task the engine reports as
    being worked on, or the task the session watched while a request ran — and,
    once that work ended in failure or interruption, the outcome it actually
    reached. The stage a running release reached is named beside it. The second
    row names the last completed task with how many tasks are completed and the
    next queued task with how many tasks are still queued. A part with nothing
    to count is left out rather than shown as a zero, so the section never
    states a count that is not there.
    """
    working = next(
        (entry for entry in entries if task_state(entry) in TASK_WORKING_STATES),
        None,
    )
    done = [entry for entry in entries if task_state(entry) in TASK_DONE_STATES]
    queued = [
        entry for entry in entries if task_state(entry) in TASK_QUEUED_STATES
    ]
    name = running or (task_name(working) if working is not None else "")
    parts: List[str] = []
    if outcome in (FAILED, INTERRUPTED):
        key = "section_failed" if outcome == FAILED else "section_interrupted"
        if name:
            parts.append(_message(key, lang) % name)
        else:
            parts.append(_message(key + "_alone", lang))
    elif name:
        parts.append(_message("section_working", lang) % name)
    if stage:
        parts.append(_message("section_stage", lang) % stage)
    rows: List[str] = [SECTION_SEPARATOR.join(parts)] if parts else []
    counts: List[str] = []
    if done:
        counts.append(
            _message("section_completed", lang) % (len(done), task_name(done[-1]))
        )
    if queued:
        counts.append(
            _message("section_queued", lang) % (len(queued), task_name(queued[0]))
        )
    if counts:
        rows.append(SECTION_SEPARATOR.join(counts))
    if not rows:
        rows.append(_message("section_empty", lang))
    return rows


def task_stage(entry: Dict[str, Any]) -> str:
    """The concrete stage the engine reports for one task, if it reports one.

    A task entry carries the concrete stage the work is passing through in a
    field of its own; a report that carries only the task's coarse state names
    no stage, so the block never states a state as if it were a stage.
    """
    return _field(entry, TASK_STAGE_FIELDS) or ""


# How the stage identifiers the engine reports read as the words that say what
# the work is doing. A stage the engine reports by an identifier reads as its
# words; any other stage reads as the engine reported it with the separators of
# an identifier turned into spaces, so a stage the engine adds later still
# reads as words and never as a code.
STAGE_PHRASE_KEYS = {
    "plan": "stage_planning",
    "planning": "stage_planning",
    "requirements": "stage_requirements",
    "requirement": "stage_requirements",
    "code": "stage_coding",
    "coding": "stage_coding",
    "developer": "stage_coding",
    "implementation": "stage_coding",
    "quality": "stage_verification",
    "quality_verification": "stage_verification",
    "verification": "stage_verification",
    "review": "stage_review",
    "reviewing": "stage_review",
    "execution": "stage_execution",
    "executing": "stage_execution",
    "audit": "stage_audit",
    "auditing": "stage_audit",
    "finalization": "stage_finalization",
    "finalize": "stage_finalization",
    "finalizing": "stage_finalization",
}


def stage_wording(stage: str, lang: str = "en") -> str:
    """One stage as the owner reads it; the same stage reads the same way."""
    text = str(stage or "").strip()
    if not text:
        return ""
    key = text.lower().replace("-", "_").replace(" ", "_")
    phrase = STAGE_PHRASE_KEYS.get(key)
    if phrase:
        return _message(phrase, lang)
    return " ".join(text.replace("_", " ").replace("-", " ").split())


def task_in_progress(entry: Dict[str, Any]) -> bool:
    """Whether the engine reports the work of this task as under way.

    Only a task the engine reports in a working state is being worked on; a
    task that has finished, is still waiting, has failed, is blocked or is
    paused is never named as the work in progress.
    """
    return task_state(entry) in TASK_WORKING_STATES


def current_task_entry(
    entries: Sequence[Dict[str, Any]], key: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """The task the engine reports as being worked on, if it reports one.

    The task the live feed names as current is taken when the engine reports
    that task under way; otherwise the task the engine reports in a working
    state is. A task the engine reports as finished, waiting, failed, blocked
    or paused is never named as the work in progress, so the block never shows
    stale or idle work.
    """
    candidates = [entry for entry in entries if task_in_progress(entry)]
    wanted = str(key or "").strip().lower()
    if wanted:
        for entry in candidates:
            if task_key(entry).strip().lower() == wanted:
                return entry
    for entry in candidates:
        if task_state(entry) in TASK_WORKING_STATES:
            return entry
    return candidates[0] if candidates else None


def work_block(
    project: str,
    lang: str,
    release: Optional[str] = None,
    stage: Optional[str] = None,
    entries: Sequence[Dict[str, Any]] = (),
    task: Optional[Dict[str, Any]] = None,
    unknown: bool = False,
    finished: Optional[int] = None,
    total: Optional[int] = None,
) -> List[str]:
    """The two lines of the block under the input window.

    The first line names the current project and the release with the stage it
    reached and how many of its tasks are finished out of the total; the second
    names the current task with the concrete stage it is at. Every part is what
    the engine reported: a part the engine reports as nothing leaves its place
    empty or says plainly that nothing is under way, so no stage, task or count
    appears that the engine never reported, and a stale one is never kept. The
    tasks counted are the tasks of the release the first line names, either as
    the engine reported them on that release or as the listing scoped them to
    it. A session with no project says so instead of naming another project's
    work.
    """
    if not project:
        # Both lines open with their own label — the project on the first line,
        # the task on the second — so the block reads the same way whether a
        # project is set or not, and each line states plainly that no project
        # is set.
        wording = _message(
            "block_project_unknown" if unknown else "block_no_project", lang
        )
        note = _message(
            "block_project_unknown" if unknown else "block_no_project_note", lang
        )
        return [
            SECTION_SEPARATOR.join(
                [
                    _message("block_project", lang) % wording,
                    _message("block_no_release", lang),
                ]
            ),
            SECTION_SEPARATOR.join([_message("block_no_task", lang), note]),
        ]
    parts: List[str] = []
    if release:
        parts.append(_message("block_release", lang) % release)
    stage_text = stage_wording(stage or "", lang)
    if stage_text:
        parts.append(_message("block_stage", lang) % stage_text)
    if parts:
        if total is None:
            total = len(entries)
            finished = sum(
                1 for entry in entries if task_state(entry) in TASK_DONE_STATES
            )
        if total and finished is not None:
            parts.append(_message("block_tasks", lang) % (finished, total))
    else:
        parts = [_message("block_no_release", lang)]
    release_row = SECTION_SEPARATOR.join(
        [_message("block_project", lang) % project] + parts
    )
    if task is None:
        task_row = _message("block_no_task", lang)
    else:
        task_parts = [_message("block_task", lang) % task_name(task)]
        task_stage_text = stage_wording(task_stage(task), lang)
        if task_stage_text:
            task_parts.append(_message("block_stage", lang) % task_stage_text)
        task_row = SECTION_SEPARATOR.join(task_parts)
    return [release_row, task_row]


def release_title(record: Dict[str, Any]) -> Tuple[int, Optional[str]]:
    """The name the owner reads for a release record, with how readable it is.

    A readable name wins over a version or tag, and an identifier is the last
    resort, so the same release reads the same way whichever report names it.
    """
    for rank, fields in enumerate(RELEASE_NAME_FIELDS):
        name = _field(record, fields)
        if name:
            return rank, name
    return len(RELEASE_NAME_FIELDS), None


def _release_records(payload: Any) -> List[Dict[str, Any]]:
    """Every release record a payload carries, as the engine reports it."""
    if not isinstance(payload, dict):
        return []
    records: List[Dict[str, Any]] = []
    for key in ("release", "milestone", "current_release", "releases"):
        value = payload.get(key)
        if isinstance(value, dict):
            records.append(value)
        elif isinstance(value, list):
            records.extend(item for item in value if isinstance(item, dict))
    return [record for record in records if release_present(record)]


def _current_release_record(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The release record a payload names as the current one, if it has one."""
    for key in RELEASE_KEYS:
        if key not in payload:
            continue
        value = payload.get(key)
        if isinstance(value, dict):
            return value if release_present(value) else None
        if isinstance(value, str) and value.strip():
            identifier = value.strip()
            releases = payload.get("releases")
            if isinstance(releases, list):
                for item in releases:
                    if not isinstance(item, dict):
                        continue
                    known = str(
                        item.get("id") or item.get("version") or item.get("tag") or ""
                    ).strip()
                    if known == identifier:
                        return item if release_present(item) else None
            return None
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict) and release_present(item):
                    return item
            return None
    releases = payload.get("releases")
    if isinstance(releases, dict):
        return releases if release_present(releases) else None
    if isinstance(releases, list):
        for item in releases:
            if isinstance(item, dict) and release_present(item):
                return item
    return None


def _count_pair(finished: Any, total: Any) -> Optional[Tuple[int, int]]:
    """One reported finished/total pair, if the engine reported both."""
    if isinstance(finished, bool) or isinstance(total, bool):
        return None
    if finished is None or total is None:
        return None
    try:
        done = int(finished)
        count = int(total)
    except (TypeError, ValueError):
        return None
    if done < 0 or count < 0 or done > count:
        return None
    return done, count


def _release_record_pair(record: Dict[str, Any]) -> Optional[Tuple[int, int]]:
    """How many tasks of one release record are finished out of its total."""
    finished = None
    for field in RELEASE_FINISHED_FIELDS:
        if field in record:
            finished = record.get(field)
            break
    total = None
    for field in RELEASE_TOTAL_FIELDS:
        if field in record:
            total = record.get(field)
            break
    return _count_pair(finished, total)


def release_counts(payload: Any) -> Optional[Tuple[int, int]]:
    """How many tasks of the release a payload names are finished out of its total.

    The engine reports the counts of the release under way on the release record
    itself and on a project snapshot for its current release. A report that
    names no counts leaves them unreported, so the block invents none.
    """
    if not isinstance(payload, dict):
        return None
    record = _current_release_record(payload)
    if record is not None:
        reported = _release_record_pair(record)
        if reported is not None:
            return reported
    return _count_pair(payload.get("tasks_finished"), payload.get("tasks_total"))


def feed_release_marker(payload: Any) -> Any:
    """The release a snapshot or event names as current, as the engine names it.

    A snapshot that names its release by identifier and carries the release
    records beside it names the whole record, so every name the engine gives
    the release matches its tasks.
    """
    if not isinstance(payload, dict):
        return None
    marker = release_marker(payload)
    if marker is not None:
        if isinstance(marker, str):
            releases = payload.get("releases")
            if isinstance(releases, list):
                for item in releases:
                    if (
                        isinstance(item, dict)
                        and str(item.get("id") or "").strip() == marker.strip()
                    ):
                        return item
        return marker
    releases = payload.get("releases")
    if isinstance(releases, dict) and release_present(releases):
        return releases
    if isinstance(releases, list):
        for item in releases:
            if isinstance(item, dict) and release_present(item):
                return item
            if isinstance(item, str) and item.strip():
                return item.strip()
    return None


def release_name(payload: Any) -> Optional[str]:
    """The current release an engine answer names, as the owner reads it.

    A release the engine reports as finished, published or closed is no release
    under way, so it names none: the block states that nothing is under way
    instead of keeping a release that has already ended.
    """
    if not isinstance(payload, dict):
        return None
    for key in RELEASE_KEYS:
        value = payload.get(key)
        if isinstance(value, dict):
            if not release_present(value):
                return None
            name = release_title(value)[1]
            if name:
                return name
        elif isinstance(value, str) and value.strip():
            return value.strip()
    return None


def feed_release_name(payload: Any) -> Optional[str]:
    """The current release a snapshot or event names, as the owner reads it."""
    if not isinstance(payload, dict):
        return None
    release = payload.get("release")
    releases = payload.get("releases")
    items = releases if isinstance(releases, list) else []
    if isinstance(release, dict):
        if not release_present(release):
            return None
        return release_title(release)[1]
    if isinstance(release, str) and release.strip():
        identifier = release.strip()
        for item in items:
            if (
                isinstance(item, dict)
                and str(item.get("id") or "").strip() == identifier
            ):
                if not release_present(item):
                    return None
                name = release_title(item)[1]
                if name:
                    return name
        return identifier
    if isinstance(releases, dict):
        if not release_present(releases):
            return None
        return release_title(releases)[1]
    for item in items:
        if isinstance(item, dict):
            if not release_present(item):
                continue
            name = release_title(item)[1]
            if name:
                return name
        elif isinstance(item, str) and item.strip():
            return item.strip()
    return None


def release_stage(payload: Any) -> Optional[str]:
    """The stage the release an answer reports has reached, if it names one.

    A release the engine reports as finished, published or closed is no release
    under way: its last stage is no stage the release is passing through, so it
    names none, exactly as the release row states nothing is under way.
    """
    if not isinstance(payload, dict):
        return None
    for key in RELEASE_KEYS:
        value = payload.get(key)
        if isinstance(value, dict):
            if not release_present(value):
                return None
            stage = _field(value, RELEASE_STAGE_KEYS)
            if stage:
                return stage
    return None


def release_text(payload: Any) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    for key in RELEASE_KEYS:
        value = payload.get(key)
        if isinstance(value, dict):
            parts = [
                _field(value, (name,))
                for name in ("name", "version", "tag", "state", "status", "phase")
            ]
            parts = [part for part in parts if part]
            if parts:
                return " ".join(parts)
        elif isinstance(value, str) and value.strip():
            return value.strip()
    return None


RELEASE_STATE_FIELDS = ("state", "status", "phase")


def release_state_text(payload: Any, lang: str) -> Tuple[str, str, bool]:
    """The release row of the work state, its base value and stage following.

    The row names the release as the engine reports it. When the release
    record carries no wording of its own state, the stage the release reached
    is named on the row and the row follows that stage as it moves, so the
    work state always says where the release stands.
    """
    unknown = _message("release_unknown", lang)
    if not isinstance(payload, dict):
        return unknown, unknown, False
    text = release_text(payload) or unknown
    stage = release_stage(payload)
    if not stage or stage.lower() in text.lower():
        return text, text, False
    value = payload.get("release")
    named = isinstance(value, dict) and any(
        str(value.get(name) or "").strip() for name in RELEASE_STATE_FIELDS
    )
    if named:
        return text, text, False
    if text == unknown:
        return stage, unknown, True
    return text + " " + stage, text, True


def reply_text(payload: Any) -> Optional[str]:
    """The agent's reply inside an engine answer, without the envelope."""
    if not isinstance(payload, dict):
        return None
    for key in REPLY_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            lines = render_human(value)
            if lines:
                return "\n".join(lines)
    shown = set(PLAN_KEYS) | set(RELEASE_KEYS)
    rest = {
        key: value
        for key, value in payload.items()
        if key not in META_KEYS and key not in shown
    }
    if rest:
        return "\n".join(render_human(rest))
    return None


def identity_lines(
    width: int,
    client_version: str = __version__,
    engine_version: Optional[str] = None,
) -> List[str]:
    """The startup identity: the ASCII logo and both product versions.

    The client version is the one this client is running. The engine version is
    the one the running engine reported for itself; a version it did not report
    is stated as unavailable rather than shown blank or invented. Every row is
    plain text, so no part of the block depends on colour, and every row fits
    the display it is drawn on.
    """
    room = max(1, width)
    drawn = [row for row in LOGO if cell_width(row) <= room]
    rows = list(drawn) if len(drawn) == len(LOGO) else [COMPACT_LOGO]
    rows.append("%s %s" % (PRODUCT_NAME, client_version))
    reported = (engine_version or "").strip()
    if reported:
        rows.append("Engine %s" % reported)
    else:
        rows.append(ENGINE_VERSION_UNAVAILABLE)
    fitted: List[str] = []
    for row in rows:
        fitted.extend(plain_lines(row, room))
    return fitted


def question_key(question: Optional[Dict[str, Any]]) -> tuple:
    """What a question is, as one value the answer to it is attached to.

    A question is told apart by the identifier it carries together with what it
    asks and the ready-made answers it offers. An engine may use one identifier
    for a whole set of questions asked in one call, so two reports that differ
    in their own words or in their answers are two questions: each keeps its own
    place in the list and waits for its own answer.
    """
    question = question or {}
    options = tuple(
        (
            str(option.get("id") or ""),
            str(option.get("label") or ""),
            str(option.get("description") or ""),
        )
        for option in question.get("options") or []
    )
    return (
        str(question.get("id") or ""),
        " ".join(str(question.get("text") or "").split()),
        options,
        bool(question.get("multiple")),
    )


def question_over(
    question: Dict[str, Any], identifier: str, text: str, options: Sequence[Any]
) -> bool:
    """Whether a report of a question being over is about this question.

    A report that names the question's own words picks exactly that question; an
    identifier alone picks the first question that carries it, and a report that
    names neither picks the question being answered.
    """
    if text:
        if " ".join(str(question.get("text") or "").split()) != text:
            return False
        if identifier and str(question.get("id") or "") != identifier:
            return False
        if options:
            return tuple(str(option.get("id") or "") for option in options) == tuple(
                str(option.get("id") or "")
                for option in question.get("options") or []
            )
        return True
    if identifier:
        return str(question.get("id") or "") == identifier
    return True


def question_input(question: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The answer being given to one question, as the session keeps it.

    ``choice`` is the option the highlight stands on, ``checked`` the options
    ticked in a question that accepts several answers, ``text`` the owner's own
    words and ``required`` whether the owner tried to confirm an empty answer.
    """
    options = list((question or {}).get("options") or [])
    return {"choice": 0 if options else -1, "checked": [], "text": "", "required": False}


# -- live work state -------------------------------------------------------

# Work-event kinds that report one action of the work or a quiet moment. Their
# ``state`` and ``stage`` fields describe that action, never the work state, so
# they never move a task's status or the release stage.
ACTIVITY_EVENT_KINDS = frozenset(["activity", "activity_progress", "idle"])

# The fields a work event may use for the action it reports and its attribution.
FEED_ACTION_ID_FIELDS = (
    "id",
    "activity_id",
    "call_id",
    "tool_call_id",
    "action_id",
    "step_id",
    "event_id",
)
FEED_ACTION_NAME_FIELDS = (
    "action",
    "tool",
    "tool_name",
    "name",
    "operation",
    "step",
)
FEED_ACTION_TARGET_FIELDS = (
    "target",
    "path",
    "file",
    "subject",
    "argument",
    "input",
    "resource",
)
FEED_ACTOR_FIELDS = ("actor", "role", "agent", "worker", "by")
FEED_STATE_FIELDS = ("state", "status", "phase", "outcome")
FEED_REASON_FIELDS = ("reason", "error")
FEED_RESULT_FIELDS = ("result", "output", "summary")
FEED_RETRY_FIELDS = (
    "retry_of",
    "retries",
    "retry",
    "repeats",
    "replaces",
    "previous_id",
    "previous",
    "original_id",
)
# The kinds a work event reports a code change under.
WORK_CHANGE_KINDS = frozenset(
    ["proposal", "diff", "change", "changes", "file_changes", "file-changes", "patch"]
)
# The fields a snapshot may carry the recent history of the work under.
FEED_HISTORY_FIELDS = (
    "history",
    "recent_history",
    "recent",
    "recent_activity",
    "recent_events",
    "recent_actions",
    "history_entries",
    "history_items",
    "activity_history",
    "work_history",
    "timeline",
    "activities",
    "events",
    "log",
)
FEED_IDLE_STATES = frozenset(["idle", "none", "nothing", "quiet", "inactive"])
FEED_DONE_STATES = frozenset(
    ["done", "completed", "complete", "succeeded", "success", "finished", "ok"]
)
FEED_NOT_DONE_STATES = frozenset(["cancelled", "canceled", "stopped", "skipped"])


def _feed_text(value: Any) -> str:
    """One field of a work event as readable text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    return " ".join(render_human(value)).strip()


def _feed_first(payload: Dict[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        value = payload.get(name)
        if value not in (None, "", [], {}):
            return value
    return None


def feed_action_outcome(state: str, event: str) -> str:
    """The screen's state for one action the engine reports."""
    word = str(state or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not word:
        if event == "activity_progress":
            return ACTION_STARTED
        return ACTION_DONE
    if word in stream.STARTED_STATES or word in ("running", "started", "active"):
        return ACTION_STARTED
    if word in stream.FAILED_STATES or word in ("failed", "failure", "error"):
        return ACTION_FAILED
    if word in FEED_NOT_DONE_STATES:
        return ACTION_NOT_COMPLETED
    if word in FEED_DONE_STATES:
        return ACTION_DONE
    return ACTION_DONE


def _feed_summary_fields(text: str) -> Tuple[str, str, str]:
    """Actor, action and target read out of an activity's own summary line."""
    actor = name = target = ""
    if not text:
        return actor, name, target
    match = re.match(r"^\s*([^:\[\]]+):\s*(.+)$", text)
    if match:
        actor = match.group(1).strip()
        rest = match.group(2).strip()
    else:
        rest = text.strip()
    bracket = re.search(r"\[([^\]]+)\]", rest)
    if bracket:
        target = bracket.group(1).strip()
        rest = (rest[: bracket.start()] + " " + rest[bracket.end():]).strip()
    rest = re.split(r"\s+[—–-]\s+", rest)[0].strip()
    name = rest.strip()
    return actor, name, target


FEED_ACTION_TEXT_FIELDS = (
    "name",
    "actor",
    "target",
    "reason",
    "result",
    "progress",
    "stage",
    "release",
    "task",
    "retry_of",
    "project",
)


def mask_action_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """One action report with every text it shows masked of key material."""
    masked = dict(data)
    for field in FEED_ACTION_TEXT_FIELDS:
        value = masked.get(field)
        if value not in (None, ""):
            masked[field] = redact(str(value))
    return masked


def feed_activity_action(
    payload: Dict[str, Any], event: str, project_label: str = ""
) -> Optional[Dict[str, Any]]:
    """One concrete action a work event reports, or ``None`` for a quiet one."""
    if event == "idle":
        return None
    raw_state = _feed_text(_feed_first(payload, FEED_STATE_FIELDS))
    if raw_state.strip().lower() in FEED_IDLE_STATES:
        return None
    text = _feed_text(_feed_first(payload, ("text", "description", "label")))
    actor = _feed_text(_feed_first(payload, FEED_ACTOR_FIELDS))
    name = _feed_text(_feed_first(payload, FEED_ACTION_NAME_FIELDS))
    target = _feed_text(_feed_first(payload, FEED_ACTION_TARGET_FIELDS))
    text_actor, text_name, text_target = _feed_summary_fields(text)
    actor = actor or text_actor
    if not target:
        target = text_target
    if not name:
        name = text_name
    identifier = _feed_text(_feed_first(payload, FEED_ACTION_ID_FIELDS))
    if not name and not actor and not target and not identifier:
        return None
    if not name:
        name = actor or identifier
    outcome = feed_action_outcome(raw_state, event)
    data: Dict[str, Any] = {"name": name or "?", "outcome": outcome}
    if identifier:
        data["id"] = identifier
    if actor:
        data["actor"] = actor
    if target:
        data["target"] = target
    reason = _feed_text(_feed_first(payload, FEED_REASON_FIELDS))
    result = _feed_text(_feed_first(payload, FEED_RESULT_FIELDS))
    # The work-event contract carries an action's result or failure cause in
    # ``detail``: the cause on a failed action, the result otherwise.
    detail = _feed_text(payload.get("detail"))
    progress_detail = ""
    if detail and event != "activity_progress":
        if outcome in (ACTION_FAILED, ACTION_NOT_COMPLETED):
            reason = reason or detail
        elif outcome == ACTION_STARTED:
            # What a running action reports is its latest progress.
            progress_detail = detail
        else:
            result = result or detail
    if reason and outcome in (ACTION_FAILED, ACTION_NOT_COMPLETED):
        data["reason"] = reason
    if result and outcome != ACTION_STARTED:
        data["result"] = result
    stage = _feed_text(_feed_first(payload, ("stage", "task_stage", "work_stage")))
    if stage:
        data["stage"] = stage
    release = _feed_text(_feed_first(payload, ("release", "release_id")))
    if release:
        data["release"] = release
    task = _feed_text(_feed_first(payload, ("task", "task_id", "work_id")))
    if task:
        data["task"] = task
    retry = _feed_first(payload, FEED_RETRY_FIELDS)
    if retry is True:
        retry = _feed_first(
            payload, ("previous", "of", "previous_id", "original_id")
        ) or "?"
    if retry in (None, "", False):
        attempt = payload.get("attempt")
        if isinstance(attempt, (int, float)) and attempt > 1:
            retry = attempt
    if retry not in (None, "", False):
        data["retry_of"] = _feed_text(retry)
    progress = ""
    if payload.get("progress") not in (None, ""):
        progress = _feed_text(payload.get("progress"))
    elif payload.get("percent") not in (None, ""):
        progress = "%s%%" % _feed_text(payload.get("percent"))
    elif payload.get("elapsed") not in (None, ""):
        progress = "%ss" % _feed_text(payload.get("elapsed"))
    elif payload.get("current") not in (None, ""):
        progress = _feed_text(payload.get("current"))
    if event == "activity_progress":
        detail = _feed_text(
            _feed_first(payload, ("detail", "message", "text", "description"))
        )
        if detail:
            progress = (progress + " " + detail).strip() if progress else detail
    if progress_detail:
        progress = (progress + " " + progress_detail).strip() if progress else progress_detail
    if progress:
        data["progress"] = progress
    if project_label:
        data["project"] = project_label
    return mask_action_data(data)


def feed_change_data(
    payload: Dict[str, Any], event: str, fallback_file: str = ""
) -> Optional[Dict[str, Any]]:
    """One code change a work event reports, as a proposal the screen draws."""
    event_name = event.strip().lower()
    has_files = _feed_first(
        payload, ("files", "changes", "edits", "file_changes")
    ) is not None
    diff = _feed_first(payload, ("diff", "patch"))
    if event_name not in WORK_CHANGE_KINDS and not has_files and diff is None:
        return None
    if event_name in WORK_CHANGE_KINDS:
        kind = event_name
        source = dict(payload)
    elif has_files:
        kind = "proposal"
        source = dict(payload)
    else:
        kind = "proposal"
        source = {"files": [{"file": fallback_file, "diff": diff}]}
        for field in ("id", "proposal_id", "call_id", "action_id", "step_id"):
            if payload.get(field) not in (None, ""):
                source[field] = payload.get(field)
    source["kind"] = kind
    parsed = stream.classify(source)
    if parsed is None or parsed.kind != stream.PROPOSAL:
        return None
    return parsed.data


def feed_history_payloads(payload: Any) -> List[Any]:
    """The recent history of the work a snapshot or event reports."""
    if not isinstance(payload, dict):
        return []
    found: List[Any] = []
    for name in FEED_HISTORY_FIELDS:
        if name not in payload:
            continue
        value = payload.get(name)
        if value in (None, "", [], {}):
            continue
        if name in ("activity", "log") and isinstance(value, str):
            continue
        _flatten_history(value, found)
        if found:
            return found
    return found


def _flatten_history(value: Any, out: List[Any]) -> None:
    if value is None:
        return
    if isinstance(value, str):
        text = value.strip()
        if text:
            out.append(text)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _flatten_history(item, out)
        return
    if isinstance(value, dict):
        if any(
            key in value
            for key in (
                "event",
                "kind",
                "action",
                "actor",
                "state",
                "status",
                "stage",
                "task",
                "release",
                "text",
                "work",
                "files",
                "changes",
                "diff",
            )
        ):
            out.append(value)
            return
        for item in value.values():
            _flatten_history(item, out)


def _feed_stage_text(raw: Any) -> Optional[str]:
    text = str(raw).strip() if raw not in (None, "") else ""
    return text or None


def _feed_release_stage(value: Any) -> Tuple[bool, Optional[str]]:
    """The stage one release object names, if it carries one."""
    if isinstance(value, dict):
        for name in RELEASE_STAGE_KEYS:
            if name in value:
                return True, _feed_stage_text(value.get(name))
    return False, None


def feed_activity_event(payload: Dict[str, Any], event: str) -> bool:
    """Whether one work event reports an action of the work or a quiet moment.

    The activity kinds name their actions directly; a step, tool or call report
    of the work carries the action it performed in its own fields, so it is an
    action report whichever kind the engine gives it.
    """
    if event in ACTIVITY_EVENT_KINDS or event in stream.ACTION_KINDS:
        return True
    if event in ("", "snapshot", "idle") or event in WORK_CHANGE_KINDS:
        return False
    if str(payload.get("work") or "").strip().lower() in ("task", "release"):
        return False
    if _feed_first(payload, FEED_ACTION_NAME_FIELDS) is None:
        return False
    explicit = any(
        name in payload
        for name in (
            "action",
            "tool",
            "tool_name",
            "operation",
            "target",
            "actor",
        )
    )
    if explicit:
        # A report naming an action and what it acted on is that action's
        # report, whatever kind of event it travelled in.
        return True
    if event == "progress":
        return False
    return _feed_first(payload, FEED_ACTION_NAME_FIELDS) is not None and any(
        name in payload for name in ("state", "status", "detail", "ok")
    )


def feed_stage(payload: Any) -> Tuple[bool, Optional[str]]:
    """The concrete release stage a snapshot or event names, if it names one.

    A snapshot and a release progress report carry the concrete stage the
    release has reached in a field of its own; the stage field beside it is the
    recorded status of the work, so it never stands in for the release stage.
    """
    if not isinstance(payload, dict):
        return False, None
    event = str(payload.get("event") or "").strip().lower()
    if event in ACTIVITY_EVENT_KINDS or event in stream.ACTION_KINDS:
        return False, None
    work = str(payload.get("work") or "").strip().lower()
    if event == "progress":
        # A task's progress report never moves the release stage.
        if work != "release":
            return False, None
        if RELEASE_STAGE_FIELD in payload:
            return True, _feed_stage_text(payload.get(RELEASE_STAGE_FIELD))
        found, stage = _feed_release_stage(payload.get("release"))
        if found:
            return True, stage
        return False, None
    if event and event != "snapshot":
        # Another report of the work names the release stage in its own field;
        # a task's own report never moves the release stage.
        if work == "task":
            return False, None
        if RELEASE_STAGE_FIELD in payload:
            return True, _feed_stage_text(payload.get(RELEASE_STAGE_FIELD))
        if work == "release" and "stage" in payload:
            return True, _feed_stage_text(payload.get("stage"))
        return False, None
    if RELEASE_STAGE_FIELD in payload:
        return True, _feed_stage_text(payload.get(RELEASE_STAGE_FIELD))
    if "release" in payload:
        value = payload.get("release")
        found, stage = _feed_release_stage(value)
        if found:
            return True, stage
        if isinstance(value, str):
            # The snapshot names its release by identifier; its stage is the
            # one the release list carries, when it carries one.
            releases = payload.get("releases")
            if isinstance(releases, list):
                for item in releases:
                    if (
                        isinstance(item, dict)
                        and str(item.get("id") or "").strip() == value.strip()
                    ):
                        found, stage = _feed_release_stage(item)
                        if found:
                            return True, stage
        return True, None
    if "releases" in payload:
        value = payload.get("releases")
        if isinstance(value, dict):
            found, stage = _feed_release_stage(value)
            return True, stage if found else None
        if isinstance(value, list):
            stage: Optional[str] = None
            for item in value:
                found, named = _feed_release_stage(item)
                if found and named:
                    stage = named
                elif isinstance(item, str) and item.strip():
                    stage = item.strip()
            return True, stage
        return True, None
    return False, None


def feed_task_entries(payload: Any) -> Optional[List[Dict[str, Any]]]:
    """The tasks a snapshot carries, or ``None`` when it carries none."""
    if not isinstance(payload, dict):
        return None
    if "tasks" in payload:
        value = payload.get("tasks")
        if value is None:
            return []
        return task_entries({"tasks": value})
    entries = task_entries(payload)
    if entries:
        return entries
    raw = payload.get("task")
    if isinstance(raw, dict):
        return [dict(raw)]
    return None


def feed_project_name(payload: Any, key: str) -> str:
    """The readable name of the project a snapshot or event concerns."""
    if isinstance(payload, dict):
        project = payload.get("project")
        if isinstance(project, dict):
            for name in ("name", "title", "id", "key"):
                value = project.get(name)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        # A work event carries the title of the task or release it moves, so
        # that title is never read as the project's name.
        names = ("name",) if payload.get("work") else ("name", "title")
        for name in names:
            value = payload.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return key


def feed_task_update(
    current: Sequence[Dict[str, Any]], entry: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """One task object applied to the tasks a project already has.

    A report that names its task by its identifier updates that task, and a
    report that names it only by its title updates the task the owner already
    saw under that title, so the same task is never listed twice under two
    names and its change is reported against the task already shown.
    """
    entry = {name: value for name, value in entry.items() if value is not None}
    if not any(entry.get(name) for name in ("id", "task_id", "title", "name")):
        return list(current)
    updated = [dict(item) for item in current]
    key = task_key(entry)
    identifiers = {
        str(entry.get(name) or "").strip().lower()
        for name in ("id", "task_id")
        if str(entry.get(name) or "").strip()
    }
    title = str(entry.get("title") or entry.get("name") or "").strip().lower()
    match = None
    for index, existing in enumerate(updated):
        if task_key(existing) == key:
            match = index
            break
    if match is None:
        for index, existing in enumerate(updated):
            existing_ids = {
                str(existing.get(name) or "").strip().lower()
                for name in ("id", "task_id")
                if str(existing.get(name) or "").strip()
            }
            existing_title = str(
                existing.get("title") or existing.get("name") or ""
            ).strip().lower()
            if identifiers and identifiers & existing_ids:
                match = index
                break
            if title and existing_title and title == existing_title:
                match = index
                break
            if identifiers and existing_title and existing_title in identifiers:
                # A report that puts the task's title in its identifier field
                # still moves the task the owner saw under that title.
                match = index
                break
    if match is not None:
        existing = updated[match]
        merged = dict(existing)
        merged.update(entry)
        for name in ("id", "task_id"):
            if existing.get(name):
                # The task keeps the identifier the owner already saw it under.
                merged[name] = existing[name]
        if not merged.get("title") and existing.get("title"):
            merged["title"] = existing["title"]
        if entry.get("status"):
            # The progress report's status is the task's state now; an older
            # alias beside it must not keep naming the state it left.
            merged.pop("state", None)
            merged.pop("phase", None)
        elif entry.get("state"):
            merged.pop("status", None)
            merged.pop("phase", None)
        updated[match] = merged
        return updated
    updated.append(entry)
    return updated


def feed_progress_task(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The task one progress event moves, or ``None`` when it moves no task.

    The task is named by the frame's own task field when it carries one, so a
    report of the work that carries another identifier beside it still moves
    the task the owner has already seen.
    """
    work = str(payload.get("work") or "").strip().lower()
    if work not in ("", "task"):
        return None
    entry: Dict[str, Any] = {}
    raw_task = payload.get("task")
    if isinstance(raw_task, dict):
        entry.update(
            {name: value for name, value in raw_task.items() if value is not None}
        )
    identifier: Any = None
    if isinstance(raw_task, (str, int, float)) and str(raw_task).strip():
        identifier = raw_task
    else:
        for name in ("task_id", "work_id", "id"):
            if (
                name == "id"
                and work != "task"
                and "task" not in payload
                and TASK_STAGE_FIELD not in payload
            ):
                continue
            candidate = payload.get(name)
            if isinstance(candidate, (str, int, float)) and str(candidate).strip():
                identifier = candidate
                break
    if identifier is not None and not entry.get("id"):
        entry["id"] = str(identifier).strip()
    status = None
    if work == "task":
        # A task progress report carries the task's new status in its stage
        # field and the concrete stage it passes through in task_stage; the
        # other state fields beside it do not name the status it entered.
        value = payload.get("stage")
        if isinstance(value, str) and value.strip():
            status = value.strip()
    if status is None:
        for name in ("status", "state", "phase"):
            value = payload.get(name)
            if isinstance(value, str) and value.strip():
                status = value.strip()
                break
    if status is None and not entry.get("state") and not entry.get("status"):
        value = payload.get("stage")
        if isinstance(value, str) and value.strip():
            status = value.strip()
    if status is not None:
        entry["status"] = status
    stage = payload.get(TASK_STAGE_FIELD)
    if isinstance(stage, str) and stage.strip():
        entry[TASK_STAGE_FIELD] = stage.strip()
    elif (
        work != "task"
        and isinstance(payload.get("stage"), str)
        and payload["stage"].strip()
    ):
        entry["stage"] = payload["stage"].strip()
    title = payload.get("title")
    if title is None:
        title = payload.get("name")
    if isinstance(title, str) and title.strip():
        entry["title"] = title.strip()
    if not entry.get("id") and not entry.get("title"):
        return None
    return entry


def feed_event_tasks(
    current: Sequence[Dict[str, Any]], payload: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """The tasks an event leaves a project with, from what it names.

    A progress report may carry the release's task counts under the same
    ``tasks`` field a snapshot lists its tasks in; a count is not a task list,
    so it never replaces the tasks the project already has.
    """
    if "tasks" in payload:
        value = payload.get("tasks")
        if value is None:
            return []
        listed = task_entries({"tasks": value})
        if listed or isinstance(value, list):
            return listed
    event = str(payload.get("event") or "").strip().lower()
    if event in ACTIVITY_EVENT_KINDS or event in stream.ACTION_KINDS:
        # An action's state belongs to the action, not to a task.
        return list(current)
    entry = feed_progress_task(payload)
    if entry is None:
        raw = payload.get("task")
        if isinstance(raw, dict):
            return feed_task_update(current, dict(raw))
        return list(current)
    return feed_task_update(current, entry)


# The owner a question reported to the session takes when the caller names none:
# the request running at that moment, which is the one that asked it.
_OWNER = object()


class InteractiveSession:
    """One continuous conversation with the engine's project agent.

    The session opens in the project workspace and stays open across requests.
    The answer appears while it is being written, and the owner can compose,
    submit and interrupt meanwhile while the dialog is moved through.
    """

    def __init__(
        self,
        engine: Engine,
        store: Session,
        out: TextIO,
        inp: TextIO,
        terminal: Optional[Terminal] = None,
        size: Optional[Tuple[int, int]] = None,
        place: Optional[str] = None,
        daemon: Optional[Daemon] = None,
        remote_address: Optional[str] = None,
        token: Optional[str] = None,
    ) -> None:
        self.engine = engine
        self.daemon = (
            daemon
            if daemon is not None
            else Daemon(engine, remote_address=remote_address, token=token)
        )
        self.store = store
        self.out = out
        self.input = inp
        self.terminal = (
            terminal if terminal is not None else Terminal(out, inp, size)
        )
        self.stopped = False
        # The project of this session is decided when it opens, from the startup
        # folder alone; the project the engine is working on and a selection an
        # earlier session left behind never decide it. Until then the session
        # names no project.
        self.project: Optional[str] = None
        # How the project was determined: the startup folder, the owner's own
        # switch during this session, no project at all, or a project that could
        # not be determined. The last one is stated plainly instead of being
        # presented as no project being set.
        self.origin = NONE
        self.folder_failure: Optional[str] = None
        self.lang = "en"
        # The language of the last accepted message: a message without a
        # signal of its own keeps it even while an earlier answer still runs.
        self.next_lang = "en"
        self.last_state: Optional[str] = None
        # What a terminal keeps of the state: the project and the release in
        # its journal, and the compact working-state section it draws in place.
        # The section keeps its two rows from the session's first moment, so its
        # size and its place never change as the work moves.
        self.state_journal: List[str] = []
        self.section: List[str] = [""] * MAX_SECTION_ROWS
        # The block under the input window, as it was last composed: its two
        # rows keep their place and change in place as the work moves.
        self.block: List[str] = [""] * BLOCK_ROWS
        # The project's tasks and the stage its release reported, as they were
        # last read, so the section can be composed again as the work moves.
        self.work_entries: List[Dict[str, Any]] = []
        # With no project set, each project the daemon holds with its own name,
        # its own tasks and its own release stage, in the order the daemon names
        # them, so the work area attributes every task line to the project it
        # belongs to and never substitutes one project's rows for another's.
        self.project_work: List[
            Tuple[str, str, List[Dict[str, Any]], Optional[str]]
        ] = []
        # Whether the daemon's report states each project's own state. Such a
        # report shows every project's own work under its own name beside the
        # daemon's list; a report that names only its projects keeps the compact
        # unfiltered section of every project's work.
        self.project_states = False
        self.release_stage: Optional[str] = None
        # The release the engine reports as the current one, as it names it, so
        # the block under the input window names the same release the engine
        # does and never one the engine no longer reports. The marker is the
        # release the task listing is scoped to, and the counts are how many of
        # that release's tasks the engine reports finished out of its total.
        self.release_name: Optional[str] = None
        self.release_marker: Any = None
        self.release_counts: Optional[Tuple[int, int]] = None
        # Every name the engine gave a release, so a report that names the
        # release only by identifier reads as its readable name and the block
        # never alternates between two strings for one release.
        self.release_labels: Dict[str, Tuple[int, str]] = {}
        # The task states and release stages the session last saw for each
        # project, so only the changes the engine reports are shown as activity
        # entries and nothing is repeated while the report stays the same.
        self.activity_tasks: Dict[str, Dict[str, Dict[str, str]]] = {}
        self.activity_stages: Dict[str, Optional[str]] = {}
        # The task states each project has ever reported, so a transition an
        # event reports is still stated as a change when the snapshot beside it
        # no longer carries the task it left.
        self.task_state_history: Dict[str, Dict[str, Dict[str, str]]] = {}
        # The release stage each project last reported, read on that project's
        # own key with no project set, so every project's state follows its own
        # release and no project's stage stands in for another's.
        self.project_stages: Dict[str, Optional[str]] = {}
        # The task the session watched as in progress while a request ran, and
        # the outcome that request reached. They are what the section settles on
        # when the work ends, and they are cleared when the next work starts.
        self.running_task: Optional[str] = None
        self.work_outcome: Optional[str] = None
        # The task the session watched in progress during the current work, kept
        # so that work which ends in failure or interruption still names what it
        # was doing when a report of the work that arrived before the end no
        # longer names a task in progress.
        self.worked_task: Optional[str] = None
        # The position of the last settle of the work, taken as it settled. A
        # report the daemon delivered before that position describes the work
        # as it stood before it ended; one delivered after it is the work as
        # it stands now.
        self.work_serial = 0
        # The live work-event subscription and the state it last reported, per
        # project, as a snapshot established it and later events moved it.
        self.work_feed: Optional[WorkFeed] = None
        self.feed_projects: Dict[str, Dict[str, Any]] = {}
        self.feed_failure: Optional[str] = None
        # The concrete actions the live feed reported, by identifier and, when
        # a report names none, by what it did and acted on, so a running action
        # is updated in place and a retry stands beside it.
        self.feed_action_items: Dict[str, Item] = {}
        self.feed_action_by_key: Dict[tuple, Item] = {}
        self.feed_retries: Dict[str, int] = {}
        # The history entries the work already reported when the session joined
        # it, so a restored subscription never writes one of them twice.
        self.feed_history_seen: set = set()
        self.feed_proposals_seen: set = set()
        self.feed_sequence = 0
        # The actions the owner's own request stream already showed, so a work
        # event of the same action never shows it a second time.
        self.stream_action_ids: set = set()
        self.stream_action_items: Dict[str, Item] = {}
        self.stream_action_keys: Dict[tuple, Item] = {}
        # The actions each source reported in order, so a request action and
        # the live work feed's report of the same action — each with its own
        # identifier — are paired and shown once.
        self.stream_action_list: Dict[tuple, List[Item]] = {}
        self.feed_action_list: Dict[tuple, List[Item]] = {}
        # Whether the release row of the work state follows the release stage,
        # and the value it states before the stage is named on it.
        self.release_row_stage_driven = False
        self.release_row_base = ""
        # Whether a request is in flight and the concrete action the engine
        # reported for it last. While a request runs the indicator stays on the
        # screen; it is removed as soon as the turn ends.
        self.indicator_on = False
        self.indicator_action: Optional[str] = None
        # Whether the running-action area keeps its fixed rows for this request.
        self.action_pin = False
        # The state-read failure stated last, so one outage is stated once
        # instead of on every read.
        self.state_failure: Optional[str] = None
        # The four regions and the composed input.
        self.composition = Composition(_screen_labels(self.lang), self.reply_style())
        self.composer = Composer()
        # The input line is edited by the owner's keys and read when the screen
        # is drawn, so the two never see it half changed.
        self.input_lock = threading.RLock()
        # A value being asked for without echo: the keys of the value never
        # reach the input window, the conversation or the input history.
        self.secret_prompt: Optional[Dict[str, Any]] = None
        self.secret_lock = threading.RLock()
        # The engine's commands offered after a slash, and where the list stands.
        self.suggest = slash.Suggestions()
        # The working place the session is held in — the directory the client
        # was started in unless the caller says otherwise. The conversation
        # belongs to it and is opened for it here, never for an unnamed place.
        self.place = os.path.abspath(place if place is not None else os.getcwd())
        # The conversation this working place already had: it is shown again in
        # its place and continued, as if the session had never ended.
        self.transcript = Transcript(store.path.parent / "conversations", self.place)
        restored = self.transcript.load()
        self.restored_count = len(restored)
        self.composition.blocks.extend(restored)
        self.keep_lock = threading.Lock()
        # Output that is not a terminal is a captured stream: each line is
        # written as it is, without being re-wrapped for a screen width.
        self.log_painter = LogPainter(self._log_write, LOG_WIDTH)
        # A terminal is drawn as a journal with a live region below it; it is
        # made when the session first draws on one.
        self.screen_painter: Optional[ScreenPainter] = None
        self.decoder = KeyDecoder()
        self.paint_lock = threading.RLock()
        # A read of the state and a request that changes what it reports never
        # overlap, so the state shown is never one the session already left.
        self.state_lock = threading.RLock()
        # The short engine commands never overlap each other either: a read
        # made beside the input and an answer the owner gives are separate
        # processes of one engine, and the engine's own session is shared.
        self.engine_lock = threading.RLock()
        self.queue_lock = threading.Lock()
        # The answer that is arriving and the messages accepted behind it.
        self.worker: Optional[stream.Runner] = None
        self.worker_thread: Optional[threading.Thread] = None
        self.result: Optional[stream.Result] = None
        # Whether a request is being carried out, from its first moment until
        # its answer has ended. A request that starts before its engine process
        # exists still reads as running, not as idle.
        self.active = False
        # An interrupt that arrives before the request's runner exists is kept
        # and applied to the runner as soon as it is made.
        self.interrupt_pending = False
        self.queued: List[Dict[str, Any]] = []
        self.leave_requested = False
        # The work progress reports the request's own stream delivered while a
        # request runs: they are applied on the thread that holds the work state
        # and never on the stream's reader thread, so the request keeps reading
        # its answer while the work state it reports is applied.
        self.pending_work_reports: List[Dict[str, Any]] = []
        self.work_reports_lock = threading.Lock()
        # The read beside the input, and the moment of the last one.
        self.state_reader: Optional[threading.Thread] = None
        self.state_read_lock = threading.Lock()
        self.state_read_at = 0.0
        # The live work feed is applied beside the input as well, never on the
        # path that reads a keystroke.
        self.feed_worker: Optional[threading.Thread] = None
        self.feed_stop = threading.Event()
        # The proposal the agent is waiting for an answer to, and whether the
        # request that carried it has already been answered.
        self.proposal: Optional[Dict[str, Any]] = None
        self.proposal_lock = threading.Lock()
        self.decided = False
        # The proposal the screen already shows while it waits for the owner's
        # decision: while nothing about it changes the screen is not drawn
        # again, so waiting for the decision writes nothing to the terminal.
        self.proposal_shown: Optional[tuple] = None
        # The questions the agent put and is waiting to hear about, in the order
        # it asked them, the answer being given to the first of them, the
        # questions already answered — each by what it asked and offered, so a
        # question is never answered twice and a set that shares one identifier
        # is never taken for one question — how many of the set are answered, so
        # the surface says which one it is on, and the request that asked each
        # one, so an answer is written on the input of the request that asked it
        # and never on another request's.
        self.questions: List[Dict[str, Any]] = []
        self.question_input = question_input(None)
        self.answered_questions: set = set()
        self.questions_answered = 0
        self.question_owners: Dict[Any, Any] = {}
        # The project each question was reported for, so an answer given to a
        # question the engine keeps in its own state reaches it with that key.
        self.question_projects: Dict[Any, Optional[str]] = {}
        # The questions the engine's own state reported, and the ones the last
        # read found: a question the engine no longer waits for stops being
        # shown, while one a request is still answering keeps its place.
        self.state_question_keys: set = set()
        self.question_lock = threading.RLock()
        # The latest message of every project the daemon reported, shown with no
        # project set, the place each project's message holds so a change of one
        # project's work leaves the other projects' messages where they are, and
        # the ones already shown, so none is written twice.
        self.daemon_messages: List[str] = []
        self.daemon_index: Dict[Any, int] = {}
        # The questions the daemon's own report last named, so a report it
        # could not give drops none of them.
        self.daemon_question_keys: set = set()
        # The message already shown for each project, so a report that says the
        # same is not repeated while a changed one is written again.
        self.daemon_shown: Dict[Any, str] = {}
        # The daemon's newest own listing of the projects it holds, as it wrote
        # it, kept in the work area of no project so every project's identity and
        # its own state stay whole on the screen as the work moves.
        self.daemon_listing: str = ""
        # The unfiltered list of every project as the work area shows it, with
        # its own closing rule, drawn with the per-project work rows.
        self.listing_region: List[str] = []
        # Whether the engine answered a supported version. A session opened on
        # an engine that could not be confirmed still runs: the failure is
        # stated in the session, and every later request retries the
        # confirmation instead of ending the session.
        self.engine_ready = True
        self.startup_failure: Optional[str] = None
        # The version the running engine reported for itself, or ``None`` when
        # it reported none that can be read. The startup identity states this
        # value and never a default or a remembered one.
        self.engine_version: Optional[str] = None
        # Whether the running engine reports itself configured: ``None`` until
        # the engine reports its state, ``False`` for an unconfigured engine.
        self.configured: Optional[bool] = None
        # The settings the engine reported as missing or unusable and its own
        # explanation of what it still requires, shown as the engine sent them.
        self.configuration_missing: Tuple[str, ...] = ()
        self.configuration_requirements: Tuple[str, ...] = ()
        # The notices stating the unconfigured state shown in this session, so
        # the state leaving removes what the session itself stated.
        self.state_notice_items: List[Item] = []
        self.unconfigured_active = False
        # A remote target whose settings are unusable is refused before any
        # connection, operation or local action; the session still opens to
        # state the refusal and repeats it on every request.
        remote_error = getattr(self.daemon, "remote_error", None)
        if getattr(self.daemon, "is_remote", False) and remote_error is not None:
            self.engine_ready = False
            self.startup_failure = remote_error.message
        # The state region states what the session already knows, from its
        # first moment, and the engine's own state follows when it is read.
        self.sync_work()

    # -- output ---------------------------------------------------------

    def reply_style(self) -> str:
        """How the agent's replies are presented on the surface in use.

        Only a terminal the owner reads shows a reply as its constructs; text
        captured from the session, like the parameterised and scripted output,
        stays exactly as it was written.
        """
        if not self.terminal.is_tty():
            return markup.RAW
        return markup.COLOUR if self.terminal.colour() else markup.MARKUP

    def identity_block(self, width: int) -> List[str]:
        """The startup identity block for a display ``width`` cells wide."""
        return identity_lines(width, __version__, self.engine_version)

    def _log_write(self, text: str) -> None:
        """Write the composition to output that is not a terminal."""
        with self.paint_lock:
            self.out.write(text)
            self.out.flush()

    def _set_language(self) -> None:
        self.composition.set_labels(_screen_labels(self.lang))

    def _use_language(self, lang: str, fresh: bool = False) -> None:
        """Speak ``lang`` from now on.

        ``fresh`` drops the retained engine state, which was composed in the
        previous language; the next refresh reads it again in this one. A
        language that arrives only with a queued message is applied when that
        message starts, so the answer already running keeps its own language.
        """
        if lang == self.lang:
            return
        self.lang = lang
        self._set_language()
        if self.unconfigured_active:
            self.show_unconfigured_state()
        if fresh:
            self.last_state = None
            self.state_journal = []
            self.section = [redact(line) for line in self.section_lines()]
            self.sync_work()

    # -- conversation ----------------------------------------------------

    def keep(self) -> None:
        """Keep the completed turns of the conversation durably.

        Keeping never holds the dialogue back: a conversation that cannot be
        written still shows and still takes the next message.
        """
        with self.keep_lock:
            self.transcript.sync(
                [
                    block
                    for block in self.composition.blocks
                    if not getattr(block, "waiting", False)
                ]
            )

    def context_lines(self, block: Block) -> Optional[str]:
        """One turn of the conversation as the agent reads it again.

        An owner message is read as the conversation holds it. An answer is
        read as everything it held: the text the agent gave, the actions it
        took and the changes it proposed with the decision taken on each —
        because a continued conversation has to know what was done and decided,
        not only what was said. A reply cut short is read with the fact that it
        was interrupted.
        """
        if getattr(block, "discarded", False):
            return None
        if block.role == "owner":
            return CONTEXT_OWNER + block.text if block.text.strip() else None
        parts = [
            part
            for part in (self.context_item(item) for item in list(block.items))
            if part
        ]
        if block.state == INTERRUPTED:
            parts.append(self.composition.labels["interrupted"])
        return CONTEXT_AGENT + "\n".join(parts) if parts else None

    def context_item(self, item: Item) -> Optional[str]:
        """One piece of an earlier answer as the agent reads it again.

        The agent's own text, the actions it took and the changes it proposed —
        with the decision taken on each — are the agent's side of the
        conversation. The session's own wording is the client speaking, not a
        turn the agent gave, so it is not carried back.
        """
        if item.kind == TEXT:
            return str(item.data.get("text") or "") or None
        if item.kind == ACTION:
            return self.context_action(item.data)
        if item.kind == PROPOSAL:
            return self.context_proposal(item.data)
        return None

    def context_action(self, data: Dict[str, Any]) -> Optional[str]:
        """One action the agent took, with what it acted on and how it ended."""
        name = str(data.get("name") or "")
        if not name:
            return None
        line = CONTEXT_ACTION + name
        target = str(data.get("target") or "")
        if target:
            line += " " + target
        line += " [" + self.composition.action_outcome(data) + "]"
        reason = str(data.get("reason") or "")
        if reason:
            line += " " + reason
        return line

    def context_proposal(self, data: Dict[str, Any]) -> Optional[str]:
        """One change the agent proposed, with the files and the owner's decision."""
        files = [
            entry for entry in list(data.get("files") or []) if isinstance(entry, dict)
        ]
        names = [str(entry.get("name") or "") for entry in files]
        names = [name for name in names if name]
        if not names:
            return None
        added, removed = self.composition.proposal_totals(files)
        line = CONTEXT_CHANGES + ", ".join(names) + " (+%d -%d)" % (added, removed)
        decision = str(data.get("decision") or "")
        if decision:
            line += " [" + decision + "]"
        return line

    def composed(self, earlier: Sequence[Block], text: str) -> Tuple[str, int]:
        """The request for one message, and how many earlier turns it left out.

        The owner's message comes first and whole. The earlier turns of the
        conversation follow it in the order they happened, each as everything it
        held — the words, the actions with their results, the changes proposed
        with the decision taken on each — so the next answer is given inside
        that same conversation instead of opening a fresh one. A conversation
        longer than one request can hold carries the turns nearest the message:
        the message itself is never shortened, and the request states how many
        earlier turns it left out.
        """
        turns = [
            line
            for line in (self.context_lines(block) for block in earlier)
            if line
        ]
        if not turns:
            return text, 0
        opening = "\n\n" + CONTEXT_OPENING + "\n"
        room = (
            CONTEXT_BUDGET_BYTES
            - CONTEXT_ENVELOPE_BYTES
            - len(text.encode("utf-8"))
            - len(opening.encode("utf-8"))
            - len(CONTEXT_LEFT_OUT.encode("utf-8"))
            # Room for the count itself, whatever its number of digits.
            - len("\n999999")
        )
        carried: List[str] = []
        carried_bytes = 0
        # The turns nearest the message are the ones that are carried; the
        # reading stops at the first turn that does not fit, so what is carried
        # is always a run of the most recent turns in their own order.
        for line in reversed(turns):
            size = len(line.encode("utf-8")) + 1
            if carried_bytes + size > room:
                break
            carried.append(line)
            carried_bytes += size
        carried.reverse()
        left_out = len(turns) - len(carried)
        parts = [text, "", CONTEXT_OPENING]
        parts.extend(carried)
        if left_out:
            parts.append(CONTEXT_LEFT_OUT % left_out)
        request = "\n".join(parts)
        if len(request.encode("utf-8")) > CONTEXT_BUDGET_BYTES - CONTEXT_ENVELOPE_BYTES:
            # Nothing fits beside a message of that size: it travels whole and
            # alone, and the owner is told what did not come with it.
            return text, left_out
        return request, left_out

    def note_left_out(self, count: int) -> None:
        """Tell the owner how many earlier turns this request could not carry."""
        self.notice(_message("earlier_left_out", self.lang) % count, masked=False)

    def write(self, text: str = "", end: str = "\n", masked: bool = True) -> None:
        """Show text to the owner, masking key material unless it is our own."""
        self.notice(text, masked=masked)

    def notice(
        self, text: str, state: str = DONE, masked: bool = True
    ) -> None:
        """Add one line of the session's own wording to the dialog."""
        if not text:
            return
        shown = redact(text) if masked else text
        created = self.composition.live() is None
        self.composition.add(Item(NOTICE, {"text": shown}))
        if created:
            self.composition.finish(state)
        self.keep()
        self.paint()

    def project_line(self) -> str:
        """The project the session is on, and how it was determined.

        A project taken from the startup folder and one the owner switched to
        read differently, so the owner can tell why this project is shown. A
        session with no project says that plainly, and one whose folder could
        not be consulted states that the project is undetermined instead of
        presenting itself as having no project.
        """
        if self.project:
            if self.origin == FOLDER:
                return _message("project_from_folder", self.lang) % self.project
            if self.origin == SELECTION:
                return _message("project_selected", self.lang) % self.project
            return _message("project", self.lang) % self.project
        if self.origin == UNKNOWN:
            return _message("project_unknown", self.lang)
        return _message("project_none", self.lang)

    def resolve_active_project(self) -> None:
        """Decide the session's project once, before the first screen appears.

        The project is resolved when the session opens and never again, so an
        explicit switch the owner makes later is not overwritten by the folder.
        A folder that could not be consulted is kept and stated.
        """
        if self.stopped or not self.engine_ready:
            return
        resolution = resolve_project(self.daemon, self.place)
        self.project = resolution.project
        self.origin = resolution.origin
        self.folder_failure = resolution.folder_failure
        # The state kept for the previous project belongs to that project, so
        # the section is drawn again for the project the session is now on.
        self.last_state = None
        self.state_journal = []
        self.work_entries = []
        self.project_work = []
        self.project_states = False
        self.daemon_listing = ""
        self.release_stage = None
        self.release_name = None
        self.release_marker = None
        self.release_counts = None
        self.activity_tasks = {}
        self.activity_stages = {}
        self.task_state_history = {}
        self.project_stages = {}
        self.running_task = None
        self.work_outcome = None
        self.worked_task = None
        self.section = [""] * MAX_SECTION_ROWS
        self.block = [""] * BLOCK_ROWS
        self.sync_work()

    def show_failure(self, exc: EngineError) -> None:
        """State the failure in the owner's language, quoting the engine."""
        self.notice(
            "\n".join(
                [
                    _message("failure", self.lang),
                    _message("engine_quote", self.lang)
                    % redact(failure_statement(exc), keep_places=True),
                    _message("next_step", self.lang),
                ]
            ),
            state=FAILED,
            masked=False,
        )

    # -- proposals -------------------------------------------------------

    def pending_proposal(self) -> Optional[Dict[str, Any]]:
        """The proposal the agent is waiting to hear about, if one is."""
        with self.proposal_lock:
            return self.proposal

    def offer_proposal(self, data: Dict[str, Any]) -> None:
        """Show what the agent proposes to change and ask for the decision.

        The diff of every affected file is shown before any of it is applied,
        because the engine is waiting for the answer. A proposal that names no
        file changes shows no diff and asks nothing.
        """
        files = self.mask_files(data.get("files") or [])
        if not files:
            return
        item = Item(
            PROPOSAL, {"id": str(data.get("id") or ""), "files": files}
        )
        with self.proposal_lock:
            self.proposal = item.data
            self.decided = False
        self.composition.add(item)
        self.sync_work()
        self.paint()

    def mask_files(self, files: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The proposal as it is shown, with key material masked.

        Only a value that names a secret is replaced; the file names and the
        lines are otherwise exactly the ones the agent proposed.
        """
        masked: List[Dict[str, Any]] = []
        for entry in files:
            shown: Dict[str, Any] = {
                "name": redact(str(entry.get("name") or "")),
                "rows": [
                    [str(row[0]), redact(str(row[1]))]
                    for row in entry.get("rows") or []
                ],
            }
            if entry.get("missing") is not None:
                shown["missing"] = redact(str(entry.get("missing") or ""))
            masked.append(shown)
        return masked

    def forget_proposal(self) -> None:
        """Drop the proposal state of the request that has just ended."""
        with self.proposal_lock:
            self.proposal = None
            self.decided = False

    def decide(self, accepted: bool) -> None:
        """Deliver the owner's decision as the answer to the proposal."""
        with self.proposal_lock:
            pending = self.proposal
            self.proposal = None
        if pending is None:
            return
        files = len(pending.get("files") or [])
        answer = {
            "proposal": str(pending.get("id") or ""),
            "decision": "accept" if accepted else "reject",
        }
        runner = self.worker
        delivered = (
            runner is not None and runner.running() and runner.answer(answer)
        )
        self.sync_work()
        if not delivered:
            # Nothing is treated as accepted, and the session says what failed
            # and what to do next.
            self.notice(
                _message("decision_undelivered", self.lang)
                % _message("decision_gone", self.lang),
                masked=False,
            )
            return
        self.decided = True
        if (
            runner is not None
            and runner.finished
            and not self.runner_waits(runner)
            and self.pending_proposal() is None
        ):
            runner.end_input()
        self.mark_decision(pending, "accept" if accepted else "reject")
        self.notice(
            _message(
                "decision_accepted" if accepted else "decision_rejected", self.lang
            )
            % files,
            masked=False,
        )

    def mark_decision(self, proposal: Dict[str, Any], decision: str) -> None:
        """Keep the owner's decision with the proposal it was taken on.

        The decision is part of what the conversation held, so the entry keeps
        it: the restored session shows the same exchange and a continued
        conversation knows what was decided, not only what was proposed.
        """
        proposal["decision"] = decision
        self.keep()

    def cancel_proposal(self) -> None:
        """Leave the proposal undecided: nothing is applied, the session stays."""
        self.leave_undecided("decision_cancelled")

    def abandon_proposal(self) -> None:
        """Leave the proposal undecided because the session is ending."""
        self.leave_undecided("decision_ended")

    def leave_undecided(self, wording: str) -> None:
        """Leave the pending proposal without an answer, stating why.

        No answer is sent, so the change can never be applied: the request that
        waits for one is stopped instead.
        """
        with self.proposal_lock:
            pending = self.proposal
            self.proposal = None
        if pending is None:
            return
        runner = self.worker
        if runner is not None and runner.running():
            runner.interrupt()
        self.sync_work()
        self.mark_decision(pending, "undecided")
        self.notice(_message(wording, self.lang), masked=False)

    def proposal_failure(self) -> None:
        """State that a proposal the failed request carried is not accepted."""
        with self.proposal_lock:
            pending = self.proposal
            self.proposal = None
            decided = self.decided
        if pending is None and not decided:
            return
        if pending is not None:
            self.mark_decision(pending, "undecided")
        self.notice(
            _message(
                "decision_error_undecided"
                if pending is not None
                else "decision_error_after",
                self.lang,
            ),
            masked=False,
        )

    def decide_with(self, key: Key) -> bool:
        """Act on one key while a proposal waits: decide, cancel or read on.

        Any other key is swallowed: typed text neither reaches the agent nor
        waits behind the decision, and the input the owner already had stays as
        it was.
        """
        if key.name in ("interrupt", "escape"):
            self.cancel_proposal()
            return True
        if key.name == "char":
            choice = key.text.strip().lower()
            if choice in ACCEPT_KEYS:
                self.decide(True)
                return True
            if choice in REJECT_KEYS:
                self.decide(False)
                return True
        return key.name not in DECISION_PASSTHROUGH_KEYS

    # -- questions -------------------------------------------------------

    def pending_questions(self) -> List[Dict[str, Any]]:
        """The questions the engine still reports as pending, in the order asked."""
        with self.question_lock:
            return list(self.questions)

    def current_question(self) -> Optional[Dict[str, Any]]:
        """The question being answered: the first one the engine is waiting for."""
        with self.question_lock:
            return self.questions[0] if self.questions else None

    def current_input(self) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
        """The question being answered and the answer being given to it.

        Both are read together, so a report that arrives while a key is acted on
        can never make the words meant for one question the answer to another.
        """
        with self.question_lock:
            question = self.questions[0] if self.questions else None
            return question, self.question_input

    def report_question(
        self, data: Dict[str, Any], projects: Sequence[str] = ()
    ) -> None:
        """Take one report of a question: show it while it waits, drop it once over.

        A report may carry one question or a whole set of them; each question of
        the set is taken on its own, in the order the set gives them. ``projects``
        names the project the report belongs to, so the answer given to it
        reaches the work that waits for it.
        """
        project = next(
            (name.strip() for name in projects if name and name.strip()), None
        )
        questions = data.get("questions")
        if isinstance(questions, (list, tuple)):
            for question in questions:
                self.take_question(question, project)
        else:
            self.take_question(data, project)
        self.sync_work()
        self.paint()

    def take_question(
        self, data: Dict[str, Any], project: Optional[str] = None
    ) -> None:
        """Show one reported question while it waits, or drop it once it is over."""
        state = str(data.get("state") or stream.QUESTION_PENDING)
        if state != stream.QUESTION_PENDING:
            # An answered or a withdrawn question is no longer the owner's to
            # answer, so it stops being displayed.
            self.forget_question(data)
        else:
            self.keep_question(data, project=project)

    def keep_question(
        self,
        data: Dict[str, Any],
        owner: Any = _OWNER,
        project: Optional[str] = None,
    ) -> bool:
        """Show one pending question, and never ask one already answered again.

        ``owner`` is the request that asked it; a question the engine's own
        state reported has none, and is delivered with the engine's answer
        command on the project it was reported for.
        """
        asked_by = self.worker if owner is _OWNER else owner
        shown = dict(data)
        shown["state"] = stream.QUESTION_PENDING
        key = question_key(shown)
        # The project the question names comes first: a question the engine
        # reports in its own state is answered on the work waiting for it.
        named = str(shown.get("project") or "").strip() or (project or "").strip() or None
        with self.question_lock:
            if key in self.answered_questions:
                return False
            for position, existing in enumerate(self.questions):
                if question_key(existing) == key:
                    # The same question reported again keeps the answer the
                    # owner is already giving to it.
                    self.questions[position] = shown
                    if self.question_owners.get(key) is None and asked_by is not None:
                        self.question_owners[key] = asked_by
                    if named and not self.question_projects.get(key):
                        # A report that names the project after one that did not
                        # makes the answer reach the work waiting for it.
                        self.question_projects[key] = named
                    return True
            self.questions.append(shown)
            self.question_owners[key] = asked_by
            self.question_projects[key] = named
            if len(self.questions) == 1:
                self.question_input = question_input(shown)
            return True

    def collect_questions(
        self, answer: Any, project: Optional[str] = None
    ) -> set:
        """Show the pending questions one engine answer reports, and name them.

        The engine keeps the questions it waits for in the state it reports, so
        a question asked while the owner was away is still shown when that state
        is read. Each question keeps the project it was reported for, so the
        answer given to it is delivered there.
        """
        keys = set()
        for question in stream.questions_in(answer):
            if question.get("state") != stream.QUESTION_PENDING:
                continue
            if self.keep_question(question, owner=None, project=project):
                keys.add(question_key(question))
        return keys

    def settle_state_questions(self, reported: set) -> bool:
        """Stop showing the questions the engine's state no longer reports.

        Only a question no request is answering is dropped: a question a
        running request still waits for stays where it is, and a question the
        owner already answered is never shown again.
        """
        dropped = False
        with self.question_lock:
            before = self.questions[0] if self.questions else None
            known = self.state_question_keys - reported
            if known:
                kept = []
                for item in self.questions:
                    key = question_key(item)
                    if key in known and self.question_owners.get(key) is None:
                        self.question_owners.pop(key, None)
                        self.question_projects.pop(key, None)
                        dropped = True
                        continue
                    kept.append(item)
                self.questions = kept
            self.state_question_keys = set(reported)
            after = self.questions[0] if self.questions else None
            if after is not before:
                self.question_input = question_input(after)
        return dropped

    def question_owner(self, question: Optional[Dict[str, Any]]) -> Any:
        """The request that asked one question, or ``None`` when it is not known."""
        if question is None:
            return None
        with self.question_lock:
            return self.question_owners.get(question_key(question))

    def question_project(self, question: Optional[Dict[str, Any]]) -> Optional[str]:
        """The project one question was reported for, when it names one."""
        if question is None:
            return None
        with self.question_lock:
            return self.question_projects.get(question_key(question)) or self.project

    def runner_waits(self, runner: Any) -> bool:
        """Whether a question the request ``runner`` asked still waits for the owner."""
        with self.question_lock:
            return any(owner is runner for owner in self.question_owners.values())

    def forget_question(self, data: Dict[str, Any]) -> bool:
        """Drop the question a report says is over.

        A report that names what the question asks drops exactly that question.
        A report that names only an identifier several questions share, or names
        nothing at all, is the end of the first of them still waiting, which is
        the one the owner could have answered.
        """
        identifier = str(data.get("id") or "")
        text = " ".join(str(data.get("text") or "").split())
        options = list(data.get("options") or [])
        with self.question_lock:
            before = self.questions[0] if self.questions else None
            kept: List[Dict[str, Any]] = []
            dropped = False
            for item in self.questions:
                if not dropped and question_over(item, identifier, text, options):
                    dropped = True
                    self.question_owners.pop(question_key(item), None)
                    self.question_projects.pop(question_key(item), None)
                    continue
                kept.append(item)
            if not dropped:
                return False
            self.questions = kept
            after = kept[0] if kept else None
            if after is not before:
                self.question_input = question_input(after)
            return True

    def drop_question(self, question: Dict[str, Any]) -> None:
        """Stop showing one question whose answer was delivered."""
        key = question_key(question)
        identifier = str(question.get("id") or "")
        with self.question_lock:
            before = self.questions[0] if self.questions else None
            kept = [item for item in self.questions if question_key(item) != key]
            if len(kept) == len(self.questions):
                # The question was reported again while it was being answered,
                # so the one being answered is the first that names it.
                kept, dropped = [], False
                for item in self.questions:
                    if not dropped and str(item.get("id") or "") == identifier:
                        dropped = True
                        continue
                    kept.append(item)
            self.questions = kept
            self.question_owners.pop(key, None)
            self.question_projects.pop(key, None)
            after = kept[0] if kept else None
            if after is not before:
                self.question_input = question_input(after)

    def clear_questions(self) -> bool:
        """Drop every pending question, whoever asked it."""
        with self.question_lock:
            had = bool(self.questions)
            self.questions = []
            self.questions_answered = 0
            self.answered_questions = set()
            self.question_owners = {}
            self.question_projects = {}
            self.state_question_keys = set()
            self.question_input = question_input(None)
        return had

    def settle_questions(self) -> bool:
        """Keep the questions a finished request left unanswered waiting.

        A request that ends takes its own bookkeeping with it: the questions the
        owner answered are never asked again by the set that asked them, and one
        the owner never answered keeps its place and keeps waiting, so a
        question stays on the screen until the owner decides it or leaves it.
        """
        with self.question_lock:
            had = bool(self.questions)
            self.questions_answered = 0
            self.answered_questions = set()
            if not self.questions:
                self.question_input = question_input(None)
            return had

    def show_question(self) -> None:
        """Compose the question surface from what the session holds.

        The surface is drawn in place, so the highlight, the checkboxes and the
        written answer follow every keystroke without a line being added, and it
        stops being drawn as soon as no question is pending.
        """
        with self.question_lock:
            questions = [dict(question) for question in self.questions]
            answered = self.questions_answered
            state = dict(self.question_input)
        if not questions:
            self.composition.set_question(None)
            return
        options = list(questions[0].get("options") or [])
        choice = int(state.get("choice", -1))
        self.composition.set_question(
            {
                "questions": questions,
                "position": answered + 1,
                "total": answered + len(questions),
                "choice": choice if 0 <= choice < len(options) else -1,
                "checked": list(state.get("checked") or []),
                "text": str(state.get("text") or ""),
                "required": bool(state.get("required")),
            }
        )

    def answer_with(self, key: Key) -> bool:
        """Act on one key while a question waits: choose, type, confirm or leave.

        The keyboard belongs to the question while one is open, so a key that
        would type an ordinary message never reaches the agent and the message
        already composed stays as it was. A key the screen itself acts on still
        does, and any other key is swallowed.
        """
        if key.name in ("interrupt", "escape"):
            self.leave_questions("question_left")
            return True
        if self.current_question() is None:
            return False
        if key.name in ("up", "left"):
            self.move_choice(-1)
            return True
        if key.name in ("down", "right"):
            self.move_choice(1)
            return True
        if key.name == "enter":
            self.confirm_question()
            return True
        if key.name == "backspace":
            self.erase_answer()
            return True
        if key.name == "paste":
            self.type_answer(key.text)
            return True
        if key.name == "tab":
            self.toggle_choice()
            return True
        if key.name == "char" and key.text:
            self.type_answer(key.text)
            return True
        return key.name not in DECISION_PASSTHROUGH_KEYS

    def move_choice(self, step: int) -> None:
        """Move the highlight over the ready-made options of the question."""
        question, state = self.current_input()
        options = list((question or {}).get("options") or [])
        if not options:
            return
        with self.question_lock:
            choice = int(state.get("choice", -1))
            if choice < 0:
                state["choice"] = 0
            else:
                state["choice"] = max(0, min(len(options) - 1, choice + step))
            if not question.get("multiple"):
                # Going back to an offered answer leaves the typed words out, so
                # exactly one of the two is ever given.
                state["text"] = ""
            state["required"] = False
        self.paint(echo=True)

    def type_answer(self, text: str) -> None:
        """Add the owner's own words to the free-text form of the question."""
        if not text:
            return
        question, state = self.current_input()
        with self.question_lock:
            state["text"] = str(state.get("text") or "") + text
            if not question.get("multiple"):
                # A single-answer question gives one answer: words typed take
                # the place of the option that was picked.
                state["choice"] = -1
            state["required"] = False
        self.paint(echo=True)

    def erase_answer(self) -> None:
        """Take the last written character back out of the free-text form."""
        with self.question_lock:
            state = self.question_input
            text = str(state.get("text") or "")
            if not text:
                return
            state["text"] = text[:-1]
            state["required"] = False
        self.paint(echo=True)

    def toggle_choice(self) -> None:
        """Tick or untick the option the highlight stands on."""
        question, state = self.current_input()
        if not question or not question.get("multiple"):
            return
        with self.question_lock:
            choice = int(state.get("choice", -1))
            if choice < 0:
                return
            checked = list(state.get("checked") or [])
            if choice in checked:
                checked.remove(choice)
            else:
                checked.append(choice)
            state["checked"] = sorted(checked)
            state["required"] = False
        self.paint(echo=True)

    def confirm_question(self) -> None:
        """Deliver the answer to the question that asked it, and to no other.

        A question that accepts one answer gives exactly one of the two: the
        words that were typed, or the option the highlight stands on. A question
        that accepts several gives the options ticked at that moment together
        with the typed words. An answer with nothing chosen is never delivered;
        the surface says what is missing instead. The answer is written on the
        input of the request that asked the question, never on another request's,
        and a question whose answer could not be delivered stays waiting.
        """
        question, state = self.current_input()
        if question is None:
            return
        multiple = bool(question.get("multiple"))
        options = list(question.get("options") or [])
        with self.question_lock:
            state = dict(state)
        text = str(state.get("text") or "").strip()
        choice = int(state.get("choice", -1))
        if multiple:
            selected = [
                str(options[position].get("id") or "")
                for position in state.get("checked") or []
                if 0 <= position < len(options)
            ]
        else:
            chosen = options[choice] if 0 <= choice < len(options) else None
            selected = [] if text or chosen is None else [str(chosen.get("id") or "")]
        if not selected and not text:
            with self.question_lock:
                self.question_input["required"] = True
            self.paint(echo=True)
            return
        answer = {
            "question": str(question.get("id") or ""),
            "selected": selected,
            "text": text,
        }
        runner = self.question_owner(question)
        delivered = runner is not None and runner.answer(answer)
        if not delivered:
            # The request that asked it may be over: the engine keeps the
            # question in its own state, so the answer is recorded there.
            delivered = self.answer_in_engine(question, selected, text)
        if not delivered:
            # Nothing is reported as an accepted answer and the question keeps
            # its place: the answer given so far stays with it, so the owner may
            # give it again once it can be delivered.
            self.sync_work()
            self.notice(_message("question_undelivered", self.lang), masked=False)
            return
        self.drop_question(question)
        if (
            runner is not None
            and runner.finished
            and not self.runner_waits(runner)
            and self.pending_proposal() is None
        ):
            runner.end_input()
        with self.question_lock:
            # The question is never asked again, even when the engine reports it
            # once more: the key names it by its own words and answers as well.
            self.answered_questions.add(question_key(question))
            self.questions_answered += 1
        self.sync_work()
        self.notice(
            _message("question_taken", self.lang)
            % (
                redact(" ".join(str(question.get("text") or "").split()))[:200]
                or _message("question_title", self.lang),
                redact(self.answer_text(question, selected, text)),
            ),
            masked=False,
        )

    def answer_in_engine(
        self,
        question: Dict[str, Any],
        selected: Sequence[str],
        text: str,
    ) -> bool:
        """Record one answer in the engine's own question record.

        The engine answers a question by its own identifier, with the options
        that were picked out of the ones it offered and the words that were
        typed, on the project the question belongs to. An engine that refuses
        the answer, or a question that names no identifier to answer, delivers
        nothing.
        """
        identifier = str(question.get("id") or "")
        if not identifier:
            return False
        if not self.confirm_engine():
            return False
        operation, params = commands.request(
            "answer",
            project=self.question_project(question),
            question=identifier,
            options=list(selected),
            text=text,
        )
        try:
            payload = self.daemon_read(operation, params)
        except EngineError:
            return False
        return payload.get("ok") is not False

    def answer_text(
        self, question: Dict[str, Any], selected: Sequence[str], text: str
    ) -> str:
        """The answer as the owner gave it, for the statement that it was taken."""
        labels = [
            str(option.get("label") or option.get("id") or "")
            for option in question.get("options") or []
            if str(option.get("id") or "") in selected
        ]
        parts = [label for label in labels if label]
        if text:
            parts.append('"%s"' % text)
        return ", ".join(parts)

    def leave_questions(self, wording: str) -> None:
        """Leave the pending questions unanswered, stating why.

        Nothing is sent, so no answer reaches the agent by accident: the request
        waiting for one is stopped instead.
        """
        if not self.clear_questions():
            return
        runner = self.worker
        if runner is not None and runner.running():
            runner.interrupt()
        self.sync_work()
        self.notice(_message(wording, self.lang), masked=False)

    def abandon_questions(self) -> None:
        """Leave the questions unanswered because the session is ending."""
        self.leave_questions("question_ended")

    def question_failure(self) -> None:
        """State that a question the failed request carried stays unanswered."""
        if not self.clear_questions():
            return
        self.notice(_message("question_error_undecided", self.lang), masked=False)

    # -- drawing ---------------------------------------------------------

    def input_snapshot(self) -> Tuple[str, str, int]:
        """The text being composed, the prompt and the caret, as one read."""
        with self.secret_lock:
            prompt = self.secret_prompt
            if prompt is not None:
                # A value asked for without echo shows no character at all.
                return "", _message("config_secret_prompt", self.lang), 0
        with self.input_lock:
            return self.composer.text(), PROMPT, self.composer.caret()

    def refresh_running_pin(self) -> None:
        """Hold the running-action area steady while a request reports actions.

        The area stays held for as long as the request runs and while the owner
        has text in the input window, so a work entry arriving or settling never
        moves the input row a keystroke lands on.
        """
        running = bool(self.composition.running_actions())
        active = self.active or (
            self.worker is not None and self.worker.running()
        )
        with self.input_lock:
            typing = bool(self.composer.text())
        if running:
            self.action_pin = True
        elif not active and not typing:
            self.action_pin = False
        self.composition.running_pin = bool(self.action_pin)

    def paint(self, echo: bool = False) -> None:
        """Draw what changed, on whichever surface the session writes to.

        A terminal keeps what it was written: everything the session has to say
        is written once, and only the input line at the bottom is drawn again,
        and only when it changed. Nothing is drawn for a keystroke that changed
        nothing, for an idle session or for a window that kept its size, so the
        screen stays as it is and a selection made on it stays selected.

        An echo paint of a keystroke draws only the live part, so neither a
        background state read nor a journal being rendered holds it back.
        """
        self.show_question()
        self.sync_suggestions()
        self.refresh_running_pin()
        # A proposal waiting for the owner's decision is on the screen already:
        # while it waits, report arriving from the work never draws the screen
        # again, so the session settles and writes nothing until the decision.
        proposal = self.pending_proposal()
        if proposal is None:
            self.proposal_shown = None
        elif not echo:
            marker = (
                str(proposal.get("id") or ""),
                len(proposal.get("files") or []),
                self.terminal.size(),
            )
            if self.proposal_shown == marker:
                return
            self.proposal_shown = marker
        if self.terminal.is_tty():
            width, height = self.terminal.size()
            painter = self.screen_painter
            if painter is None:
                with self.paint_lock:
                    painter = self.screen_painter
                    if painter is None:
                        painter = ScreenPainter(
                            self.terminal.write,
                            identity=self.identity_block(width),
                            history=self.restored_count,
                        )
                        self.screen_painter = painter
            text, prompt, caret = self.input_snapshot()
            painter.paint(
                self.composition,
                width,
                height,
                text,
                prompt,
                caret,
                echo=echo,
                input_state=self.input_snapshot,
            )
        else:
            with self.paint_lock:
                self.log_painter.paint(self.composition)

    def status_line(self) -> str:
        """What the session is doing, in the owner's language."""
        questions = self.pending_questions()
        if questions:
            return _message("state_answering", self.lang) % len(questions)
        pending = self.pending_proposal()
        if pending is not None:
            return _message("state_deciding", self.lang) % len(
                pending.get("files") or []
            )
        if self.active or (self.worker is not None and self.worker.running()):
            return _message("state_working", self.lang)
        if self.queued:
            return _message("state_queued", self.lang) % len(self.queued)
        return _message("state_idle", self.lang)

    def sync_indicator(self) -> bool:
        """Compose the in-flight indicator for the request in flight.

        No request in flight removes the indicator; a request whose concrete
        action has not been reported yet shows the clear in-progress label.
        """
        wanted = (
            None if not self.indicator_on else (self.indicator_action or "")
        )
        return self.composition.set_indicator(wanted)

    def begin_indicator(self) -> None:
        """Show the indicator from the moment a request is in flight.

        Work the live feed already reports as running names the action the
        indicator shows from its first moment, so the row never falls back to a
        placeholder while a concrete action is running.
        """
        with self.paint_lock:
            self.indicator_on = True
            self.indicator_action = None
            for item in self.composition.running_actions():
                shown = indicator_action_text(item.data)
                if shown:
                    self.indicator_action = shown
            self.sync_indicator()

    def update_indicator(self, action: str) -> None:
        """Name the concrete action the engine reported for the request."""
        if not action:
            return
        with self.paint_lock:
            if not self.indicator_on:
                return
            if action == self.indicator_action:
                return
            self.indicator_action = action
            self.sync_indicator()

    def clear_indicator(self) -> None:
        """Remove the indicator as soon as the request ends."""
        with self.paint_lock:
            self.indicator_on = False
            self.indicator_action = None
            self.sync_indicator()

    def sync_work(self) -> bool:
        """Redraw the work state from the engine state and the current work.

        A terminal keeps the state it was given in its journal and draws the
        compact working-state section in place above the input window, so the
        section's own at most two rows change without a line being added. The
        journal states the selected project first, in the colour of its own
        region, and the current work after it, in the colour of that one, so the
        two stay apart on every drawing of the screen. A captured stream shows
        the engine state alone, so a run that is read as text has the same
        sentences it always had. A state that did not change is not drawn again,
        so nothing on the screen is repeated while the state stays the same.
        """
        listing = self.shown_listing_region()
        self.listing_region = listing
        if self.terminal.is_tty():
            lines = list(self.state_journal)
            if not lines:
                # The project is shown from the session's first moment, before
                # the state it belongs to has been read.
                lines = [self.project_line()]
            grouped = self.grouped_work_section()
            shown = self.section
            if grouped and listing:
                # The daemon's listing and every project's own work rows are one
                # section: no part of it can push another part off the screen,
                # and each project's block stands whole under its own name.
                shown = listing + shown
            changed = self.composition.set_section(
                shown,
                limit=None if grouped else MAX_SECTION_ROWS,
                wrap=grouped,
            )
            # The block under the input window is drawn beside the section from
            # the same read, so both speak about the work as it stands now.
            block = self.block_lines()
            if self.composition.set_block(block):
                changed = True
            self.block = block
        else:
            lines = (
                self.last_state.split("\n")
                if self.last_state
                else [self.project_line()]
            )
            changed = False
        lines.append(self.status_line())
        if self.pending_proposal() is not None:
            # The keys that take the decision stay visible while it waits.
            lines.append(_message("decision_hint", self.lang))
        with self.queue_lock:
            accepted = [str(intent.get("owner") or "") for intent in self.queued]
        for message in accepted:
            if message:
                lines.append(
                    _message("accepted_message", self.lang)
                    % redact(" ".join(message.split()))[:200]
                )
        # The journal states the selected project first and the current work
        # after it, so each part is drawn in the colour of its own region.
        return self.composition.set_work(lines[1:], lines[:1]) or changed

    # -- engine ---------------------------------------------------------

    def confirm_engine(self) -> bool:
        """Confirm a supported engine, stating an actionable failure when not.

        A session that could not confirm its engine stays open: the owner reads
        what happened and what to do next, keeps typing, and a later request
        retries the confirmation instead of the session ending. A remote target
        is confirmed by its own connection and interface version, never by the
        locally installed engine's version.
        """
        if self.engine_ready:
            return True
        if getattr(self.daemon, "is_remote", False):
            try:
                self.daemon.connect()
            except EngineError as exc:
                self.notice(redact(exc.message), state=FAILED)
                return False
            self.engine_ready = True
            return True
        try:
            compat.confirm(self.engine)
        except EngineError as exc:
            self.notice(redact(exc.message), state=FAILED)
            return False
        self.engine_ready = True
        return True

    def call(
        self,
        operation: str,
        params: Optional[Dict[str, Any]] = None,
        quiet: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """One daemon operation; a failure is shown and the session continues."""
        if self.stopped or not self.confirm_engine():
            return None
        try:
            return self.daemon_read(operation, params)
        except EngineError as exc:
            if not quiet:
                self.show_failure(exc)
            return None

    def daemon_read(
        self, operation: str, params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Run one short daemon operation without overlapping another one.

        A read made beside the input and an answer the owner gives share the
        daemon's session, so they reach it one after the other and neither acts
        on what the other is half done with.
        """
        with self.engine_lock:
            return self.daemon.call(operation, params)

    def command(self, name: str, **options: Any) -> Tuple[str, Dict[str, Any]]:
        return commands.request(name, self.project, **options)

    # -- state ----------------------------------------------------------

    def read_work(self) -> Tuple[List[str], List[str], List[str]]:
        """Read the state of the work as the two surfaces show it.

        The read asks for the state of the project the session is on, so it
        never runs while a request that changes the project is being carried
        out: the state shown is always the one the session is actually on. The
        text is the state a captured stream reads. A terminal keeps the project
        — stated plainly when none is selected — and the release in its journal,
        and draws the working-state section itself: at most two rows naming the
        work in progress — the task, the stage a running release reached and the
        outcome the last work reached — the last completed task with the number
        of completed tasks and the next queued task with the number of tasks
        still queued, for the selected project only. With no project selected
        the section shows the work the daemon reports for every project it
        holds, unfiltered, each project's own work under its own name and
        attributed to no project of this session.
        """
        with self.state_lock:
            # The questions this read found. A state the engine could not report
            # keeps the questions it last reported, so no question the owner
            # never answered is dropped by a read that failed.
            found: set = set()
            reports = None
            daemon_work = None
            daemon_projects = None
            if self.project:
                tasks = self.daemon_read("tasks", {"project": self.project})
                status = self.daemon_read("status", {"project": self.project})
                self.forget_daemon_messages()
            else:
                # With no project set the daemon reports every project it
                # holds, whatever project its work belongs to. When it holds
                # projects, each project's own state is read on its own key and
                # nothing is read on the engine's active project instead.
                daemon = self.read_daemon_state()
                has_projects = False
                if daemon is None:
                    # A report the engine could not give keeps the questions it
                    # last named, so nothing it reported is dropped.
                    found |= self.daemon_question_keys
                else:
                    (
                        reports,
                        questions,
                        daemon_work,
                        has_projects,
                        daemon_projects,
                        daemon_states,
                    ) = daemon
                    self.remember_daemon_messages(reports)
                    self.daemon_question_keys = set(questions)
                    found |= questions
                    if daemon_projects is not None:
                        self.project_states = daemon_states
                if has_projects:
                    tasks, status = None, None
                else:
                    try:
                        tasks = self.daemon_read("tasks", {"project": self.project})
                        status = self.daemon_read("status", {"project": self.project})
                    except EngineError:
                        if not reports:
                            raise
                        tasks, status = None, None
            found |= self.collect_questions(tasks, self.project)
            found |= self.collect_questions(status, self.project)
            session = self.read_session_state()
            if session is None:
                # A session the engine could not report keeps the questions it
                # last named, so nothing it reported is dropped.
                found |= self.state_question_keys
            else:
                found |= self.collect_questions(session, self.session_project(session))
            # Every read settles on what it found: a source that could not
            # report keeps the questions it last reported above.
            self.settle_state_questions(found)

        entries = task_entries(tasks) if tasks is not None else []
        if self.project:
            self.work_entries = entries
            activity: List[str] = []
            if status is not None:
                self.remember_release_names(status)
            current_release = (
                self.release_display_name(release_name(status))
                if status is not None
                else ""
            )
            if tasks is not None:
                activity.extend(
                    self.observe_tasks(
                        entries, self.project, current_release
                    )
                )
            if status is not None:
                self.release_stage = release_stage(status)
                self.release_name = self.release_display_name(
                    release_name(status)
                )
                self.release_marker = release_marker(status)
                self.release_counts = release_counts(status)
                stage_entry = self.observe_stage(
                    self.release_stage, self.project, self.release_name
                )
                if stage_entry:
                    activity.append(stage_entry)
            else:
                self.release_stage = None
                self.release_name = None
                self.release_marker = None
                self.release_counts = None
            self.report_activity(activity)
        else:
            # The work area shows the work the daemon reported for every
            # project it holds, each project's own work under its own name; a
            # report it could not give leaves the work area as it stands.
            if daemon_work is not None:
                self.work_entries = daemon_work
            if daemon_projects is not None:
                self.project_work = daemon_projects
                self.project_states = daemon_states
            self.release_stage = None
            self.release_name = None
            self.release_marker = None
            self.release_counts = None
        if status is None:
            release = _message("release_unknown", self.lang)
            self.release_row_base = release
            self.release_row_stage_driven = False
        else:
            release, self.release_row_base, self.release_row_stage_driven = (
                release_state_text(status, self.lang)
            )
        text = [self.project_line()]
        if not self.project:
            # Every message the daemon reports appears, whatever project the
            # work it names belongs to, and no project is taken for this one.
            text.extend(self.daemon_messages)
        text.append(_message("tasks", self.lang))
        if entries:
            text.extend(task_line(entry) for entry in entries)
        else:
            text.append("  " + _message("tasks_empty", self.lang))
        text.append(_message("release", self.lang) % release)

        journal = [self.project_line()]
        journal.append(_message("release", self.lang) % release)
        section = self.section_lines()
        return text, journal, section

    def read_session_state(self) -> Optional[Dict[str, Any]]:
        """Read the session state the engine reports, or nothing when it will not.

        The state is read without a project key: asking about a project would
        select it in the engine's session, and reading a question must change
        nothing.
        """
        try:
            return self.daemon_read("session")
        except EngineError:
            return None

    def session_project(self, session: Dict[str, Any]) -> Optional[str]:
        """The project the engine's session reports, when this one names none.

        The questions the engine's session reports belong to the project it
        selects, so the answer given to one of them reaches the work waiting for
        it even when this session is on no project. Reading that name selects
        nothing for this session: it stays on no project.
        """
        return self.project or project_key(session)

    def read_daemon_state(
        self,
    ) -> Optional[
        Tuple[
            List[Tuple[Any, str]],
            set,
            List[Dict[str, Any]],
            bool,
            List[Tuple[str, str, List[Dict[str, Any]], Optional[str]]],
            bool,
        ]
    ]:
        """Read what the daemon reports about every project, with none set.

        The daemon names every project it holds; the state each project is in
        is that project's own state, read on its own key, so no project's state
        stands in for another's, no project's work is hidden behind the
        listing's own summary, and the work area shows all of them unfiltered
        without attributing any of it to a project of this session. A report
        that writes the list itself and states every project's work is shown
        once, as the daemon wrote it; a report that only names its projects, or
        states the work of only some of them, has the work of each project read
        on its own key, so every project's work reaches the screen. ``True`` is
        returned when the report states each project's own state, so the screen
        shows each project's own work under its own name. Every message keeps
        the project it belongs to, so a change of one project's work appears
        while the other projects' messages stay where they are. A question the
        daemon waits for is shown as well, and an engine that cannot answer
        reports nothing at all rather than emptying what the session already
        showed.
        """
        try:
            listing = self.daemon_read("projects")
        except EngineError:
            return None
        questions = self.collect_questions(listing, project_key(listing))
        reports: List[Tuple[Any, str]] = []
        work: List[Dict[str, Any]] = []
        projects: List[
            Tuple[str, str, List[Dict[str, Any]], Optional[str]]
        ] = []
        entries = list(listing.get("projects") or [])
        # The report keeps the rows the daemon wrote it in: each project stands
        # whole on the row naming it by its own key, with its own work on the
        # row beneath, so a screen that breaks the text never splits an
        # identity or carries a state beside another project's identity — and
        # a listing that already states every project is not repeated as one
        # row per project below itself.
        message = report_rows(listing.get("text") or "")
        self.remember_daemon_listing(message, entries)
        listed = lists_its_projects(message, entries)
        if message:
            reports.append(("text", message))
        has_projects = False
        stated = False
        for position, entry in enumerate(entries):
            if not entry:
                continue
            has_projects = True
            held, name, report = "", "", ""
            if isinstance(entry, dict):
                questions |= self.collect_questions(entry, entry_project(entry))
                held, name, report = project_report(entry)
                if report_state_text(entry):
                    stated = True
                if not held:
                    held = entry_project(entry) or ""
                if not name:
                    name = held
            elif isinstance(entry, str) and entry.strip():
                held = name = entry.strip()
            key = held or "project-%d" % position
            state = self.project_work_state(held, name) if held else None
            if state is not None:
                project_entries, stage = state
                work.extend(project_entries)
                projects.append((held, name or held, project_entries, stage))
            if listed:
                # The list the daemon wrote states each whole project already.
                continue
            if not report and held and state is not None:
                report = self.project_work_report(held, name, state[0], state[1])
            if report:
                reports.append((key, report))
        newest = self.newest_daemon_listing()
        if newest is not None:
            newest_text, newest_entries = newest
            newest_message = report_rows(newest_text)
            if newest_message:
                self.remember_daemon_listing(
                    newest_text, newest_entries or entries
                )
                replaced = False
                for index, (report_key, _value) in enumerate(reports):
                    if report_key == "text":
                        reports[index] = (report_key, newest_message)
                        replaced = True
                        break
                if not replaced:
                    reports.insert(0, ("text", newest_message))
        return reports, questions, work, has_projects, projects, stated

    def project_work_state(
        self, key: str, name: str = ""
    ) -> Optional[Tuple[List[Dict[str, Any]], Optional[str]]]:
        """The work and release stage one project reports on its own key.

        The daemon's listing names the projects it holds; the state each of
        them is in is that project's own state, read on the project's key and
        never taken from another project, from the listing's own summary or
        from the engine's active project. A read that fails leaves that
        project without work rather than giving it a state that is not its own.
        """
        try:
            tasks = self.daemon_read("tasks", {"project": key})
        except EngineError:
            return None
        entries = task_entries(tasks)
        label = self.project_label(key, name)
        stage = self.project_stages.get(key)
        try:
            status = self.daemon_read("status", {"project": key})
        except EngineError:
            status = None
        current_release = release_name(status) if status is not None else ""
        self.report_activity(
            self.observe_tasks(entries, key, current_release, label)
        )
        if status is not None:
            stage = release_stage(status)
            self.project_stages[key] = stage
            stage_entry = self.observe_stage(stage, key, current_release, label)
            if stage_entry:
                self.report_activity([stage_entry])
        return entries, stage

    def project_work_report(
        self,
        key: str,
        name: str,
        entries: Sequence[Dict[str, Any]],
        stage: Optional[str] = None,
    ) -> str:
        """The work one project is in, as the message of that project."""
        rows = work_section(entries, self.lang, stage=stage)
        if not rows:
            return ""
        return "%s: %s" % (project_label(name, key), SECTION_SEPARATOR.join(rows))

    def read_daemon_work(
        self,
    ) -> Optional[
        Tuple[
            List[Dict[str, Any]],
            List[Tuple[str, str, List[Dict[str, Any]], Optional[str]]],
            bool,
        ]
    ]:
        """Read the work of every project the daemon holds, with none set.

        The daemon names the projects it holds and the work each of them is in
        is read on that project's own key, so the work area shows all of it
        unfiltered and attributes none of it to a project of this session.
        ``True`` is returned when the report states each project's own state,
        so the work area shows each project's own work under its own name. A
        read that fails gives nothing, so the work area is left as it stands.
        """
        try:
            listing = self.daemon_read("projects")
        except EngineError:
            return None
        self.remember_daemon_listing(
            listing.get("text") or "", listing.get("projects") or []
        )
        work: List[Dict[str, Any]] = []
        projects: List[
            Tuple[str, str, List[Dict[str, Any]], Optional[str]]
        ] = []
        stated = False
        for entry in listing.get("projects") or []:
            if isinstance(entry, dict):
                key = entry_project(entry) or ""
                name = _field(entry, ("name", "title")) or key
                if report_state_text(entry):
                    stated = True
            elif isinstance(entry, str):
                key = name = entry.strip()
            else:
                key = name = ""
            if not key:
                continue
            state = self.project_work_state(key)
            if state is not None:
                work.extend(state[0])
                projects.append((key, name or key, state[0], state[1]))
        newest = self.newest_daemon_listing()
        if newest is not None:
            newest_text, newest_entries = newest
            self.remember_daemon_listing(newest_text, newest_entries)
            for entry in newest_entries:
                if isinstance(entry, dict) and report_state_text(entry):
                    stated = True
                    break
        return work, projects, stated

    def remember_daemon_listing(
        self, text: str, entries: Sequence[Any]
    ) -> None:
        """Keep the unfiltered list of every project the daemon holds.

        The daemon's own listing is kept as it wrote it, with each project's
        own state brought up to date from that project's entry as the work
        moves. A report that carries no listing takes none of the list that is
        already shown away, so the work area never falls back to the rows of
        the projects without the list of every project beside them.
        """
        message = report_rows(text)
        if not message and not entries:
            return
        listing = listing_with_current_states(message, entries)
        if listing:
            self.daemon_listing = listing

    def newest_daemon_listing(self) -> Optional[Tuple[str, List[Any]]]:
        """The newest listing of the projects the daemon holds, if it answers.

        It is read once more after each project's own state has been read, so
        the unfiltered list states each project's state as it stands at least
        as new as the work rows beside it, never an older state the work has
        already moved past.
        """
        try:
            listing = self.daemon_read("projects")
        except EngineError:
            return None
        return listing.get("text") or "", list(listing.get("projects") or [])

    def remember_daemon_messages(
        self, reports: Sequence[Tuple[Any, str]]
    ) -> None:
        """Keep every project's latest message, in the order first reported.

        A message that changed for one project takes that project's place, so a
        change of its work appears while every other project's message stays as
        it is; a message that already holds its place is kept once.
        """
        for key, message in reports:
            position = self.daemon_index.get(key)
            if position is None:
                self.daemon_index[key] = len(self.daemon_messages)
                self.daemon_messages.append(message)
            else:
                self.daemon_messages[position] = message

    def forget_daemon_messages(self) -> None:
        """Forget the daemon's report of every project: a project is set."""
        self.daemon_messages = []
        self.daemon_index = {}
        self.daemon_shown = {}
        self.daemon_question_keys = set()
        self.daemon_listing = ""

    def show_daemon_messages(self) -> None:
        """Write the messages the daemon reported, once, in the order reported.

        A message is written when it differs from the one already shown for its
        project, so a report that says the same is not repeated while a project
        whose work moved — or moved back — is written again.
        """
        fresh = []
        for key, position in self.daemon_index.items():
            message = self.daemon_messages[position]
            if self.daemon_shown.get(key) == message:
                continue
            self.daemon_shown[key] = message
            if (
                key == "text"
                and self.terminal.is_tty()
                and self.grouped_work_section()
            ):
                # The daemon's own listing is already drawn whole in the work
                # area, so it is not written a second time into the journal.
                continue
            fresh.append(redact(message))
        if fresh:
            self.notice("\n".join(fresh), masked=False)

    def grouped_work_section(self) -> bool:
        """Whether the work area shows each project's own block under its name.

        With no project set and a daemon report that states what each project
        it holds is doing, every project's own work stands in its own block:
        no project's work is combined with another's and none is attributed to
        a project of this session.
        """
        return (
            not self.project
            and self.origin != UNKNOWN
            and bool(self.project_states)
            and bool(self.project_work)
        )

    def section_lines(self) -> List[str]:
        """The working-state section for the work the session last read.

        A section with no project selected shows the work the daemon reports —
        every project it holds, each under its own name with its own work —
        unfiltered and without attributing it to a project of this session; a
        session whose project could not be determined states that instead of
        presenting itself as having no project. With a project set the section
        names that project's work only.
        The work the session is running is named as in progress — with the
        stage the release has reached beside it — and settles on the outcome it
        reached once it ends, so the section says what the work is doing
        instead of standing still on what it did.
        """
        if not self.project:
            if self.origin == UNKNOWN:
                return [_message("project_unknown", self.lang)]
            if self.grouped_work_section():
                return self.project_section_lines()
            return work_section(self.work_entries, self.lang)
        return work_section(
            self.work_entries,
            self.lang,
            running=self.running_task,
            stage=self.release_stage,
            outcome=self.work_outcome,
        )

    def remember_release_names(self, payload: Any) -> None:
        """Remember every name the engine gives the release a payload names.

        A later report that names the release only by identifier then reads as
        the readable name the engine gave it, so the block never alternates
        between two strings for one release.
        """
        for record in _release_records(payload):
            rank, display = release_title(record)
            if not display:
                continue
            for field in RELEASE_ID_FIELDS:
                value = record.get(field)
                if not isinstance(value, str) or not value.strip():
                    continue
                alias = value.strip().lower()
                existing = self.release_labels.get(alias)
                if existing is None or rank < existing[0]:
                    self.release_labels[alias] = (rank, display)

    def release_display_name(self, name: Optional[str]) -> Optional[str]:
        """The readable name known for a release, or the name as reported."""
        if not name:
            return None
        found = self.release_labels.get(name.strip().lower())
        return found[1] if found else name

    def block_project_name(self) -> str:
        """The name of the project the session works for, as the engine gives it."""
        if not self.project:
            return ""
        identifier = self.project.lower()
        for key, name, _entries, _stage in self.project_work:
            if key.lower() == identifier and name:
                return name
        for key, state in self.feed_projects.items():
            if key.lower() == identifier and state.get("label"):
                return str(state["label"])
        return self.project

    def project_names_known(self) -> set:
        """Every spelling the session knows for the project it is on.

        A report may name the project by the key the session selected it with,
        by the readable name the engine gives it, or by the name a snapshot
        carries; all of them name the same project, so a report naming any of
        them belongs to this session.
        """
        names: set = set()
        if self.project:
            names.add(self.project.strip().lower())
        label = self.block_project_name()
        if label:
            names.add(label.strip().lower())
        for key, name, _entries, _stage in self.project_work:
            if key:
                names.add(str(key).strip().lower())
            if name:
                names.add(str(name).strip().lower())
        for key, state in self.feed_projects.items():
            if key:
                names.add(str(key).strip().lower())
            shown = str(state.get("label") or state.get("name") or "").strip()
            if shown:
                names.add(shown.lower())
        return names

    def in_project_scope(self, key: str) -> bool:
        """Whether a report naming the project ``key`` belongs to this session."""
        if not self.project:
            return True
        if not key:
            return False
        return key.strip().lower() in self.project_names_known()

    def feed_project_state(self) -> Optional[Dict[str, Any]]:
        """The feed state of the project this session is on, by any of its names."""
        state = self.feed_projects.get(self.project or "")
        if state is not None:
            return state
        for name, candidate in self.feed_projects.items():
            if name.lower() == (self.project or "").lower():
                return candidate
        for name, candidate in self.feed_projects.items():
            if self.in_project_scope(name):
                return candidate
        return None

    def feed_task_key(self) -> Optional[str]:
        """The task the live feed reports as the one being worked on."""
        if not self.project:
            return None
        for key, state in self.feed_projects.items():
            if self.in_project_scope(key):
                return state.get("task") or None
        return None

    def block_lines(self) -> List[str]:
        """The two lines under the input window for the work as it stands.

        The release line names the current project and the release the engine
        reports with the stage it reached and how many of that release's tasks
        are finished out of the total; the task line names the task the engine
        reports as being worked on with the concrete stage it is at. Only the
        selected project's work is read, so no other project's release, task,
        stage or count is ever named, and the values are the ones the last read
        reported, so a stale release or stage never stays on the screen.
        """
        finished = total = None
        if not self.project:
            entries: List[Dict[str, Any]] = []
            task = None
        else:
            raw = list(self.work_entries)
            marker = self.release_marker
            entries = (
                tasks_of_current_release(raw, marker)
                if marker is not None
                else []
            )
            task = current_task_entry(entries, self.feed_task_key())
            if self.release_counts is not None:
                finished, total = self.release_counts
        rows = work_block(
            self.block_project_name(),
            self.lang,
            release=self.release_name if self.project else None,
            stage=self.release_stage if self.project else None,
            entries=entries,
            task=task,
            unknown=self.origin == UNKNOWN,
            finished=finished,
            total=total,
        )
        return [redact(row) for row in rows]

    def listing_region_lines(self) -> List[str]:
        """The unfiltered list of every project, as the work area shows it.

        With no project set the listing of every project the daemon holds is
        shown with its header, every project's entry and its closing rule; the
        per-project work rows stand below it and never read as part of the
        list. It is drawn with the work area itself, so no separate fixed
        region takes room from the work rows. With a project set, or when the
        project could not be determined, there is no such list.
        """
        if self.project or self.origin == UNKNOWN or not self.daemon_listing:
            return []
        return self.daemon_listing.split("\n") + [LISTING_RULE]

    def shown_listing_region(self) -> List[str]:
        """The listing region the surface in use draws, its rows masked."""
        if not self.terminal.is_tty():
            return []
        return [redact(line) for line in self.listing_region_lines()]

    def project_section_lines(self) -> List[str]:
        """The work rows of no project: every project's own work under its name.

        Each project states its own work in its own block under its own name:
        its task in progress, its completed count and last completed task and
        its queued count and next task. No project's task line is ever placed
        under another project's name, and no project's rows stand in for
        another's. The daemon's unfiltered list of every project stands above
        these rows in the same work area, closed by its own rule.
        """
        lines: List[str] = []
        for key, name, entries, stage in self.project_work:
            lines.append(project_label(name, key))
            rows = work_section(entries, self.lang, stage=stage)
            while len(rows) < MAX_SECTION_ROWS:
                rows.append("")
            lines.extend("  " + row if row else "" for row in rows)
        if not self.project_work:
            lines.extend(work_section(self.work_entries, self.lang))
        return lines

    def show_section(self) -> None:
        """Compose the section for the work as it stands and draw it.

        Only the section is written: the conversation, the state above it and
        the input line stay as they are, so the terminal's own scrollback, its
        selection and the text being typed are never disturbed by progress. A
        section that says what it already says is not drawn again.
        """
        kept = [redact(line) for line in self.section_lines()]
        listing = self.shown_listing_region()
        block = self.block_lines()
        if (
            kept == self.section
            and listing == self.listing_region
            and block == self.block
        ):
            return
        self.section = kept
        self.block = block
        self.sync_work()
        self.paint()

    def working_task_name(self) -> Optional[str]:
        """The name of the task the session holds as in progress, if any.

        The task the section names as being worked on comes from the work the
        session last read or from the work the live feed last reported for the
        project it is on; a session without a project reads the work it shows.
        """
        if self.running_task:
            return self.running_task
        working = next(
            (
                entry
                for entry in self.work_entries
                if task_state(entry) in TASK_WORKING_STATES
            ),
            None,
        )
        if working is not None:
            return task_name(working)
        if not self.project:
            return None
        state = self.feed_project_state()
        if not isinstance(state, dict):
            return None
        working = next(
            (
                entry
                for entry in state.get("tasks") or []
                if isinstance(entry, dict)
                and task_state(entry) in TASK_WORKING_STATES
            ),
            None,
        )
        return task_name(working) if working is not None else None

    def note_work_in_progress(
        self, name: Optional[str], late: bool = False
    ) -> None:
        """Take the task the work reports as being worked on, if any.

        Work on a task takes the place of what the section settled on when
        the previous work ended. Whether a report is late is decided by where
        it sits relative to the settle point: a report the daemon delivered
        before the work settled describes the work as it stood before it
        ended and never turns the settled outcome back into work in progress,
        while a report delivered after the settle is the work as it stands
        now, so a task taken up again is shown as in progress. A report of no
        work in progress leaves a settled outcome standing.
        """
        if late:
            return
        if not name:
            if self.work_outcome is None:
                self.running_task = None
            return
        self.running_task = name
        self.worked_task = name
        self.work_outcome = None

    def settle_section(self, state: str) -> None:
        """Settle the section on the outcome the work actually reached.

        Work that failed or was interrupted keeps the name of what it was doing
        and states how it ended; work that ended successfully leaves the state
        it produced, which the read that follows shows. A report of the work
        that arrived before the end and named no task in progress never takes
        away the name of the task the session watched while the work ran, nor
        the name of the task the work last showed as in progress.
        """
        if state in (FAILED, INTERRUPTED) and not self.running_task:
            self.running_task = self.worked_task or self.working_task_name()
        self.work_outcome = state if state in (FAILED, INTERRUPTED) else None
        if self.work_outcome is None:
            self.running_task = None
        self.worked_task = None
        # Every report the daemon delivered before this point describes the
        # work as it stood before it settled; a later delivery is the work as
        # it stands now.
        self.work_serial += 1
        self.show_section()

    def update_section(self) -> bool:
        """Compose the section for the work last read; ``True`` when it changed."""
        kept = [redact(line) for line in self.section_lines()]
        listing = self.shown_listing_region()
        block = self.block_lines()
        if (
            kept == self.section
            and listing == self.listing_region
            and block == self.block
        ):
            return False
        self.section = kept
        self.block = block
        return True

    def project_label(self, key: str, name: str = "") -> str:
        """The project name an entry carries with no project selected, or ""."""
        if self.project:
            return ""
        label = str(name or "").strip()
        if not label and key:
            state = self.feed_projects.get(key)
            if state:
                label = str(state.get("label") or state.get("name") or "").strip()
        if not label and key:
            for project_name, shown, _entries, _stage in self.project_work:
                if project_name == key:
                    label = shown
                    break
        if not label:
            label = str(key or "").strip()
        if key and label and label != key:
            return "%s (%s)" % (label, key)
        return label or str(key or "").strip()

    def activity_attribution(
        self,
        project: str = "",
        base: str = "",
    ) -> str:
        """The project an activity entry belongs to, when none is selected.

        A session with a project selected shows that project's work alone, so
        its entries need no project named on them. A session with no project
        shows every project's work, so each entry names the project it belongs
        to.
        """
        if project and project not in base:
            return " · " + (_message("action_project", self.lang) % project)
        return ""

    def observe_tasks(
        self,
        entries: Sequence[Dict[str, Any]],
        scope: str,
        release: str = "",
        project_label: str = "",
        from_event: bool = False,
        silent: bool = False,
    ) -> List[str]:
        """The entries for the task states that changed since the last read.

        The first read of a project establishes what the engine reported, so a
        session opens without replaying the state it already joins; a task read
        for the first time joins that baseline without an entry, so a long task
        list is never printed as activity. A task an event names for the first
        time is reported with the state it entered, because the event is a
        change the work itself reported. Every later read reports only a state
        or stage that differs from the one before it, in the engine's own order,
        and a report that says the same writes nothing.
        """
        current: Dict[str, Dict[str, str]] = {}
        order: List[str] = []
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            key = task_key(entry)
            if not key or key in current:
                continue
            stage = task_stage(entry)
            shown = _field(entry, ("state", "status", "phase")) or stage
            current[key] = {
                "state": task_state(entry),
                "shown": shown,
                "name": task_name(entry),
                "stage": stage,
                "release": _field(entry, ("release", "release_id")) or release,
            }
            order.append(key)
        previous = self.activity_tasks.get(scope)
        history = self.task_state_history.setdefault(scope, {})
        known: Dict[str, Dict[str, str]] = {}
        for key, value in history.items():
            known[key] = value
        for key, value in (previous or {}).items():
            known[key] = value
        self.activity_tasks[scope] = current
        if silent or (previous is None and (not from_event or not known)):
            for key in order:
                history[key] = current[key]
            return []
        label = project_label or self.project_label(scope)
        reported: List[str] = []
        for key in order:
            now = current[key]
            before = known.get(key)
            if before is None:
                if not from_event:
                    continue
                entered = now["shown"] or now["state"] or now.get("stage")
                if not entered:
                    continue
                base = _message("activity_task_state", self.lang) % (
                    now["name"],
                    entered,
                )
                reported.append(base + self.activity_attribution(label, base))
                continue
            old_state = before.get("shown") or before.get("state") or ""
            new_state = now.get("shown") or now.get("state") or ""
            if (
                not from_event
                and before.get("event_from")
                and new_state.lower() == str(before.get("event_from")).lower()
            ):
                # A listing read that still reports the state the work moved the
                # task from is older than the change the work itself reported,
                # so the change stands and no reverse entry is written.
                current[key] = before
                continue
            stale_stage = (
                not from_event
                and bool(before.get("event_from_stage"))
                and str(now.get("stage") or "").lower()
                == str(before.get("event_from_stage")).lower()
            )
            if stale_stage:
                kept = dict(now)
                kept["stage"] = before.get("stage", "")
                kept["event_from_stage"] = before.get("event_from_stage")
                current[key] = kept
                now = kept
            changed_state = (
                before.get("state") != now.get("state") or old_state != new_state
            )
            changed_stage = (
                before.get("stage", "") != now.get("stage", "") and now.get("stage")
            )
            if changed_state:
                base = _message("activity_task_change", self.lang) % (
                    now["name"],
                    old_state or before.get("stage") or "-",
                    new_state or now.get("stage") or "-",
                )
                reported.append(base + self.activity_attribution(label, base))
                if from_event:
                    now["event_from"] = old_state
                elif now.get("event_from"):
                    now.pop("event_from", None)
            elif changed_stage:
                old_stage = before.get("stage") or old_state or ""
                base = _message("activity_task_change", self.lang) % (
                    now["name"],
                    old_stage or "-",
                    now["stage"],
                )
                reported.append(base + self.activity_attribution(label, base))
                if from_event:
                    now["event_from_stage"] = before.get("stage", "")
                elif now.get("event_from_stage"):
                    now.pop("event_from_stage", None)
            elif not from_event and not stale_stage:
                # The listing read agrees with the change the event reported.
                now.pop("event_from", None)
                now.pop("event_from_stage", None)
        for key in order:
            history[key] = current[key]
        return reported

    def observe_stage(
        self,
        stage: Optional[str],
        scope: str,
        release: str = "",
        project_label: str = "",
        silent: bool = False,
    ) -> Optional[str]:
        """The entry for a release stage that changed since the last read.

        The first stage a project reports is its starting point: the state the
        session joins is stated where the work stands, and only a later report
        of a different stage is one transition. A release that names no stage
        is not a stage the client may invent, so no entry is written for it;
        the section still follows the engine's report.
        """
        if silent or scope not in self.activity_stages:
            self.activity_stages[scope] = stage
            return None
        if self.activity_stages[scope] == stage:
            return None
        self.activity_stages[scope] = stage
        if not stage:
            return None
        base = _message("section_stage", self.lang) % stage
        named = str(release or "").strip()
        if named:
            # The stage entry names the release it belongs to, so the history
            # says which release passed through the stage it reports.
            base += " · " + (_message("action_release", self.lang) % named)
        label = project_label or self.project_label(scope)
        return base + self.activity_attribution(label, base)

    def follow_release_row(self) -> None:
        """Let the release row of the work state follow the stage it reached.

        A release record whose own state wording names the release already
        states where it stands; one that carries none names the stage on its
        row, and that row follows every later stage the work reports.
        """
        if not self.release_row_stage_driven or not self.project:
            return
        stage = self.release_stage
        if not stage:
            return
        journal = list(self.state_journal)
        if len(journal) < 2:
            return
        row = journal[1]
        if stage.lower() in row.lower():
            return
        prefix = _message("release", self.lang).split("%s")[0]
        if not row.startswith(prefix):
            return
        value = row[len(prefix):]
        unknown = _message("release_unknown", self.lang)
        if not value or value == unknown:
            return
        base = self.release_row_base or value
        named = stage if base == unknown else base + " " + stage
        if journal[1] == prefix + named:
            return
        journal[1] = prefix + named
        self.state_journal = journal
        self.sync_work()

    def report_activity(self, entries: Sequence[str]) -> bool:
        """Add reported activity entries to the session, in the order given.

        An entry joins the answer being written when one is open and otherwise
        starts an entry of its own that is complete at once, so an activity that
        arrives while the owner waits keeps its place in the dialog and stays in
        the scrollback. Everything a reported action, status or stage names is
        masked before it is shown, as everywhere else.
        """
        texts = [redact(str(entry)) for entry in entries if entry]
        if not texts:
            return False
        if self.composition.live() is not None:
            for text in texts:
                self.composition.add(Item(ACTIVITY, {"text": text}))
        else:
            self.composition.add_activity(texts)
        self.keep()
        return True

    def follow_project_work(self) -> bool:
        """Read the work the session follows while the owner waits and follow it.

        The engine works a project while the owner sits at the prompt as well,
        so the task in progress, the task just completed and the next queued
        task are read on the active project and the section is composed again
        for them: the work area shows the work of that project as it moves, with
        no request of the owner's own. Only the active project's work is read,
        so no other project's task is ever named. A session on no project
        follows the work the daemon reports for every project it holds, read on
        each project's own key and shown unfiltered and attributed to no
        project of this session. A read that fails leaves the section as it
        stands. ``True`` when the section says something it did not say before.
        """
        if self.stopped:
            return False
        if not self.project:
            result = self.read_daemon_work()
            if result is None:
                return False
            work, projects, stated = result
            self.work_entries = work
            self.project_work = projects
            self.project_states = stated
            self.release_stage = None
            self.release_name = None
            self.release_marker = None
            self.release_counts = None
            return self.update_section()
        try:
            with self.state_lock:
                tasks = self.daemon_read("tasks", {"project": self.project})
                status = self.daemon_read("status", {"project": self.project})
        except EngineError:
            return False
        entries = task_entries(tasks)
        working = next(
            (entry for entry in entries if task_state(entry) in TASK_WORKING_STATES),
            None,
        )
        self.remember_release_names(status)
        self.work_entries = entries
        self.release_stage = release_stage(status)
        self.release_name = self.release_display_name(release_name(status))
        self.release_marker = release_marker(status)
        self.release_counts = release_counts(status)
        activity = self.observe_tasks(
            entries, self.project, self.release_name
        )
        stage_entry = self.observe_stage(
            self.release_stage, self.project, self.release_name
        )
        if stage_entry:
            activity.append(stage_entry)
        self.report_activity(activity)
        self.follow_release_row()
        # Work that started takes the place of what the work area showed.
        self.note_work_in_progress(
            task_name(working) if working is not None else None
        )
        return self.update_section()

    def follow_work(self) -> None:
        """Follow the work of the running request in the working-state section.

        The engine is asked what the project's tasks and the release stage are
        while the request runs, so the section names the task being worked on
        and the stage the release reached and follows them as they move. A read
        that fails leaves the section as it stands: a quiet moment keeps the
        running work visible instead of emptying the section. A session on no
        project follows the work the daemon reports for every project it holds,
        unfiltered and attributed to no project of this session.
        """
        if self.stopped:
            return
        if not self.project:
            result = self.read_daemon_work()
            if result is None:
                return
            work, projects, stated = result
            self.work_entries = work
            self.project_work = projects
            self.project_states = stated
            self.release_stage = None
            self.release_name = None
            self.release_marker = None
            self.release_counts = None
            self.show_section()
            self.paint()
            return
        try:
            tasks = self.daemon_read("tasks", {"project": self.project})
            status = self.daemon_read("status", {"project": self.project})
        except EngineError:
            return
        entries = task_entries(tasks)
        working = next(
            (entry for entry in entries if task_state(entry) in TASK_WORKING_STATES),
            None,
        )
        if working is not None:
            self.note_work_in_progress(task_name(working))
        self.remember_release_names(status)
        self.work_entries = entries
        self.release_stage = release_stage(status)
        self.release_name = self.release_display_name(release_name(status))
        self.release_marker = release_marker(status)
        self.release_counts = release_counts(status)
        activity = self.observe_tasks(
            entries, self.project, self.release_name
        )
        stage_entry = self.observe_stage(
            self.release_stage, self.project, self.release_name
        )
        if stage_entry:
            activity.append(stage_entry)
        self.report_activity(activity)
        self.follow_release_row()
        self.show_section()
        self.paint()

    # -- live work-event feed -------------------------------------------

    def start_work_feed(self, restart: bool = False) -> None:
        """Open the daemon's live work-event subscription for this session."""
        if self.stopped or not self.engine_ready:
            return
        feed = self.work_feed
        if (
            not restart
            and feed is not None
            and feed.running()
            and feed.project == self.project
        ):
            return
        self.stop_work_feed()
        self.feed_projects = {}
        self.feed_failure = None
        feed = WorkFeed(
            self.daemon, self.project, stamp=lambda: self.work_serial
        )
        self.work_feed = feed
        feed.start()

    def stop_work_feed(self) -> None:
        """End the feed subscription and release it."""
        feed = self.work_feed
        self.work_feed = None
        if feed is None:
            return
        feed.stop()
        feed.join(1.0)

    def start_feed_worker(self) -> None:
        """Apply the live work feed beside the input, never in its way."""
        if self.feed_worker is not None and self.feed_worker.is_alive():
            return
        self.feed_stop.clear()
        thread = threading.Thread(target=self._feed_loop, daemon=True)
        self.feed_worker = thread
        thread.start()

    def stop_feed_worker(self) -> None:
        """Stop applying the feed; the session is ending."""
        self.feed_stop.set()
        thread = self.feed_worker
        self.feed_worker = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(2.0)

    def _feed_loop(self) -> None:
        """Apply what the live feed delivered while the owner is idle.

        The keystroke path never drains the feed: its work state, activity and
        report are applied here, so a slow state read, a slow render or a burst
        of events cannot hold a typed character back.
        """
        while not self.feed_stop.wait(0.02):
            if self.stopped:
                return
            if self.active or (
                self.worker is not None and self.worker.running()
            ):
                continue
            try:
                changed = self.drain_work_feed()
            except Exception:  # pragma: no cover - the session stays usable
                continue
            if changed:
                self.read_reported_beside_input(force=True)

    def drain_work_feed(self) -> bool:
        """Apply the live work items the daemon delivered since the last drain."""
        feed = self.work_feed
        if feed is None:
            return False
        items = feed.drain()
        if not items:
            return False
        changed = False
        failure: Optional[EngineError] = None
        with self.state_lock:
            # The recent actions a subscription reports when it joins work
            # already under way are shown together, so the whole reported
            # history is bounded to one page rather than each entry its own.
            recent: List[Dict[str, Any]] = []
            for kind, payload, observed in items:
                # A report the daemon delivered before the work settled
                # describes the work as it stood before it ended.
                late = observed is not None and observed < self.work_serial
                if (
                    kind == EVENT
                    and isinstance(payload, dict)
                    and payload.get("history")
                ):
                    recent.append(payload)
                    continue
                if recent:
                    if self.apply_feed_history_batch(recent):
                        changed = True
                    recent = []
                if kind == RESET:
                    # A fresh subscription starts from its own snapshot; the
                    # actions of the subscription before it report nothing more.
                    if self.abandon_feed_actions():
                        changed = True
                    self.feed_projects = {}
                elif kind == SNAPSHOT and isinstance(payload, dict):
                    if self.apply_feed_snapshot(payload, late=late):
                        changed = True
                elif kind == EVENT and isinstance(payload, dict):
                    if self.apply_feed_event(payload, late=late):
                        changed = True
                elif kind == FAILURE and isinstance(payload, EngineError):
                    failure = payload
            if recent:
                if self.apply_feed_history_batch(recent):
                    changed = True
            if failure is not None:
                self.report_feed_failure(failure)
            if changed:
                self.sync_work()
                self.paint()
        return changed

    def apply_feed_history_batch(
        self, payloads: Sequence[Dict[str, Any]]
    ) -> bool:
        """Show the recent actions one subscription reported, bounded once.

        The actions are shown in the order the work reported them, the newest
        entries kept when they do not all fit one visible page, and each once:
        a later subscription that reports the same history adds nothing.
        """
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for payload in payloads:
            key = project_key(payload) or str(payload.get("project") or "")
            groups.setdefault(key, []).append(payload)
        changed = False
        for key, group in groups.items():
            if self.project and key and not self.in_project_scope(key):
                continue
            label = self.project_label(key, feed_project_name(group[0], ""))
            if self.apply_feed_history({"history": group}, key, label):
                changed = True
        return changed

    def report_feed_failure(self, exc: EngineError) -> None:
        """State a work-event feed failure once per distinct failure."""
        message = redact(exc.message)
        if message == self.feed_failure:
            return
        self.feed_failure = message
        self.show_failure(exc)

    def apply_feed_snapshot(
        self, payload: Dict[str, Any], late: bool = False
    ) -> bool:
        """Take one project's snapshot as its state and show its recent history."""
        key = project_key(payload) or str(payload.get("project") or "")
        if not key:
            key = self.project or ""
        if self.project and key and not self.in_project_scope(key):
            return False
        tasks = feed_task_entries(payload)
        if tasks is None:
            tasks = []
        _present, stage = feed_stage(payload)
        name = feed_project_name(payload, "")
        if not name:
            existing = self.feed_projects.get(key)
            if existing and existing.get("name"):
                name = str(existing["name"])
        if not name:
            for project_name, label, _entries, _stage in self.project_work:
                if project_name == key:
                    name = label
                    break
        label = self.project_label(key, name)
        history_changed = self.apply_feed_history(payload, key, label)
        self.remember_release_names(payload)
        # A snapshot is the project's whole state: the release and the task it
        # reports as current are the ones it names, and none is kept from a
        # snapshot before it.
        self.feed_projects[key] = {
            "tasks": tasks,
            "stage": stage,
            "name": name or key,
            # The name the snapshot itself gives the project, so the block
            # names the project by it and never by the title of a work event.
            "label": name or key,
            "release": self.release_display_name(feed_release_name(payload)),
            "counts": release_counts(payload),
            "marker": feed_release_marker(payload),
            "task": str(payload.get("task") or "").strip() or None,
        }
        display_changed = self.apply_feed_display(
            key, snapshot=True, late=late
        )
        if history_changed:
            self.keep()
        return bool(history_changed or display_changed)

    def apply_feed_event(
        self, payload: Dict[str, Any], late: bool = False
    ) -> bool:
        """Apply one work event to the state of the project it belongs to."""
        event = str(payload.get("event") or "").strip().lower()
        key = project_key(payload) or str(payload.get("project") or "")
        if not key:
            if self.project:
                key = self.project
            elif len(self.feed_projects) == 1:
                key = next(iter(self.feed_projects))
            else:
                key = ""
        if self.project and key and not self.in_project_scope(key):
            return False
        if (
            self.project
            and key
            and key not in self.feed_projects
            and self.project in self.feed_projects
            and self.in_project_scope(key)
        ):
            # A report naming the project by another of its names still
            # belongs to the state the session follows for it.
            key = self.project
        label = self.project_label(key, feed_project_name(payload, ""))
        if payload.get("history") and feed_activity_event(payload, event):
            # A recent action the engine reports when a subscription joins
            # work already under way is history: it is shown once, bounded to
            # the page the main area gives it, and never replayed as new work.
            return self.apply_feed_history({"history": [payload]}, key, label)
        if feed_activity_event(payload, event):
            if event == "idle":
                # A quiet report says nothing of that project is running any
                # more: an action that never reported a final state ended.
                return self.abandon_feed_actions(key or label)
            return self.apply_feed_activity(payload, event, key, label)
        if event in WORK_CHANGE_KINDS:
            change = feed_change_data(payload, event, "")
            if change is not None:
                return self.add_feed_proposal(change, key, label)
            return False
        self.remember_release_names(payload)
        state = self.feed_projects.get(key)
        if state is None:
            state = {
                "tasks": [],
                "stage": None,
                "name": feed_project_name(payload, "") or key,
                "label": feed_project_name(payload, "") or key,
                "release": None,
                "counts": None,
                "marker": None,
                "task": None,
            }
            self.feed_projects[key] = state
        tasks = feed_event_tasks(state.get("tasks") or [], payload)
        state["tasks"] = tasks
        present, stage = feed_stage(payload)
        if present:
            state["stage"] = stage
        name = feed_project_name(payload, "")
        if name:
            state["name"] = name
            state["label"] = name
        counts = release_counts(payload)
        if counts is not None:
            state["counts"] = counts
        marker = feed_release_marker(payload)
        if marker is not None:
            existing = state.get("marker")
            same = (
                isinstance(existing, dict)
                and isinstance(marker, str)
                and marker.strip().lower() in _names_of(existing)
            )
            if not same:
                if existing is not None and marker != existing and counts is None:
                    state["counts"] = None
                state["marker"] = marker
        release = self.release_display_name(feed_release_name(payload))
        if release:
            state["release"] = release
        if str(payload.get("work") or "") == "task":
            # A task event names the task it moves; the task it leaves when
            # that event is the task's last is no longer the work in progress.
            identifier = str(payload.get("id") or payload.get("task") or "").strip()
            if payload.get("final"):
                if not identifier or (
                    str(state.get("task") or "").lower() == identifier.lower()
                ):
                    state["task"] = None
            elif identifier:
                state["task"] = identifier
        return self.apply_feed_display(key, snapshot=False, late=late)

    def abandon_feed_actions(self, project: Optional[str] = None) -> bool:
        """Show the actions still running as not completed once their work ends.

        The work an action belongs to ends without that action reporting a
        final state — the session stops following the project, the work reports
        that nothing is running anymore, or a fresh subscription replaces the
        old one — so the action is shown as not completed instead of staying on
        the screen reading as running. ``project`` limits the actions taken to
        one project's own when the session follows every project; ``None``
        takes every running action.
        """
        changed = False
        seen: set = set()
        for item in list(self.feed_action_items.values()):
            if id(item) in seen:
                continue
            seen.add(id(item))
            if item.kind != ACTION or item.data.get("outcome") != ACTION_STARTED:
                continue
            if project is not None:
                wanted = project.strip().lower()
                named = str(item.data.get("project_key") or "").strip().lower()
                if not named:
                    named = str(item.data.get("project") or "").strip().lower()
                if named != wanted and not named.startswith(wanted + " ("):
                    continue
            item.data["outcome"] = ACTION_NOT_COMPLETED
            changed = True
        if changed:
            self.composition.journal_touch()
        return changed

    def action_reference(self, data: Dict[str, Any], fallback: str = "") -> str:
        """How one earlier action is named when a retry repeats it."""
        name = str(data.get("name") or "").strip()
        target = str(data.get("target") or "").strip()
        label = " ".join(part for part in (name, target) if part).strip()
        return label or str(data.get("id") or "").strip() or fallback or "?"

    def earlier_action(self, identifier: str) -> Optional[Item]:
        """The action entry an identifier names, when the session showed it."""
        if not identifier:
            return None
        for mapping in (self.feed_action_items, self.stream_action_items):
            item = mapping.get(identifier)
            if item is not None:
                return item
        for mapping in (self.feed_action_items, self.stream_action_items):
            for candidate in reversed(list(mapping.values())):
                if str(candidate.data.get("id") or "") == identifier:
                    return candidate
        return None

    def retry_reference(
        self, retry_ref: str, earlier: Optional[Item], fallback: str
    ) -> str:
        """The action a retry repeats, named by what the owner has seen.

        The work reports a retry by the identifier of the action it repeats,
        which the owner never sees on the entry; the retry names the repeated
        action by its action and its target instead.
        """
        repeated = self.earlier_action(retry_ref)
        source = repeated or earlier
        if source is None:
            return ""
        return self.action_reference(source.data, fallback)

    def running_match(self, data: Dict[str, Any]) -> Optional[Item]:
        """The action still running that one report of the run settles.

        The run names the action it performed and its outcome in reports of
        their own, which may carry different identifiers or leave the target of
        the outcome out. The action already shown and still running — the same
        action, and the same target when the report names one — is settled by
        that report; an action already settled is never matched again.
        """
        if not (data.get("name") or data.get("target")):
            return None
        if data.get("outcome") == ACTION_STARTED:
            # A starting report opens its own entry; only an outcome settles
            # an action already running.
            return None
        for groups in (self.stream_action_list, self.feed_action_list):
            for items in groups.values():
                for candidate in items:
                    if (
                        candidate.kind == ACTION
                        and str(candidate.data.get("outcome") or "")
                        == ACTION_STARTED
                        and self.same_action(candidate.data, data)
                    ):
                        return candidate
        return None

    def action_key(self, data: Dict[str, Any], scope: str = "") -> tuple:
        """What makes two reports the same action when neither names its id."""
        return (
            str(scope or "").strip().lower(),
            str(data.get("name") or "").strip(),
            str(data.get("target") or "").strip(),
        )

    @staticmethod
    def same_action(shown: Dict[str, Any], report: Dict[str, Any]) -> bool:
        """Whether one report speaks of the action an entry already holds.

        A report that names another action or another target is another action,
        even when it carries the same identifier; a report that names neither
        is a later state of the entry it names by identifier.
        """
        for field in ("name", "target"):
            value = str(report.get(field) or "").strip()
            held = str(shown.get(field) or "").strip()
            if value and held and value != held:
                return False
        return True

    @staticmethod
    def names_action(data: Dict[str, Any]) -> bool:
        """Whether a report names its action or its target on its own.

        A report that carries only an identifier, or repeats that identifier
        as its name, is a later state of the action that identifier names.
        """
        identifier = str(data.get("id") or "").strip()
        name = str(data.get("name") or "").strip()
        target = str(data.get("target") or "").strip()
        return bool(target) or bool(name and name != identifier)

    def pair_action(
        self, items: Sequence[Item], data: Dict[str, Any]
    ) -> Optional[Item]:
        """Take the oldest unpaired action of another source for this report.

        The two sources report one action each in its own report, in the order
        the action happened; the first report of a further action on the same
        target pairs with the next unpaired report instead of the settled one.
        """
        started = data.get("outcome") == ACTION_STARTED
        final_states = (ACTION_DONE, ACTION_FAILED, ACTION_NOT_COMPLETED)
        for item in list(items):
            if item.kind != ACTION or not self.same_action(item.data, data):
                continue
            if started and str(item.data.get("outcome") or "") in final_states:
                continue
            if item in items:
                items.remove(item)
            return item
        return None

    @staticmethod
    def remember_action(
        groups: Dict[tuple, List[Item]], key: tuple, item: Item
    ) -> None:
        group = groups.setdefault(key, [])
        if item not in group:
            group.append(item)

    def _add_new_feed_action_item(self, data: Dict[str, Any]) -> Item:
        data = mask_action_data(data)
        if self.composition.live() is not None:
            item = self.composition.report_action(data)
        else:
            block = self.composition.add_activity_item(Item(ACTION, dict(data)))
            item = block.items[0]
        self.keep()
        return item

    ACTION_MERGE_FIELDS = (
        "name",
        "actor",
        "target",
        "reason",
        "result",
        "stage",
        "release",
        "task",
        "progress",
        "project",
        "retry_of",
    )

    def merge_action_item(self, item: Item, data: Dict[str, Any]) -> bool:
        """Apply one report to an entry already shown; ``False`` if it says the same."""
        changed = False
        final_states = (ACTION_DONE, ACTION_FAILED, ACTION_NOT_COMPLETED)
        for field in self.ACTION_MERGE_FIELDS:
            value = data.get(field)
            if value in (None, ""):
                continue
            if isinstance(value, str):
                value = redact(value)
            if (
                field == "name"
                and str(value).strip() == str(data.get("id") or "").strip()
                and str(data.get("id") or "").strip()
            ):
                # An identifier repeated as a name names no action of its own.
                continue
            if item.data.get(field) != value:
                item.data[field] = value
                changed = True
        if data.get("outcome") and item.data.get("outcome") != data["outcome"]:
            if not (
                item.data.get("outcome") in final_states
                and data["outcome"] == ACTION_STARTED
            ):
                # A settled entry is never reopened by a stale running report.
                item.data["outcome"] = data["outcome"]
                changed = True
        if data.get("outcome") in final_states and item.data.get("progress"):
            item.data["progress"] = ""
            changed = True
        if changed:
            self.composition.journal_touch()
        return changed

    def add_feed_action(self, data: Dict[str, Any]) -> bool:
        """Show one concrete work action, updating it in place by identity.

        A repeated report of the same action is the same entry, never a second
        one: the entry improves in place as its state, progress and result
        arrive. An action the owner's own request already showed is settled on
        that same entry, matched by its identifier or, when none is carried, by
        what it did and what it acted on. A retry is its own entry naming the
        action it repeats.
        """
        data = mask_action_data(dict(data))
        identifier = str(data.get("id") or "")
        scope = self.project or str(data.get("project") or "")
        key = self.action_key(data, scope)
        retry_ref = str(data.get("retry_of") or "")
        item = None
        if identifier:
            candidate = self.feed_action_items.get(identifier)
            if candidate is None:
                candidate = self.stream_action_items.get(identifier)
            if candidate is not None and candidate.kind == ACTION:
                if not self.names_action(data) or self.same_action(
                    candidate.data, data
                ):
                    if (
                        retry_ref
                        and not candidate.data.get("retry_of")
                        and str(candidate.data.get("id") or "") == retry_ref
                    ):
                        # A retry is its own entry, never a rewrite of the
                        # action it repeats; a later report of the retry itself
                        # settles the entry the retry already has.
                        item = None
                    else:
                        item = candidate
            elif identifier in self.stream_action_ids:
                return False
        if item is None and not retry_ref:
            item = self.pair_action(self.stream_action_list.get(key, []), data)
        if item is None and not retry_ref:
            matched = self.feed_action_by_key.get(key)
            if matched is not None and self.same_action(matched.data, data):
                held = str(matched.data.get("id") or "")
                if not identifier or not held or held == identifier:
                    item = matched
        if item is None and not retry_ref:
            item = self.running_match(data)
        final_states = (ACTION_DONE, ACTION_FAILED, ACTION_NOT_COMPLETED)
        if (
            item is None
            and not retry_ref
            and data.get("outcome") == ACTION_STARTED
        ):
            settled = self.feed_action_by_key.get(key)
            if (
                settled is not None
                and settled.kind == ACTION
                and self.same_action(settled.data, data)
                and settled.data.get("outcome") in final_states
                and (
                    not identifier
                    or not str(settled.data.get("id") or "")
                    or str(settled.data.get("id") or "") == identifier
                )
            ):
                # A running report that repeats an action already settled is
                # a stale repeat, never a new entry; another identifier of the
                # same name and target is a further action of its own.
                return False
        if item is not None:
            if retry_ref:
                # A later report of the retry itself keeps naming the action it
                # repeats by what the owner saw, never by its identifier.
                reference = self.retry_reference(retry_ref, item, identifier)
                if reference:
                    data["retry_of"] = reference
                else:
                    data.pop("retry_of", None)
            changed = self.merge_action_item(item, data)
            if identifier:
                self.feed_action_items.setdefault(identifier, item)
            self.feed_action_by_key[key] = item
            if data.get("outcome") in final_states:
                self.keep()
            return changed
        if retry_ref:
            earlier = self.earlier_action(retry_ref)
            if earlier is None:
                for candidate in reversed(list(self.feed_action_items.values())):
                    if (
                        candidate.data.get("name") == data.get("name")
                        and candidate.data.get("target") == data.get("target")
                        and candidate.data.get("actor") == data.get("actor")
                    ):
                        earlier = candidate
                        break
            reference = self.retry_reference(retry_ref, earlier, retry_ref)
            if reference:
                data["retry_of"] = reference
            else:
                data.pop("retry_of", None)
        if not identifier:
            self.feed_sequence += 1
            identifier = "activity-%d" % self.feed_sequence
            data["id"] = identifier
        item = self._add_new_feed_action_item(data)
        self.feed_action_items[identifier] = item
        self.feed_action_by_key[key] = item
        if data.get("name") or data.get("target"):
            self.remember_action(self.feed_action_list, key, item)
        return True

    def add_feed_proposal(
        self, data: Dict[str, Any], key: str, label: str
    ) -> bool:
        """Show one code change the work reported as a diff."""
        identifier = str(data.get("id") or "")
        files = self.mask_files(data.get("files") or [])
        if not files:
            return False
        token = (
            "proposal",
            key,
            identifier or repr(files),
        )
        if token in self.feed_proposals_seen:
            return False
        self.feed_proposals_seen.add(token)
        item = Item(PROPOSAL, {"id": identifier, "files": files})
        if self.composition.live() is not None:
            self.composition.add(item)
        else:
            self.composition.add_activity_item(item)
        self.keep()
        return True

    def apply_feed_activity(
        self, payload: Dict[str, Any], event: str, key: str, label: str
    ) -> bool:
        """Show the concrete action or code change one work event reports."""
        changed = False
        action = feed_activity_action(payload, event, label)
        if action is not None:
            # The project the action was reported for decides which project's
            # quiet report ends it, whatever wording its label carries.
            action["project_key"] = key
            if self.add_feed_action(action):
                changed = True
            if self.indicator_on:
                # The work reported beside the request names the action under
                # way, so the in-flight indicator follows that action too.
                shown = indicator_action_text(action)
                if shown:
                    self.update_indicator(shown)
        fallback = str(action.get("target") or "") if action else ""
        change = feed_change_data(payload, event, fallback)
        if change is not None and self.add_feed_proposal(change, key, label):
            changed = True
        return changed

    def history_entries(
        self, payload: Dict[str, Any], key: str, label: str
    ) -> List[Dict[str, Any]]:
        """The reported recent history as the entries the main area can show."""
        entries: List[Dict[str, Any]] = []
        for raw in feed_history_payloads(payload):
            if isinstance(raw, str):
                text = redact(raw.strip())
                if not text:
                    continue
                full = redact(text + self.activity_attribution(label, text))
                entries.append(
                    {
                        "kind": ACTIVITY,
                        "token": ("text", key, text),
                        "text": full,
                    }
                )
                continue
            if not isinstance(raw, dict):
                continue
            event = str(raw.get("event") or raw.get("kind") or "").strip().lower()
            target = _feed_text(_feed_first(raw, FEED_ACTION_TARGET_FIELDS))
            change = feed_change_data(raw, event or "proposal", target)
            if change is not None:
                identifier = str(change.get("id") or "")
                files = self.mask_files(change.get("files") or [])
                if not files:
                    continue
                shown = dict(change)
                shown["files"] = files
                entries.append(
                    {
                        "kind": PROPOSAL,
                        "token": (
                            "proposal",
                            key,
                            identifier or repr(files),
                        ),
                        "data": shown,
                    }
                )
                continue
            action: Optional[Dict[str, Any]] = None
            if event in ACTIVITY_EVENT_KINDS:
                if event == "idle":
                    continue
                action = feed_activity_action(raw, event, label)
            else:
                has_action = bool(
                    _feed_first(raw, FEED_ACTION_NAME_FIELDS)
                    or _feed_first(raw, FEED_ACTOR_FIELDS)
                )
                if event in stream.ACTION_KINDS or (
                    has_action
                    and (
                        "state" in raw
                        or "status" in raw
                        or "action" in raw
                        or "actor" in raw
                    )
                ):
                    action = feed_activity_action(raw, "activity", label)
            if action is not None:
                identifier = str(action.get("id") or "")
                token = (
                    ("action", key, identifier)
                    if identifier
                    else (
                        "action",
                        key,
                        action.get("name"),
                        action.get("target"),
                        action.get("outcome"),
                    )
                )
                entries.append({"kind": ACTION, "token": token, "data": action})
                continue
            release = self.history_release_name(raw)
            work = str(raw.get("work") or "").strip().lower()
            task = "" if work == "release" else _feed_text(
                _feed_first(raw, ("task", "task_id", "work_id", "id"))
            )
            text = _feed_text(
                _feed_first(raw, ("text", "summary", "description"))
            )
            if text:
                if release and not task and release not in text and (
                    work == "release"
                    or RELEASE_STAGE_FIELD in raw
                    or "stage" in raw
                ):
                    # The release a stage entry belongs to is named beside it.
                    text += " · " + (
                        _message("action_release", self.lang) % release
                    )
                full = redact(text + self.activity_attribution(label, text))
                entries.append(
                    {
                        "kind": ACTIVITY,
                        "token": ("text", key, text),
                        "text": full,
                    }
                )
                continue
            if task:
                title = _feed_text(_feed_first(raw, ("title", "name")))
                shown = (task + " " + title).strip() if title else task
                concrete = _feed_text(raw.get(TASK_STAGE_FIELD))
                if not concrete and isinstance(raw.get("task"), dict):
                    concrete = task_stage(raw["task"])
                state_text = _feed_text(raw.get("status"))
                if not state_text:
                    state_text = _feed_text(raw.get("stage"))
                base = _message("action_task", self.lang) % shown
                if concrete:
                    base += ": " + concrete
                elif state_text:
                    base += ": " + state_text
                full = redact(base + self.activity_attribution(label, base))
                entries.append(
                    {
                        "kind": ACTIVITY,
                        "token": ("text", key, full),
                        "text": full,
                    }
                )
            else:
                concrete = _feed_text(raw.get(RELEASE_STAGE_FIELD))
                if not concrete and isinstance(raw.get("release"), dict):
                    _found, stage = _feed_release_stage(raw.get("release"))
                    concrete = _feed_text(stage)
                if concrete:
                    base = _message("section_stage", self.lang) % concrete
                    if release:
                        base += " · " + (
                            _message("action_release", self.lang) % release
                        )
                    full = redact(base + self.activity_attribution(label, base))
                    entries.append(
                        {
                            "kind": ACTIVITY,
                            "token": ("text", key, full),
                            "text": full,
                        }
                    )
        return entries

    @staticmethod
    def history_release_name(raw: Dict[str, Any]) -> str:
        """The release one reported history entry names, if it names one."""
        value = raw.get("release")
        if isinstance(value, dict):
            if not release_present(value):
                return ""
            return str(release_title(value)[1] or "").strip()
        return _feed_text(_feed_first(raw, ("release", "release_id")))

    def reported_history_room(self) -> Tuple[int, int, int]:
        """The width, height and rows reported history may take on the screen.

        Reported history arrives above the input window when the session joins
        work already under way. The rows already standing there — the identity,
        the dialog, the work state and the live part — keep their place, so the
        reported history is given at most one visible page of the main area and
        at most the rows free on the screen. Joining work therefore never fills
        the terminal or pushes output already written away.
        """
        width, height = self.terminal.size()
        width, height = max(1, width), max(1, height)
        page = screen.diff_page_rows(height)
        if not self.terminal.is_tty():
            return width, height, page
        used = len(self.identity_block(width))
        used += len(self.composition.conversation(width, height))
        used += 2 + len(self.composition.work_lines())
        used += len(self.composition.section_lines(width))
        used += len(self.composition.indicator_lines(width))
        used += screen.INPUT_MIN_ROWS + screen.BLOCK_ROWS
        return width, height, min(page, max(0, height - used))

    def history_entry_lines(
        self, entry: Dict[str, Any], width: int, height: int
    ) -> List[str]:
        """The rows one reported history entry takes on the screen."""
        kind = entry["kind"]
        if kind == ACTION:
            item = Item(ACTION, mask_action_data(entry["data"]))
        elif kind == PROPOSAL:
            files = self.mask_files(entry["data"].get("files") or [])
            item = Item(
                PROPOSAL,
                {"id": entry["data"].get("id") or "", "files": files},
            )
        else:
            item = Item(
                ACTIVITY, {"text": redact(str(entry.get("text") or ""))}
            )
        return self.composition.item_lines(item, max(1, width), height)

    def apply_feed_history(
        self, payload: Dict[str, Any], key: str, label: str
    ) -> bool:
        """Show the recent history the work reports when the session joins it.

        The reported history is the starting point of the work already under
        way. Only the part that fits within one visible page of the main area
        is written, keeping the entries nearest the current moment, so joining
        work with a long history never fills the terminal or pushes the dialog
        already on the screen away. Each reported entry is shown once, and the
        current stage and task state follow from the state itself.
        """
        entries = self.history_entries(payload, key, label)
        if not entries:
            return False
        width, height, budget = self.reported_history_room()
        chosen: List[Dict[str, Any]] = []
        used = 0
        for entry in reversed(entries):
            if entry["token"] in self.feed_history_seen:
                continue
            rows = len(self.history_entry_lines(entry, width, height))
            if used + rows > budget:
                break
            chosen.append(entry)
            used += rows
        self.feed_history_seen.update(entry["token"] for entry in entries)
        changed = False
        for entry in reversed(chosen):
            kind = entry["kind"]
            if kind == ACTION:
                if self.add_feed_action(entry["data"]):
                    changed = True
            elif kind == PROPOSAL:
                if self.add_feed_proposal(entry["data"], key, label):
                    changed = True
            else:
                self.composition.add_activity_item(
                    Item(ACTIVITY, {"text": redact(str(entry["text"]))})
                )
                changed = True
        return changed

    def report_history_text(
        self, text: str, key: str, label: str
    ) -> bool:
        """Show one reported history line once, named for its project."""
        shown = str(text or "").strip()
        if not shown:
            return False
        token = ("text", key, shown)
        if token in self.feed_history_seen:
            return False
        self.feed_history_seen.add(token)
        full = shown + self.activity_attribution(label, shown)
        return self.report_activity([full])

    def apply_feed_display(
        self,
        key: str,
        snapshot: bool = False,
        late: bool = False,
    ) -> bool:
        """Show the work state the feed last reported.

        ``late`` marks a report the daemon delivered before the work settled:
        it still says what the work was, and never turns the settled outcome
        back into work in progress.
        """
        if self.project:
            state = self.feed_project_state()
            if state is None:
                return False
            tasks = list(state.get("tasks") or [])
            stage = state.get("stage")
            release = str(state.get("release") or "")
            self.work_entries = tasks
            self.release_stage = stage
            self.release_name = self.release_display_name(state.get("release"))
            self.release_marker = state.get("marker")
            self.release_counts = state.get("counts")
            self.project_stages[self.project] = stage
            changed = False
            if snapshot:
                # A snapshot is the state the session joins, never a replayed
                # transition: it sets the baseline and the display.
                self.observe_tasks(tasks, self.project, release, silent=True)
                self.observe_stage(stage, self.project, release, silent=True)
            else:
                activity = self.observe_tasks(
                    tasks, self.project, release, from_event=True
                )
                stage_entry = self.observe_stage(stage, self.project, release)
                if stage_entry:
                    activity.append(stage_entry)
                if self.report_activity(activity):
                    changed = True
            working = next(
                (
                    entry
                    for entry in tasks
                    if task_state(entry) in TASK_WORKING_STATES
                ),
                None,
            )
            self.note_work_in_progress(
                task_name(working) if working is not None else None, late=late
            )
            self.follow_release_row()
            return self.update_section() or changed
        projects: List[Tuple[str, str, List[Dict[str, Any]], Optional[str]]] = []
        work: List[Dict[str, Any]] = []
        for name, state in self.feed_projects.items():
            tasks = list(state.get("tasks") or [])
            projects.append(
                (name, state.get("name") or name, tasks, state.get("stage"))
            )
            work.extend(tasks)
        self.project_work = projects
        self.work_entries = work
        self.release_stage = None
        self.release_name = None
        self.release_marker = None
        self.release_counts = None
        state = self.feed_projects.get(key)
        changed = False
        if state is not None:
            tasks = list(state.get("tasks") or [])
            stage = state.get("stage")
            release = str(state.get("release") or "")
            label = self.project_label(
                key, str(state.get("name") or state.get("label") or key)
            )
            if snapshot:
                self.observe_tasks(tasks, key, release, label, silent=True)
                self.observe_stage(stage, key, release, label, silent=True)
            else:
                activity = self.observe_tasks(
                    tasks, key, release, label, from_event=True
                )
                stage_entry = self.observe_stage(
                    stage, key, release, label
                )
                if stage_entry:
                    activity.append(stage_entry)
                if self.report_activity(activity):
                    changed = True
        return self.update_section() or changed

    def state_snapshot(
        self, quiet: bool = False
    ) -> Optional[Tuple[List[str], List[str], List[str]]]:
        """Read the state and keep its failure stated once, or ``None``.

        ``quiet`` states nothing: the state read at the start of the session
        runs beside the input, and the session's opening line is the only thing
        it has to say. A failure that is stated is stated once per distinct
        message, and the message is masked before it is kept, so one outage is
        never repeated as a wall of text.
        """
        if self.stopped:
            return None
        if not self.engine_ready:
            # The startup failure is already stated and each request retries it;
            # an engine that was never confirmed is not asked for its state.
            return None
        try:
            snapshot = self.read_work()
        except EngineError as exc:
            failure = redact(failure_statement(exc))
            repeated = failure == self.state_failure
            # A quiet read states nothing and keeps the stated failure as it
            # is: only a message the owner was shown counts as repeated.
            if not quiet:
                self.state_failure = failure
                if not repeated:
                    self.show_failure(exc)
            return None
        self.state_failure = None
        return snapshot

    def state_lines(self, quiet: bool = False) -> Optional[List[str]]:
        """The state of the work as text, or ``None`` when it was not read."""
        snapshot = self.state_snapshot(quiet=quiet)
        return None if snapshot is None else snapshot[0]

    def show_state(
        self,
        lines: Sequence[str],
        journal: Optional[Sequence[str]] = None,
        section: Optional[Sequence[str]] = None,
    ) -> None:
        """Keep the state masked and show it in the work state region.

        The text is masked before it is kept, so the copy the session holds is
        exactly what the screen showed and a later repeat stays masked. A state
        that did not change is not drawn again: the region states the state it
        describes once, and again only when that state actually changed. The
        section is kept the same way, so the rows a terminal draws are masked
        as well.
        """
        text = redact("\n".join(lines))
        kept_journal = [redact(line) for line in journal or []]
        kept_section = [redact(line) for line in section or []]
        kept_listing = self.shown_listing_region()
        block = self.block_lines()
        if (
            text == self.last_state
            and kept_journal == self.state_journal
            and kept_section == self.section
            and kept_listing == self.listing_region
            and block == self.block
        ):
            return
        self.last_state = text
        self.state_journal = kept_journal
        self.section = kept_section
        self.block = block
        self.sync_work()
        self.paint()

    def refresh(self, quiet: bool = False) -> None:
        """Read the task and release state and show it.

        The state is read when the session starts and after a request the owner
        made, so what the owner sees of the project is what their own request
        produced, and a change made elsewhere appears with the next request. A
        session nobody is asking anything of reads beside the input what the
        engine waits to say.
        """
        if self.stopped:
            return
        snapshot = self.state_snapshot(quiet=quiet)
        if snapshot is None:
            return
        if self.stopped:
            # The session ended while the read was beside the input; a terminal
            # the session gave back is not drawn on again.
            return
        self.show_state(*snapshot)
        # With no project set the daemon reports the work of every project: each
        # message it reports appears once, in the order it reports them.
        self.show_daemon_messages()
        # Activity entries the read reported are shown with the state it gave.
        self.paint()

    def read_state_beside_input(self) -> None:
        """Read the state of the session's first moment beside the input.

        The session paints its input line before it asks the engine anything,
        and the one read that opens the session happens where it cannot hold a
        key back: a typed character is echoed while the read is still running.
        """
        if self.stopped or not self.engine_ready:
            return
        with self.state_read_lock:
            self.state_read_at = time.monotonic()
            thread = threading.Thread(target=self._read_state_once, daemon=True)
            self.state_reader = thread
            thread.start()

    def _read_state_once(self) -> None:
        try:
            self.refresh(quiet=True)
        except Exception:  # pragma: no cover - a read never ends the session
            return

    def read_reported_state(self) -> None:
        """Read what the engine reports with no request of the owner's own.

        A decision the agent needs and a daemon message may reach the engine
        while the owner sits at the prompt: the questions it still waits for are
        read from the state it reports, and with no project set so is the work
        every project holds. The work of the active project is read as well, so
        the work area follows the engine's work as it moves from one task to the
        next while the session stays open, wherever the engine does that work. A
        read that finds nothing new draws nothing.
        """
        if self.stopped or not self.engine_ready:
            return
        with self.state_lock:
            # A state the engine could not report keeps the questions it last
            # reported, so no question the owner never answered is dropped.
            found: set = set()
            if not self.project:
                daemon = self.read_daemon_state()
                if daemon is None:
                    # A report the engine could not give keeps the questions it
                    # last named, so nothing it reported is dropped.
                    found |= self.daemon_question_keys
                else:
                    (
                        reports,
                        questions,
                        entries,
                        _has_projects,
                        projects,
                        stated,
                    ) = daemon
                    self.remember_daemon_messages(reports)
                    self.daemon_question_keys = set(questions)
                    found |= questions
                    # The work area follows the work the daemon reported for
                    # every project it holds, with none of it taken for this
                    # session's own.
                    self.work_entries = entries
                    self.project_work = projects
                    self.project_states = stated
                    self.release_stage = None
                    self.release_name = None
                    self.release_marker = None
                    self.release_counts = None
            session = self.read_session_state()
            if session is None:
                # A session the engine could not report keeps the questions it
                # last named, so nothing it reported is dropped.
                found |= self.state_question_keys
            else:
                found |= self.collect_questions(session, self.session_project(session))
            # Every read settles on what it found: a source that could not
            # report keeps the questions it last reported above.
            self.settle_state_questions(found)
            # The engine works the active project while the owner waits, so the
            # work area follows that project's work as it moves; with no project
            # set it follows the daemon's work reported above.
            if self.project:
                self.follow_project_work()
            else:
                self.update_section()
        if self.stopped:
            # The session ended while the read was beside the input.
            return
        # The work area is composed before a new daemon message is written, so
        # the screen never shows a project's new message beside the work area
        # of the read before it.
        self.sync_work()
        self.show_daemon_messages()
        self.paint()

    def read_reported_beside_input(self, force: bool = False) -> None:
        """Read what the engine reports while the owner waits, beside the input.

        The read happens in the background and at most once per interval, so no
        keystroke is held back by it and a read still running is never
        overlapped. A request of the owner's own carries its own state. A work
        change the live feed delivered asks for the daemon's own report at once,
        so the report beside the work rows never lags behind them.
        """
        if self.stopped or not self.engine_ready:
            return
        if self.active or (self.worker is not None and self.worker.running()):
            return
        with self.state_read_lock:
            thread = self.state_reader
            if thread is not None and thread.is_alive():
                return
            now = time.monotonic()
            if not force and now - self.state_read_at < IDLE_STATE_INTERVAL:
                return
            self.state_read_at = now
            thread = threading.Thread(target=self._read_reported_once, daemon=True)
            self.state_reader = thread
            thread.start()

    def _read_reported_once(self) -> None:
        try:
            self.read_reported_state()
        except Exception:  # pragma: no cover - a read never ends the session
            return

    def join_state_reader(self) -> None:
        """Let the read beside the input finish; the session is ending."""
        with self.state_read_lock:
            thread = self.state_reader
            self.state_reader = None
        if thread is not None:
            thread.join(2.0)

    # -- input ----------------------------------------------------------

    def sync_suggestions(self) -> None:
        """Let the list of the engine's commands follow the message as it stands.

        A slash that opens the message opens the list, every further character
        narrows it, and a message that no longer opens with a slash closes it,
        so the list and the text the owner reads never disagree.
        """
        with self.input_lock:
            self.suggest.follow(self.composer.text())
            self.composition.set_suggestions(self.suggest.surface())

    def read_keys(self, timeout: float = READ_TIMEOUT) -> List[Key]:
        """The keys that arrived, or none when the owner has not typed.

        A terminal that marks a paste hands it over as one key carrying the whole
        block, so no line break of it is a send, and the keys the owner presses
        are acted on exactly as they were typed. A terminal that gives no
        separate signal for a paste — one that said it does not know the paste
        marking, or one that has not said anything at all — hands the text of a
        paste over as ordinary keystrokes: there the line breaks that further
        keys follow in the same read are content of the input window, and a line
        break that ends what arrived is the owner's own send, exactly as it is
        when nothing is pasted. A block that arrives marked proves the terminal
        marks pastes even when it never answered, so its keys are the owner's.
        """
        data = self.terminal.read(timeout)
        if not data:
            return []
        keys = self.decoder.feed(data)
        if not keys or not self.terminal.is_tty():
            return keys
        if any(key.name == "paste" for key in keys):
            self.terminal.saw_marked_paste()
            return keys
        if self.terminal.marks_pastes():
            return keys
        return as_pasted(keys)

    def dispatch(self, key: Key) -> None:
        """Act on one key: decide a proposal, answer, walk a list, edit or submit."""
        name = key.name
        if name == "newline" and not self.terminal.is_tty():
            # A stream that is not a terminal supplies lines, not keystrokes:
            # the line break of such a stream is the end of the message.
            name = "enter"
        if self.secret_prompt is not None:
            self.handle_secret_key(name, key.text)
            return
        if self.pending_proposal() is not None and self.decide_with(key):
            return
        if self.pending_questions() and self.answer_with(key):
            return
        if name == "interrupt":
            self.interrupt()
            return
        # The commands offered after a slash act on the keys that would
        # otherwise move the caret, recall a message or send the text: while
        # the list is open they walk it and accept an entry instead.
        self.sync_suggestions()
        if self.suggest.opened() and self.composition.task_view:
            # Typing a slash starts another engine command; the task view gives
            # way so the command list stays visible and behaves as it always has.
            self.composition.set_task_view(None)
        if self.suggest.opened():
            if name == "escape":
                # Dismissing keeps everything typed and sends nothing; the list
                # comes back only when a new slash opens a message.
                self.suggest.dismiss()
                self.sync_suggestions()
                self.paint(echo=True)
                return
            if name in ("up", "down"):
                self.suggest.move(-1 if name == "up" else 1)
                self.sync_suggestions()
                self.paint(echo=True)
                return
            if name == "enter":
                self.choose_suggestion()
                return
        if self.composition.task_view and self.handle_task_view_key(key):
            return
        if name == "escape":
            if self.worker is not None and self.worker.running():
                self.interrupt()
            return
        if name == "action-details":
            # The compact entries shorten a long target and a proposal shows a
            # preview of its diff; the whole of both stays one key away.
            self.show_details()
            return
        if name == "redraw":
            # The screen is written, not repainted: a redraw only draws the
            # live region again, and only if it changed.
            self.paint()
            return
        if name in SCREEN_KEYS:
            # The terminal scrolls its own scrollback; the session writes
            # nothing for a key it does not act on.
            return
        if name == "enter":
            with self.input_lock:
                text = self.composer.text()
            if text.strip():
                self.submit(text)
            return
        with self.input_lock:
            self.fit_composer()
            outcome = self.composer.handle(key)
        if outcome == "leave":
            self.leave_requested = True
        self.paint(echo=True)

    def choose_suggestion(self) -> None:
        """Accept the highlighted entry: the engine runs it, the rest stays typed.

        What the owner typed after the command name stays in the input window
        instead of travelling with the command, because completing a command's
        arguments is not this surface's work. A list whose query matches no
        command accepts nothing: the text stays for the owner to correct and
        nothing is sent.
        """
        with self.input_lock:
            message = self.composer.text()
            name = self.suggest.highlighted()
            if name is None or name == config.NAME:
                if not is_client_command(message):
                    return
                # A command the client carries out itself is carried out by hand
                # exactly as typed, whole; no engine command is invented for it.
                self.composer.clear()
                self.sync_suggestions()
                self.paint(echo=True)
                self.accept(message)
                return
            keep = slash.remainder(message, name)
            if keep:
                self.composer.replace(keep)
            else:
                self.composer.clear()
        self.sync_suggestions()
        self.paint(echo=True)
        self.accept(slash.SLASH + name, name=name)

    def fit_composer(self) -> None:
        """Let the caret move over the rows the input window draws.

        The width is the one the window draws the message with, read at the
        keystroke, so a message that wraps over several rows is navigated as the
        owner sees it and a redrawn window is followed at once. A surface that
        draws no window leaves the message as the lines it was typed in.
        """
        if not self.terminal.is_tty():
            return
        width, _height = self.terminal.size()
        self.composer.width = input_room(width, PROMPT)

    def show_details(self) -> None:
        """Show the whole of what an entry shortened, once.

        The journal is written once and never rewritten, so the whole of the
        shortened content is written below what was already shown, as one entry
        of its own.
        """
        width, height = self.terminal.size()
        item = self.composition.details_item(max(1, width), height)
        if item is None:
            return
        created = self.composition.live() is None
        self.composition.add(item)
        if created:
            # An entry shown after a turn ended is complete in itself, not an
            # answer that is still arriving.
            self.composition.finish(DONE)
        self.keep()
        # The owner asked for more of what the screen holds: the screen is
        # drawn again even while a proposal waits for the decision.
        self.proposal_shown = None
        self.paint()

    def submit(self, text: str) -> None:
        """Accept one message now, without waiting for the answer in progress."""
        if self.pending_proposal() is not None or self.pending_questions():
            # A new request is accepted only after the decision or the answer.
            return
        if not text.strip():
            return
        with self.input_lock:
            self.composer.clear()
        self.accept(text)
        self.paint()

    def accept(self, text: str, name: Optional[str] = None) -> str:
        """Record one message and queue the request it asks for.

        A message is accepted whether or not an answer is arriving: what the
        owner sends is shown at once and runs as soon as the engine is free. A
        proposal waiting for its decision, or a question waiting for its
        answer, holds the next request back. ``name`` is an engine command the
        owner picked out of the list: the request forwards that command exactly
        as the engine names it and reads no sentence out of the message.
        """
        if self.pending_proposal() is not None or self.pending_questions():
            return "continue"
        spoken = text
        config_intent: Optional[Dict[str, Any]] = None
        help_command = False
        exit_command = False
        if (name is None or name == config.NAME) and config.is_command(text):
            config_intent = config.parse_command(text)
            spoken = config.display_text(text)
        elif name is None and is_help_command(text):
            help_command = True
            spoken = text.strip()
        elif name is None and is_exit_command(text):
            exit_command = True
            spoken = text.strip()
        if help_command or exit_command:
            # These commands speak the session's own language and never change
            # it: their words are command names, not a sentence of the owner's.
            lang = self.lang
        else:
            lang = language_of(spoken, self.next_lang)
            self.next_lang = lang
        # Whether the session is free to speak the new language at once. While
        # an answer runs, the queued message takes its language when it starts.
        idle = (
            not self.active
            and self.worker is None
            and not self.queued
            and (self.worker_thread is None or not self.worker_thread.is_alive())
        )
        with self.input_lock:
            self.composer.remember(spoken)
        if config_intent is not None:
            intent = {"kind": "config", "config": config_intent}
        elif help_command:
            intent = {"kind": "help"}
        elif exit_command:
            intent = {"kind": "leave"}
        elif name:
            intent = {"kind": "command", "name": name}
        else:
            intent = resolve(text)
        kind = intent["kind"]

        if kind == "leave":
            self._use_language(lang, fresh=idle)
            self.leave_requested = True
            return "leave"

        intent["lang"] = lang
        intent["owner"] = spoken
        self.composition.set_task_view(None)
        if idle:
            self._use_language(lang, fresh=True)
        with self.queue_lock:
            if spoken:
                # The sent message is on the screen at once and stays there
                # until the output of its request appears. A session that is
                # free writes it straight into the conversation; a message
                # waiting behind an earlier request is shown in full beside
                # the input window until its own request starts and takes its
                # place in the journal.
                intent["owner_block"] = self.composition.add_owner(
                    redact(spoken), waiting=not idle
                )
            self.queued.append(intent)
        self.start_worker()
        self.sync_work()
        self.paint()
        return "continue"

    def interrupt(self) -> None:
        """Stop the answer that is arriving; the session stays open."""
        if self.pending_questions():
            # Interrupting leaves the question unanswered: nothing is sent and
            # the session stays open for the next request.
            self.leave_questions("question_left")
            return
        if self.pending_proposal() is not None:
            # Interrupting the prompt leaves the proposal undecided: nothing is
            # applied and the session stays open for the next request.
            self.cancel_proposal()
            return
        runner = self.worker
        if runner is not None:
            if not runner.finished:
                # The runner may exist before its engine process has started;
                # interrupting it still reports the answer as cut short.
                runner.interrupt()
                self.sync_work()
                self.paint()
            return
        if self.active:
            # The request was accepted and is about to make its runner: the
            # interrupt is applied to that runner as soon as it exists, so the
            # answer is still reported as interrupted.
            self.interrupt_pending = True

    def wait_for_idle(self, timeout: float = 30.0) -> bool:
        """Wait until nothing is running and nothing is queued."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.queue_lock:
                thread = self.worker_thread
                busy = (
                    self.active
                    or (thread is not None and thread.is_alive())
                    or bool(self.queued)
                )
            if not busy:
                return True
            time.sleep(0.01)
        return False

    def end_requests(self, timeout: float = 60.0, interval: float = 0.05) -> None:
        """End the session without taking a decision it can no longer take.

        The requests already accepted are given their answer. A proposal that
        still waits for the owner's decision is left undecided: no answer is
        sent, so the change is never applied, and the request waiting for that
        answer is stopped instead of holding the session open.
        """
        self.stop_work_feed()
        self.cancel_secret_prompt()
        deadline = time.monotonic() + timeout
        while True:
            if self.pending_questions():
                self.abandon_questions()
            if self.pending_proposal() is not None:
                self.abandon_proposal()
            runner = self.worker
            if self.leave_requested and runner is not None and runner.running():
                # Leaving ends the session at once: nothing further is sent.
                runner.interrupt()
            remaining = deadline - time.monotonic()
            if remaining <= 0 or self.wait_for_idle(min(interval, remaining)):
                return

    # -- requests -------------------------------------------------------

    def speak(self, text: str) -> None:
        """Send one free-form request; the answer is shown as it arrives."""
        self.active = True
        self.begin_indicator()
        self.stream_action_ids = set()
        self.stream_action_items = {}
        self.stream_action_keys = {}
        self.stream_action_list = {}
        self.feed_action_list = {}
        self.running_task = None
        self.work_outcome = None
        self.worked_task = None
        earlier = list(self.composition.blocks)
        self.composition.add_answer(LIVE)
        request, left_out = self.composed(earlier, text)
        if left_out:
            self.note_left_out(left_out)
        state = self.settle(self.answer(request))
        self.finish_actions()
        self.composition.finish(state)
        self.clear_indicator()
        self.settle_section(state)
        self.active = False
        self.settle_questions()
        self.worker = None
        self.keep()
        self.paint()

    def answer(self, text: str) -> Optional[stream.Result]:
        """Read one agent answer event by event, until it ends."""
        if not self.confirm_engine():
            return None
        self.start_work_feed()
        operation, params = commands.request("say", self.project, text=text)
        runner = stream.Runner(
            self.daemon,
            operation,
            params,
            self.on_event,
            self.on_finish,
        )
        self.result = None
        with self.work_reports_lock:
            self.pending_work_reports = []
        self.worker = runner
        # A question this request asked keeps it alive: the engine may have
        # printed its answer and still be listening for the owner's decision.
        runner.waiting_for_answer = (
            lambda: self.runner_waits(runner)
            or self.pending_proposal() is not None
        )
        if self.interrupt_pending:
            self.interrupt_pending = False
            runner.interrupt()
        self.sync_work()
        self.paint()
        runner.start()
        # The live work-event feed is applied while the answer runs, so the
        # section names the task being worked on and the stage the release
        # reached as the daemon reports them, and the typed input is never held
        # back by a second read of the work.
        while runner.running():
            runner.join(LIVE_STATE_INTERVAL)
            if self.drain_work_reports():
                self.paint()
            self.drain_work_feed()
        if self.drain_work_reports():
            self.paint()
        self.drain_work_feed()
        runner.join()
        result = self.result
        if (
            result is not None
            and not result.failed()
            and not result.interrupted
        ):
            self.wait_for_stream_actions()
        return self.result

    def message_shown(self, event: stream.Event) -> bool:
        """Whether one daemon message belongs to the mode the session is in.

        With a project active, only a message that names it appears: a message
        naming another project never appears, and neither does one that names
        no project at all, because it cannot belong to the active project. With
        no project active every message appears unfiltered. A question, an
        action or a proposal is not a project message, so no project decides
        whether it is shown. The message never decides the project: it only
        decides whether it is shown.
        """
        if not self.project:
            return True
        known = self.project_names_known()
        if any(name.strip().lower() in known for name in event.projects):
            return True
        if event.projects:
            return False
        return event.kind != stream.TEXT

    def message_source(self, event: stream.Event) -> str:
        """The project a message is written under, when the session has none.

        With a project active every message shown belongs to it, so none is
        written under a name. With no project the session shows the messages of
        every project, so each is written under the name of the project that
        reported it and the owner tells them apart; a message that names no
        project belongs to none and is written as the engine gave it.
        """
        if self.project or not event.projects:
            return ""
        return str(event.projects[0]).strip()

    def on_event(self, event: stream.Event) -> None:
        """Show one thing the engine reported while it worked.

        A message that names another project, or none at all, is not shown while
        this session is on a project of its own. With no project active nothing
        is filtered, and each message states the project it belongs to.
        """
        if not self.message_shown(event):
            return
        if event.kind == stream.TEXT:
            self.composition.append_text(
                redact(str(event.data.get("text") or "")), self.message_source(event)
            )
        elif event.kind == stream.ACTION:
            data = self.action_text(event)
            identifier = str(data.get("id") or "")
            key = self.action_key(data, self.project or "")
            retry_ref = str(data.get("retry_of") or "")
            if retry_ref:
                # A retry names the action it repeats by the action and target
                # the owner already saw, never by an identifier it never saw.
                reference = self.retry_reference(retry_ref, None, retry_ref)
                data["retry_of"] = reference or self.action_reference(
                    data, retry_ref
                )
            item = None
            if identifier:
                item = self.feed_action_items.get(identifier) or (
                    self.stream_action_items.get(identifier)
                )
                if item is not None and item.kind == ACTION:
                    if not self.same_action(item.data, data):
                        item = None
                    elif (
                        retry_ref
                        and str(item.data.get("id") or "") == retry_ref
                    ):
                        # The retry is its own entry, never a rewrite of the
                        # action it repeats.
                        item = None
            if item is None and not retry_ref:
                matched = self.stream_action_keys.get(key)
                if matched is not None and matched.kind == ACTION:
                    if self.same_action(matched.data, data):
                        held = str(matched.data.get("id") or "")
                        if not identifier or not held or held == identifier:
                            item = matched
            if item is None and not retry_ref:
                item = self.pair_action(self.feed_action_list.get(key, []), data)
            if item is None and not retry_ref:
                # The run reports the action it performed and its outcome under
                # identifiers of their own, and the outcome may name the action
                # without its target: it settles the action still running of
                # that name and target, and never rewrites one already settled.
                item = self.running_match(data)
            created = False
            if item is not None and item.kind == ACTION:
                # The same action reported again settles that one entry; a new
                # action, even on the same target, opens its own entry.
                self.merge_action_item(item, data)
                if identifier and not item.data.get("id"):
                    item.data["id"] = identifier
            elif data.get("name") or data.get("target") or retry_ref:
                item = self.composition.report_action(data)
                created = True
            else:
                # An update naming only an identifier of an action the session
                # never showed names no action to show.
                if identifier:
                    self.stream_action_ids.add(identifier)
                self.paint()
                return
            if identifier:
                self.stream_action_ids.add(identifier)
                self.stream_action_items[identifier] = item
            if data.get("name") or data.get("target"):
                self.stream_action_keys[key] = item
            if created and (data.get("name") or data.get("target")):
                self.remember_action(self.stream_action_list, key, item)
            action = indicator_action_text(data)
            if action:
                self.update_indicator(action)
        elif event.kind == stream.PROPOSAL:
            self.offer_proposal(event.data)
            return
        elif event.kind == stream.QUESTION:
            self.report_question(event.data, event.projects)
            return
        elif event.kind == stream.WORK:
            worker = self.worker_thread
            if (
                worker is None
                or worker is threading.current_thread()
                or not worker.is_alive()
            ):
                if self.apply_work_report(event.data):
                    self.paint()
            else:
                # The stream's reader thread never takes the work state: the
                # request's own thread applies the report on its next turn, so
                # reading the answer is never blocked behind the work state.
                with self.work_reports_lock:
                    self.pending_work_reports.append(dict(event.data))
            return
        self.paint()

    def drain_work_reports(self) -> bool:
        """Apply the work progress the request's stream delivered."""
        with self.work_reports_lock:
            if not self.pending_work_reports:
                return False
            reports = self.pending_work_reports
            self.pending_work_reports = []
        changed = False
        for report in reports:
            if self.apply_work_report(report):
                changed = True
        return changed

    def apply_work_report(self, payload: Dict[str, Any]) -> bool:
        """Apply one progress report of the work the request stream carries.

        The work a request moves — a task's status or stage, a release's stage —
        reaches the session as the work feed reports it as well; a report that
        came on the request's own stream is applied on the same state and shows
        the same entries, and one the session already showed adds nothing.
        """
        report = dict(payload)
        name = str(report.get("event") or "").strip().lower()
        if not name or name == stream.WORK:
            name = str(report.get("kind") or report.get("type") or "").strip().lower()
        report["event"] = name if name and name != stream.WORK else "progress"
        return self.apply_feed_event(report)

    def action_text(self, event: stream.Event) -> Dict[str, Any]:
        """One action report as the session keeps it, its text masked.

        What the run says about the action, its target and its result is shown
        as it was reported; only key material is masked, as everywhere else.
        """
        data = dict(event.data)
        for field in ("name", "target", "reason"):
            if data.get(field):
                data[field] = redact(str(data[field]))
        return data

    def pending_stream_actions(self) -> List[Item]:
        """The actions the request reported that have no final state yet."""
        seen: set = set()
        pending: List[Item] = []
        for item in list(self.stream_action_items.values()):
            if id(item) in seen:
                continue
            seen.add(id(item))
            if item.kind == ACTION and item.data.get("outcome") == ACTION_STARTED:
                pending.append(item)
        return pending

    def wait_for_stream_actions(self, timeout: float = 1.0) -> None:
        """Give the live work feed a moment to settle the request's actions.

        The engine's live follower may report the outcome of an action a
        moment after the request's own stream ended; the action is not ended
        until that report or the wait runs out, so the settled entry reaches
        the screen as it settles and not after the answer has ended.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        while (
            not self.stopped
            and self.pending_stream_actions()
            and time.monotonic() < deadline
        ):
            self.drain_work_feed()
            if not self.pending_stream_actions():
                break
            time.sleep(0.05)
        self.drain_work_feed()

    def finish_actions(self) -> None:
        """Mark the actions the request never finished, and say what happened.

        A request that ends without a final outcome leaves its started entries
        marked as started for ever otherwise: the entry keeps its place, states
        that it never completed, and the session explains what to do next.
        Actions the live feed reported keep their own outcome: they belong to
        the work reported beside the request, not to the request itself.
        """
        feed_items = list(self.feed_action_items.values()) + list(
            self.feed_action_by_key.values()
        )
        if self.composition.abandon_actions(feed_items):
            self.notice(_message("actions_unfinished", self.lang), masked=False)

    def on_finish(self, result: stream.Result) -> None:
        """Keep how the answer ended; the worker thread settles it."""
        self.result = result

    def settle(self, result: Optional[stream.Result]) -> str:
        """The state of one finished answer: done, failed or interrupted."""
        if result is None:
            return FAILED
        if result.interrupted:
            return INTERRUPTED
        if result.failed():
            self.show_failure(
                EngineError(result.error, result.returncode, result.fields)
            )
            self.proposal_failure()
            self.question_failure()
            return FAILED
        if not result.streamed:
            text = reply_text(result.payload or {}) or _message("no_reply", self.lang)
            self.composition.append_text(redact(text))
        return DONE

    def switch_project(self, key: str) -> None:
        payload = self.call("use", {"project": key})
        if payload is None:
            # The engine refused the project: the previous selection stays.
            return
        self.store.save_project(key)
        self.project = key
        # The choice the owner made is the project of this session from now on;
        # it is never written to a place, so the folders of a later session are
        # decided by those folders and not by this switch.
        self.origin = SELECTION
        self.folder_failure = None
        self.last_state = None
        self.state_journal = []
        self.work_entries = []
        self.project_work = []
        self.project_states = False
        self.daemon_listing = ""
        self.release_stage = None
        self.release_name = None
        self.release_marker = None
        self.release_counts = None
        self.activity_tasks = {}
        self.activity_stages = {}
        self.task_state_history = {}
        self.project_stages = {}
        self.abandon_feed_actions()
        self.feed_action_items = {}
        self.feed_action_by_key = {}
        self.feed_retries = {}
        self.feed_history_seen = set()
        self.feed_proposals_seen = set()
        self.feed_sequence = 0
        self.stream_action_ids = set()
        self.stream_action_items = {}
        self.stream_action_keys = {}
        self.stream_action_list = {}
        self.feed_action_list = {}
        self.release_row_stage_driven = False
        self.running_task = None
        self.work_outcome = None
        self.worked_task = None
        self.section = [""] * MAX_SECTION_ROWS
        self.block = [""] * BLOCK_ROWS
        self.composition.set_task_view(None)
        self.forget_daemon_messages()
        self.sync_work()
        if self.work_feed is not None:
            self.start_work_feed(restart=True)
        self.notice(self.project_line())

    def clear_project(self) -> None:
        """Return the session to no project, exactly as if none had been set.

        The session stops naming the project: every daemon message is shown
        unfiltered from now on, and nothing the owner sends afterwards is
        attributed to the project that was cleared.
        """
        self.project = None
        self.origin = NONE
        self.block = [""] * BLOCK_ROWS
        self.folder_failure = None
        self.last_state = None
        self.state_journal = []
        self.work_entries = []
        self.project_work = []
        self.project_states = False
        self.daemon_listing = ""
        self.release_stage = None
        self.release_name = None
        self.release_marker = None
        self.release_counts = None
        self.activity_tasks = {}
        self.activity_stages = {}
        self.task_state_history = {}
        self.project_stages = {}
        self.abandon_feed_actions()
        self.feed_action_items = {}
        self.feed_action_by_key = {}
        self.feed_retries = {}
        self.feed_history_seen = set()
        self.feed_proposals_seen = set()
        self.feed_sequence = 0
        self.stream_action_ids = set()
        self.stream_action_items = {}
        self.stream_action_keys = {}
        self.stream_action_list = {}
        self.feed_action_list = {}
        self.release_row_stage_driven = False
        self.running_task = None
        self.work_outcome = None
        self.worked_task = None
        self.section = [""] * MAX_SECTION_ROWS
        self.composition.set_task_view(None)
        self.forget_daemon_messages()
        self.sync_work()
        if self.work_feed is not None:
            self.start_work_feed(restart=True)
        self.notice(self.project_line())

    def forward_command(self, name: str) -> bool:
        """Forward one of the engine's own commands and show its own answer.

        The command travels to the engine exactly as the engine names it, and
        what the engine answers is shown as the answer to any other request of
        this session. The client carries out nothing of the command itself, so
        accepting it and typing it by hand reach the engine alike. The task
        list is shown as its structured view instead of the raw listing.
        """
        if name == "tasks":
            return self.open_task_list()
        if self.stopped or not self.confirm_engine():
            return False
        try:
            with self.engine_lock:
                payload = self.daemon.command(
                    commands.forward(name, self.project)
                )
        except EngineError as exc:
            self.show_failure(exc)
            return False
        text = reply_text(payload)
        if text:
            self.composition.append_text(redact(text))
        return True

    # -- help ------------------------------------------------------------

    def show_help(self) -> None:
        """Write the listing of the session's commands into its own output."""
        self.composition.add(Item(NOTICE, {"text": help_text(self.lang)}))

    # -- configuration state ---------------------------------------------

    def _insert_state_notice(self, item: Item) -> None:
        """Place a state notice in the dialog ahead of an answer being written."""
        blocks = self.composition.blocks
        block = Block("notice", items=[item], state=DONE)
        live = self.composition.live()
        if live is not None and live in blocks:
            blocks.insert(blocks.index(live), block)
        else:
            index = len(blocks)
            while index > 0 and getattr(blocks[index - 1], "waiting", False):
                index -= 1
            blocks.insert(index, block)
        self.composition.journal_touch()

    def show_unconfigured_state(self) -> None:
        """State that the engine is not configured, in the session's language."""
        text = unconfigured_notice_text(
            self.lang,
            self.configuration_missing,
            self.configuration_requirements,
        )
        if self.unconfigured_active:
            changed = False
            for item in self.state_notice_items:
                if item.data.get("text") != text:
                    item.data["text"] = text
                    changed = True
            if changed:
                self.composition.journal_touch()
            return
        item = Item(NOTICE, {"text": text})
        self._insert_state_notice(item)
        self.state_notice_items.append(item)
        self.unconfigured_active = True

    def hide_unconfigured_state(self) -> None:
        """Stop showing the unconfigured notice once the engine is configured."""
        if not self.unconfigured_active and not self.state_notice_items:
            return
        for item in self.state_notice_items:
            for block in self.composition.blocks:
                if item in block.items:
                    block.items.remove(item)
                    break
        self.state_notice_items.clear()
        self.unconfigured_active = False
        self.composition.journal_touch()

    def set_configuration_state(self, state: config.ConfigurationState) -> None:
        """Keep the state the running engine reported for itself."""
        self.configured = state.configured
        self.configuration_missing = tuple(state.missing)
        self.configuration_requirements = tuple(state.requirements)
        if state.configured:
            self.hide_unconfigured_state()
        else:
            self.show_unconfigured_state()

    def refresh_configuration(self, quiet: bool = False) -> Optional[bool]:
        """Read the configuration state from the running engine's own report.

        The engine's own report decides whether it is configured, which
        settings it still needs and its explanation for them; an engine that
        answers no such report is read through its settings listing, where its
        own report of the model key answers the same question. A failure leaves
        the state unknown and is never read as an unconfigured engine.
        """
        if self.stopped or not self.engine_ready:
            return None
        state: Optional[config.ConfigurationState] = None
        failure: Optional[EngineError] = None
        try:
            state = config.configuration_report(
                self.daemon_read(*config.state_request())
            )
        except EngineError as exc:
            failure = exc
        if state is None:
            try:
                listing = self.daemon_read(*config.request("list"))
            except EngineError as exc:
                failure = exc
            else:
                state = config.configuration_report_from_listing(listing)
                if state is not None:
                    failure = None
        if state is None:
            # The engine's answer carried no configuration state: the state is
            # unknown, never read as an unconfigured engine. Its own failure is
            # shown when it gave one, and the next input asks the engine again.
            self.configured = None
            self.configuration_missing = ()
            self.configuration_requirements = ()
            self.hide_unconfigured_state()
            if failure is not None and not quiet:
                self.show_failure(failure)
            return None
        self.set_configuration_state(state)
        return state.configured

    def unconfigured_explanation(self, intent: Dict[str, Any]) -> str:
        """Why one input is not carried out while the engine is unconfigured."""
        missing = self.configuration_missing
        requirements = self.configuration_requirements
        text = str(intent.get("text") or "")
        if intent.get("kind") == "command" or text.lstrip().startswith(slash.SLASH):
            return unconfigured_command_text(self.lang, missing, requirements)
        return unconfigured_free_text_text(self.lang, missing, requirements)

    def explain_unconfigured(
        self, intent: Dict[str, Any], owner_block: Optional[Block]
    ) -> str:
        """Answer one input the unconfigured engine cannot carry out.

        The message is discarded: it is discarded from the conversation the
        model receives later as well as from this request.
        """
        if owner_block is not None:
            setattr(owner_block, "discarded", True)
        self.composition.add(
            Item(NOTICE, {"text": self.unconfigured_explanation(intent)})
        )
        return DONE

    # -- configuration ---------------------------------------------------

    def config_answer(self, lines: Sequence[str]) -> None:
        """Write the engine's own answer to a configuration command.

        The answer is the client speaking about settings, not an agent reply:
        it is drawn exactly as worded, so the engine's mask of a secret is
        shown as the engine reported it.
        """
        text = "\n".join(line for line in lines if line is not None and line != "")
        if text:
            self.composition.add(Item(NOTICE, {"text": text}))

    def config_usage_error(self, command: Dict[str, Any]) -> str:
        """Say what is wrong with an unusable configuration command."""
        lang = self.lang
        usage = _message("config_usage", lang)
        problem = str(command.get("problem") or "")
        detail = str(command.get("detail") or "")
        if problem == "unknown_action":
            text = _message("config_error_unknown_action", lang) % (detail, usage)
        elif problem == "missing_key":
            text = _message("config_error_missing_key", lang) % (detail, usage)
        elif problem == "extra":
            text = _message("config_error_extra", lang) % (detail, usage)
        else:
            text = usage
        return "%s\n%s" % (text, _message("config_hint_list", lang))

    def config_labels(self) -> Dict[str, str]:
        """The language the configuration surface speaks to the owner in."""
        return config_labels_for(self.lang)

    def run_config(self, intent: Dict[str, Any]) -> bool:
        """Carry out one configuration command through the engine's operations."""
        command = intent.get("config")
        command = command if isinstance(command, dict) else {}
        action = str(command.get("action") or "")
        lang = self.lang
        labels = config_labels_for(lang)
        if action == "invalid":
            self.config_answer([self.config_usage_error(command)])
            return False
        if self.stopped or not self.confirm_engine():
            return False
        # What the running engine reports for itself is read here as well, so a
        # change made elsewhere is noticed by the next configuration command.
        self.refresh_configuration(quiet=True)
        try:
            if action == "panel":
                payload = self.daemon_read(*config.request("list"))
                self.open_config_panel(payload)
                return True
            if action == "list":
                payload = self.daemon_read(*config.request("list"))
                self.config_answer(config.list_lines(payload, labels))
                return True
            if action == "get":
                key = str(command.get("key") or "")
                payload = self.daemon_read(*config.request("get", key=key))
                lines = config.outcome_lines(payload, labels)
                if not lines:
                    lines = [labels["config_empty"]]
                self.config_answer(lines)
                return True
            if action == "set":
                return self.run_config_set(command, labels)
            if action == "unset":
                key = str(command.get("key") or "")
                payload = self.daemon_read(*config.request("unset", key=key))
                self.refresh_configuration(quiet=True)
                self.config_answer(config.outcome_lines(payload, labels))
                return True
        except EngineError as exc:
            self.config_answer(
                [config.refusal_text(exc, _message("config_hint_list", lang))]
            )
            return False
        return False

    def run_config_set(
        self, command: Dict[str, Any], labels: Dict[str, str]
    ) -> bool:
        """Set one setting through the engine, asking for a secret without echo."""
        lang = self.lang
        key = str(command.get("key") or "")
        value = command.get("value")
        supplied = value if isinstance(value, str) else None
        try:
            metadata = self.daemon_read(*config.request("get", key=key))
        except EngineError as exc:
            self.config_answer(
                [config.refusal_text(exc, _message("config_hint_list", lang))]
            )
            return False
        setting = config.one_setting(metadata) or {}
        secret = config.is_secret(setting)
        secret_value: Optional[str] = None
        try:
            if secret:
                # A secret value is never taken from visible typed text: it is
                # asked for without echo and never kept anywhere.
                secret_value = self.ask_secret(key)
                if secret_value is None:
                    self.config_answer(
                        [
                            _message("config_secret_cancelled_key", lang) % key,
                            _message("config_hint_list", lang),
                        ]
                    )
                    return False
                try:
                    result = self.daemon_read(
                        *config.request("set", key=key, value=secret_value)
                    )
                except EngineError as exc:
                    text = config.refusal_text(
                        exc, _message("config_hint_list", lang)
                    )
                    self.config_answer([config.scrub_text(text, secret_value)])
                    return False
            else:
                if supplied is None:
                    self.config_answer(
                        [
                            _message("config_missing_value", lang),
                            _message("config_hint_list", lang),
                        ]
                    )
                    return False
                try:
                    result = self.daemon_read(
                        *config.request("set", key=key, value=supplied)
                    )
                except EngineError as exc:
                    self.config_answer(
                        [config.refusal_text(exc, _message("config_hint_list", lang))]
                    )
                    return False
            self.refresh_configuration(quiet=True)
            lines = config.outcome_lines(result, labels)
            if secret_value:
                lines = [config.scrub_text(line, secret_value) for line in lines]
            self.config_answer(lines)
            return True
        finally:
            secret_value = None

    def open_config_panel(
        self,
        payload: Any,
        focus: Optional[str] = None,
        message: str = "",
        index: int = 0,
    ) -> None:
        """Open the grouped settings panel from the engine's current listing."""
        surface = self.build_config_surface(
            payload, focus=focus, message=message, index=index
        )
        self.composition.set_task_view(surface)
        self.paint()

    def build_config_surface(
        self,
        payload: Any,
        focus: Optional[str] = None,
        message: str = "",
        index: int = 0,
    ) -> Dict[str, Any]:
        """The panel's content: every setting grouped by the scope reported."""
        labels = self.config_labels()
        entries: List[Dict[str, Any]] = []
        for scope, group in config.grouped(config.settings_of(payload)):
            title = config.group_title(scope, labels)
            for setting in group:
                entries.append(
                    {
                        "key": str(setting.get("key") or ""),
                        "group": title,
                        "lines": config.setting_lines(setting, labels),
                        "secret": config.is_secret(setting),
                    }
                )
        chosen = max(0, min(len(entries) - 1, int(index or 0))) if entries else 0
        if focus is not None:
            for position, entry in enumerate(entries):
                if entry["key"] == focus:
                    chosen = position
                    break
        return {
            "mode": "config",
            "entries": entries,
            "index": chosen,
            "edit": None,
            "message": message,
        }

    def reload_config_panel(
        self, focus: Optional[str], message: str, index: int = 0
    ) -> None:
        """Read the engine's current settings again and show them in the panel."""
        lang = self.lang
        try:
            payload = self.daemon_read(*config.request("list"))
        except EngineError as exc:
            surface = self.composition.task_view
            if isinstance(surface, dict) and surface.get("mode") == "config":
                surface["edit"] = None
                surface["message"] = config.refusal_text(
                    exc, _message("config_hint_list", lang)
                )
                self.paint()
            return
        self.open_config_panel(payload, focus=focus, message=message, index=index)

    def config_panel_set(
        self,
        key: str,
        value: str,
        surface: Dict[str, Any],
        secret: bool = False,
    ) -> None:
        """Set one setting from the panel and show the engine's decision."""
        lang = self.lang
        labels = config_labels_for(lang)
        index = int(surface.get("index") or 0)
        try:
            payload = self.daemon_read(*config.request("set", key=key, value=value))
        except EngineError as exc:
            message = config.refusal_text(exc, _message("config_hint_list", lang))
            if secret:
                message = config.scrub_text(message, value)
            self.reload_config_panel(key, message, index)
            return
        self.refresh_configuration(quiet=True)
        lines = config.outcome_lines(payload, labels)
        if secret:
            lines = [config.scrub_text(line, value) for line in lines]
        self.reload_config_panel(key, "\n".join(lines), index)

    def config_panel_unset(self, key: str, surface: Dict[str, Any]) -> None:
        """Remove one setting's stored value from the panel."""
        lang = self.lang
        labels = config_labels_for(lang)
        index = int(surface.get("index") or 0)
        try:
            payload = self.daemon_read(*config.request("unset", key=key))
        except EngineError as exc:
            message = config.refusal_text(exc, _message("config_hint_list", lang))
            self.reload_config_panel(key, message, index)
            return
        self.refresh_configuration(quiet=True)
        lines = config.outcome_lines(payload, labels)
        self.reload_config_panel(key, "\n".join(lines), index)

    def handle_config_view_key(
        self, surface: Dict[str, Any], key: Key
    ) -> bool:
        """Act on one key while the settings panel is open."""
        name = key.name
        if name == "newline":
            name = "enter"
        lang = self.lang
        with self.input_lock:
            composed = not self.composer.empty()
        if surface.get("edit"):
            if name == "escape":
                with self.input_lock:
                    self.composer.clear()
                surface["edit"] = None
                surface["message"] = ""
                self.paint(echo=True)
                return True
            if name == "enter":
                key_name = str(surface.get("edit") or "")
                with self.input_lock:
                    value = self.composer.text()
                    self.composer.clear()
                surface["edit"] = None
                self.config_panel_set(key_name, value, surface)
                return True
            return False
        if name == "escape":
            self.close_task_view()
            return True
        if composed:
            return False
        entries = list(surface.get("entries") or [])
        if not entries:
            return False
        if name in (
            "up",
            "down",
            "page-up",
            "page-down",
            "home",
            "end",
            "dialog-top",
            "dialog-bottom",
        ):
            index = int(surface.get("index") or 0)
            page = max(1, self.terminal.size()[1] - 6)
            if name == "up":
                index -= 1
            elif name == "down":
                index += 1
            elif name == "page-up":
                index -= page
            elif name == "page-down":
                index += page
            elif name in ("home", "dialog-top"):
                index = 0
            else:
                index = len(entries) - 1
            surface["index"] = max(0, min(len(entries) - 1, index))
            surface["message"] = ""
            self.paint(echo=True)
            return True
        if name == "enter":
            index = max(0, min(len(entries) - 1, int(surface.get("index") or 0)))
            entry = entries[index]
            key_name = str(entry.get("key") or "")
            if entry.get("secret"):
                surface["message"] = (
                    _message("config_secret_ask", lang) % key_name
                )
                position = int(surface.get("index") or 0)

                def done(value: Optional[str]) -> None:
                    if value is None:
                        self.reload_config_panel(
                            key_name,
                            _message("config_secret_cancelled_key", self.lang)
                            % key_name,
                            position,
                        )
                    else:
                        self.config_panel_set(
                            key_name, value, surface, secret=True
                        )

                self.start_secret_prompt(key_name, done, notice=False)
                self.paint(echo=True)
            else:
                surface["edit"] = key_name
                surface["message"] = _message("config_editing", lang) % key_name
                self.paint(echo=True)
            return True
        if name == "char" and key.text == "r":
            index = max(0, min(len(entries) - 1, int(surface.get("index") or 0)))
            self.config_panel_unset(
                str(entries[index].get("key") or ""), surface
            )
            return True
        return False

    # -- secret entry ----------------------------------------------------

    def start_secret_prompt(
        self, key: str, done: Any, notice: bool = True
    ) -> None:
        """Ask for a secret value without echo; ``done`` receives it once."""
        lang = self.lang
        prompt = {
            "key": key,
            "lang": lang,
            "buffer": [],
            "done": done,
        }
        # Anything typed ahead waits nowhere: the input window belongs to the
        # hidden value alone while it is being asked for.
        with self.input_lock:
            self.composer.clear()
        with self.secret_lock:
            self.secret_prompt = prompt
        if notice:
            self.notice(_message("config_secret_ask", lang) % key, masked=False)
        else:
            self.paint()

    def handle_secret_key(self, name: str, text: str) -> None:
        """Take one key of the hidden value; no character is ever drawn."""
        with self.secret_lock:
            prompt = self.secret_prompt
            if prompt is None:
                return
            buffer = prompt.get("buffer")
            if not isinstance(buffer, list):
                buffer = []
                prompt["buffer"] = buffer
            if name == "char" and text:
                buffer.extend(text)
                return
            if name == "paste" and text:
                buffer.extend(text)
                return
            if name == "backspace":
                if buffer:
                    buffer.pop()
                return
            if name not in ("enter", "escape", "interrupt", "eof"):
                return
            value: Optional[str] = None
            if name == "enter":
                value = "".join(buffer)
            buffer.clear()
            self.secret_prompt = None
            done = prompt.get("done")
            prompt["done"] = None
        if callable(done):
            done(value)
        self.paint()

    def cancel_secret_prompt(self) -> None:
        """Drop a pending hidden value: nothing of it is kept or sent."""
        with self.secret_lock:
            prompt = self.secret_prompt
            self.secret_prompt = None
        if prompt is None:
            return
        buffer = prompt.get("buffer")
        if isinstance(buffer, list):
            buffer.clear()
        done = prompt.get("done")
        prompt["done"] = None
        if callable(done):
            done(None)

    def ask_secret(self, key: str) -> Optional[str]:
        """Wait for one secret value entered without echo on the input loop."""
        if self.stopped:
            return None
        result: Dict[str, Any] = {}
        event = threading.Event()

        def done(value: Optional[str]) -> None:
            result["value"] = value
            event.set()

        self.start_secret_prompt(key, done)
        while not event.wait(0.05):
            if self.stopped:
                self.cancel_secret_prompt()
                return None
        value = result.pop("value", None)
        return value if isinstance(value, str) else None

    def open_task_list(self) -> bool:
        """Open the structured task list of the current release.

        The list is read from the engine's own task listing, scoped to the
        session's project when one is set and to the current release the engine
        reports. It opens with no task detail expanded, so opening it again
        never brings back a detail the owner closed.
        """
        payload = self.call("tasks", {"project": self.project})
        if payload is None:
            return False
        release_source: Any = payload if release_marker(payload) is not None else None
        if release_source is None:
            release_source = self.call("status", {"project": self.project})
        marker = (
            release_marker(release_source)
            if isinstance(release_source, dict)
            else None
        )
        entries = task_entries(payload)
        if self.project:
            wanted = self.project.strip().lower()
            entries = [
                entry
                for entry in entries
                if not task_project_names(entry)
                or wanted in task_project_names(entry)
            ]
        scoped = tasks_of_current_release(entries, marker)
        shown = [task_view_entry(entry) for entry in scoped]
        empty: Optional[str] = None
        if not release_present(marker):
            shown = []
            empty = "task_no_release"
        elif not shown:
            empty = "task_list_empty"
        self.composition.set_task_view(
            {
                "mode": "list",
                "entries": shown,
                "index": 0,
                "empty": empty,
                "detail_scroll": 0,
            }
        )
        self.paint()
        return True

    def close_task_view(self) -> None:
        """Close the task list or detail view and draw the screen without it."""
        if self.composition.task_view is None:
            return
        self.composition.set_task_view(None)
        self.paint()

    def handle_task_view_key(self, key: Key) -> bool:
        """Act on one key while the task list, its detail or the settings panel is open."""
        surface = self.composition.task_view
        if not surface:
            return False
        if surface.get("mode") == "config":
            return self.handle_config_view_key(surface, key)
        name = key.name
        with self.input_lock:
            composed = not self.composer.empty()
        if name != "escape" and composed:
            # The message being composed owns the keyboard: its caret and
            # editing keys move through it and Enter sends it, while the task
            # view keeps its own keys whenever the input window holds no text.
            return False
        entries = list(surface.get("entries") or [])
        mode = str(surface.get("mode") or "list")
        if mode == "detail":
            if name == "escape":
                surface["mode"] = "list"
                surface["detail_scroll"] = 0
                self.paint(echo=True)
                return True
            if name in (
                "up",
                "down",
                "page-up",
                "page-down",
                "home",
                "end",
                "dialog-top",
                "dialog-bottom",
            ):
                stored = max(0, int(surface.get("detail_scroll") or 0))
                shown = max(0, int(surface.get("detail_view_scroll") or 0))
                page = max(1, self.terminal.size()[1] - 6)
                if name == "up":
                    scroll = shown - 1
                elif name == "down":
                    scroll = max(stored, shown) + 1
                elif name == "page-up":
                    scroll = shown - page
                elif name == "page-down":
                    scroll = max(stored, shown) + page
                elif name in ("home", "dialog-top"):
                    scroll = 0
                else:
                    scroll = 10 ** 9
                surface["detail_scroll"] = max(0, scroll)
                self.paint(echo=True)
                return True
            if name == "enter":
                return True
            return False
        if name == "escape":
            self.close_task_view()
            return True
        if entries and name in (
            "up",
            "down",
            "page-up",
            "page-down",
            "home",
            "end",
            "dialog-top",
            "dialog-bottom",
        ):
            index = int(surface.get("index") or 0)
            page = max(1, self.terminal.size()[1] - 6)
            if name == "up":
                index -= 1
            elif name == "down":
                index += 1
            elif name == "page-up":
                index -= page
            elif name == "page-down":
                index += page
            elif name in ("home", "dialog-top"):
                index = 0
            else:
                index = len(entries) - 1
            surface["index"] = max(0, min(len(entries) - 1, index))
            self.paint(echo=True)
            return True
        if name == "enter":
            if entries:
                surface["mode"] = "detail"
                surface["detail_scroll"] = 0
                self.paint(echo=True)
            return True
        return False

    # -- requests -------------------------------------------------------

    def start_worker(self) -> None:
        """Start the next accepted request when the engine is free."""
        with self.queue_lock:
            thread = self.worker_thread
            if (
                thread is not None
                and thread is not threading.current_thread()
                and thread.is_alive()
            ):
                # A request still running holds the next one back; the request
                # that just ended may hand it over from its own thread.
                return
            if not self.queued:
                return
            intent = self.queued.pop(0)
            # The request is running from this moment, even before its thread
            # has begun, so no observer mistakes the session for idle.
            self.active = True
            self.begin_indicator()
            self.worker_thread = threading.Thread(
                target=self.work, args=(intent,), daemon=True
            )
            self.worker_thread.start()

    def work(self, intent: Dict[str, Any]) -> None:
        """Run one accepted request to its end, keeping the screen live.

        The request holds the state it reads and changes while it runs, so a
        read made beside the input never reports a state this request is about
        to change.
        """
        try:
            with self.state_lock:
                self._work(intent)
        except BaseException:
            # A request that ended inside itself never reached its own end: it
            # is no longer the running work, so the session never stays marked
            # as working on a request that is over, and leaving it is never
            # held open by it.
            self.active = False
            self.clear_indicator()
            raise

    def _work(self, intent: Dict[str, Any]) -> None:
        """Carry one accepted request out to its end."""
        self._use_language(str(intent.get("lang") or self.lang))
        self.active = True
        self.begin_indicator()
        self.stream_action_ids = set()
        self.stream_action_items = {}
        self.stream_action_keys = {}
        self.stream_action_list = {}
        self.feed_action_list = {}
        self.forget_proposal()
        # A question still waiting for the owner keeps its place while the next
        # request starts: the owner may be answering it as that request is sent,
        # and it is never dropped without a decision.
        # The work starting now replaces what the previous one settled on.
        self.running_task = None
        self.work_outcome = None
        self.worked_task = None
        self.show_section()
        kind = str(intent.get("kind") or "")
        configuration: Optional[bool] = None
        if kind in ("say", "command"):
            configuration = self.refresh_configuration(quiet=True)
        owner_block = intent.get("owner_block")
        if owner_block is not None and owner_block in self.composition.blocks:
            # The turns of the conversation that came before this message, the
            # restored ones included: the agent reads them with the message.
            # Messages still waiting their turn come after this one and are
            # never carried as its earlier turns.
            earlier = list(
                self.composition.blocks[: self.composition.blocks.index(owner_block)]
            )
            owner_block.waiting = False
        else:
            earlier = [
                block
                for block in self.composition.blocks
                if not getattr(block, "waiting", False)
            ]
            owner = str(intent.get("owner") or "")
            if owner:
                owner_block = self.composition.add_owner(redact(owner))
                intent["owner_block"] = owner_block
        self.composition.add_answer(LIVE)
        self.sync_work()
        self.paint()
        state = DONE
        try:
            if kind == "say":
                if configuration is False:
                    state = self.explain_unconfigured(intent, owner_block)
                else:
                    request, left_out = self.composed(
                        earlier, str(intent.get("text") or "")
                    )
                    if left_out:
                        self.note_left_out(left_out)
                    state = self.settle(self.answer(request))
            elif kind == "command":
                if configuration is False:
                    state = self.explain_unconfigured(intent, owner_block)
                elif not self.forward_command(str(intent.get("name") or "")):
                    state = FAILED
            elif kind == "config":
                if not self.run_config(intent):
                    state = FAILED
            elif kind == "help":
                self.show_help()
        except EngineError as exc:
            # The intent itself was refused; the session stays usable.
            self.show_failure(exc)
            state = FAILED
        self.finish_actions()
        self.composition.finish(state)
        self.keep()
        self.clear_indicator()
        self.active = False
        self.forget_proposal()
        # A question the owner never answered keeps its place and keeps waiting;
        # one that was answered is already gone from the surface.
        self.settle_questions()
        self.worker = None
        # The section settles on the outcome the work actually reached; work
        # that ended successfully leaves the state it produced, which the read
        # below shows.
        self.settle_section(state)
        if kind != "help":
            # The state the request produced is read now, after the answer
            # ended: a change made elsewhere appears with this request and not
            # before it. The help command asks nothing of the engine, so it
            # never reads its state either.
            self.refresh()
        self.sync_work()
        self.paint()
        # The request hands the next one over from its own thread, and only
        # then stops counting as the running work: the terminal is never drawn
        # on by a request the session already took for idle.
        self.start_worker()
        with self.queue_lock:
            if self.worker_thread is threading.current_thread():
                self.worker_thread = None

    def handle(self, text: str) -> str:
        """Carry out one sentence; ``leave`` ends the session."""
        return self.accept(text)

    # -- lifecycle ------------------------------------------------------

    def run(self) -> int:
        """Open the interactive session and keep it open until the owner leaves."""
        self.terminal.enter()
        # The project of the session is decided before the first screen is
        # drawn, so the header, the working-state section and the task list
        # speak about it from the session's first moment and no command has to
        # be issued first.
        self.resolve_active_project()
        if self.startup_failure:
            # An engine that is missing, too old, refusing, slow or unreadable
            # does not close the session: what happened and what to do next is
            # stated, and the next message is accepted as usual.
            self.notice(redact(self.startup_failure), state=FAILED)
            self.startup_failure = None
        if self.engine_ready:
            # The engine's own report decides whether the session opens on an
            # unconfigured engine.
            self.refresh_configuration()
        if self.folder_failure:
            # The project is undetermined; the cause is stated so the owner can
            # set a project instead of reading the state as no project being set.
            self.notice(
                _message("project_folder_unreadable", self.lang) % self.folder_failure
            )
        # The first screen carries the project the session is on, which was
        # decided above, so the input line is drawn in the place it belongs to.
        self.paint()
        # One runtime works the queue: make sure a daemon is there for the
        # work this session will ask for. The engine holds the single lock,
        # so a daemon that is already running is left alone. An engine that
        # failed its confirmation is asked nothing at all, exactly as its
        # state is not read while it is unconfirmed.
        if self.engine_ready:
            if not getattr(self.daemon, "is_remote", False):
                self.engine.ensure_daemon()
            self.start_work_feed()
        self.start_feed_worker()
        if not self.terminal.is_tty():
            self._log_write(PROMPT)
        # The one read that opens the session happens beside the input and is
        # shown when it arrives.
        self.read_state_beside_input()
        last_size = self.terminal.size()
        try:
            while not self.leave_requested and not self.stopped:
                keys = self.read_keys()
                if keys:
                    for key in keys:
                        self.dispatch(key)
                    continue
                if self.terminal.eof:
                    break
                size = self.terminal.size()
                if size != last_size:
                    # The window changed size: the text being edited is drawn
                    # again at the width it now has, and the terminal rewraps
                    # what it was already given. Nothing is written twice.
                    last_size = size
                    self.paint()
                # Nothing was typed: read what the engine reports with no
                # request of the owner's own, so a question and a daemon
                # message reach the screen as they arrive. The live work feed
                # is applied on its own thread, so the owner's keys are never
                # held back.
                self.read_reported_beside_input()
        except KeyboardInterrupt:  # pragma: no cover - interactive convenience
            pass
        finally:
            try:
                self.stop_feed_worker()
                self.join_state_reader()
                if self.leave_requested:
                    # Leaving ends the session at once: nothing further is sent.
                    with self.queue_lock:
                        self.queued.clear()
                # A message already accepted is answered before the input closes,
                # and a decision the session can no longer take leaves nothing
                # applied. An owner who leaves the session is not kept waiting
                # for work that cannot be stopped: the terminal is given back
                # after the leaving grace, however long a command of the engine's
                # own still runs.
                self.end_requests(LEAVING_GRACE if self.leave_requested else 60.0)
                self.stopped = True
                runner = self.worker
                if runner is not None and runner.running():
                    runner.interrupt()
                self.paint()
            finally:
                # The keyboard is always given back, however the session ended.
                self.terminal.leave()
                if not self.terminal.is_tty():
                    # A terminal keeps what the session showed, so the parting
                    # line belongs to a captured stream, which has no screen.
                    self._log_write(_message("left", self.lang) + "\n")
        return 0


def confirmed_engine(
    engine: Engine,
) -> Tuple[Optional[str], Optional[str]]:
    """Confirm the engine and report the version it named and any failure.

    The version is the one the running engine reported for itself. An engine
    that reported a readable version is still named by it when the client
    refuses that version; an engine that reported none that can be read leaves
    the version unknown. The failure is what the session states, if any.
    """
    try:
        return compat.confirm(engine), None
    except EngineError as exc:
        return exc.version, exc.message


def engine_version_for_identity(engine: Engine) -> Optional[str]:
    """The engine version the startup identity shows on a remote target.

    The engine's own version report is read once and never decides whether the
    remote target is used: an engine that is missing, older or unable to report
    a readable version leaves the identity stating the version as unavailable.
    """
    try:
        payload = engine.run(("version",))
    except EngineError:
        return None
    found = compat.reported_version(payload)
    if found is None or compat.version_key(found) is None:
        return None
    return found


def run(
    engine: Optional[Engine] = None,
    store: Optional[Session] = None,
    out: Optional[TextIO] = None,
    inp: Optional[TextIO] = None,
    remote_address: Optional[str] = None,
    token: Optional[str] = None,
) -> int:
    """Open the interactive session and keep it open until the owner leaves."""
    engine = engine if engine is not None else default_engine()
    settings = remote.resolve(remote_address, token)
    if settings.remote:
        daemon = Daemon(engine, settings.address, settings.token)
        session = InteractiveSession(
            engine,
            store if store is not None else Session(),
            out if out is not None else sys.stdout,
            inp if inp is not None else sys.stdin,
            daemon=daemon,
        )
        if settings.error is None:
            # A remote target is decided by its own daemon, never by the local
            # engine version; the engine's report only feeds the identity block.
            session.engine_version = engine_version_for_identity(engine)
            try:
                session.daemon.connect()
            except EngineError as exc:
                session.engine_ready = False
                session.startup_failure = exc.message
            else:
                session.engine_ready = True
        return session.run()
    session = InteractiveSession(
        engine,
        store if store is not None else Session(),
        out if out is not None else sys.stdout,
        inp if inp is not None else sys.stdin,
    )
    # The same confirmation a one-shot command performs. Unlike a one-shot
    # command, the session stays open: it states the failure and keeps taking
    # input, and the next request retries the confirmation. The version the
    # engine reported opens the session as part of its identity.
    session.engine_version, failure = confirmed_engine(engine)
    if failure is not None:
        session.engine_ready = False
        session.startup_failure = failure
    return session.run()
