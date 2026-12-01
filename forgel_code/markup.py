"""Render an agent's marked-up reply as styled terminal lines.

The reply is the agent's own text and is shown as it produced it: headings,
ordered and unordered lists, emphasis, inline code spans, fenced code blocks
with their language label, tables and blockquotes each get a form of their own
instead of plain characters. Rendering is a function of the text alone, so a
reply that is still arriving renders again on every step: an unfinished fence,
table or emphasis run keeps its text and completes when the rest arrives.
"""

from __future__ import annotations

import difflib
from typing import List, Optional, Sequence, Tuple

Run = Tuple[str, Tuple[str, ...]]

STYLE_CODES = {
    "bold": "\x1b[1m",
    "dim": "\x1b[2m",
    "italic": "\x1b[3m",
    "underline": "\x1b[4m",
    "reverse": "\x1b[7m",
    "added": "\x1b[32m",
    "removed": "\x1b[31m",
    "meta": "\x1b[36m",
    "heading": "\x1b[1m\x1b[4m",
    "subheading": "\x1b[1m",
    "inline_code": "\x1b[7m",
    "quote": "\x1b[2m\x1b[3m",
    "code": "\x1b[2m",
    "table": "\x1b[2m",
    "label": "\x1b[1m\x1b[36m",
}

RESET = "\x1b[0m"

# The markers that open a fenced code block.
FENCES = ("```", "~~~")

TABLE_BORDER = "│"
QUOTE_BORDER = "│"

# Inline markup: opener, closer and the style of the marked text. The longer
# markers come first so ``**`` wins over ``*``.
INLINE_MARKERS = (
    ("**", "**", ("bold",)),
    ("__", "__", ("bold",)),
    ("~~", "~~", ("dim",)),
    ("`", "`", ("inline_code",)),
    ("*", "*", ("italic",)),
    ("_", "_", ("italic",)),
)

# A code block never renders narrower than this, whatever the screen width.
MIN_CODE_WIDTH = 8

# A table column never gets narrower than this before it wraps its text.
MIN_COLUMN = 3


def stylise(runs: Sequence[Run], styled: bool = True) -> str:
    """The terminal text of a run sequence."""
    if not styled:
        return "".join(text for text, _styles in runs)
    out: List[str] = []
    for text, styles in runs:
        codes = "".join(STYLE_CODES.get(name, "") for name in styles)
        out.append(codes + text + RESET if codes else text)
    return "".join(out)


def width_of(runs: Sequence[Run]) -> int:
    """The visible width of a run sequence, styles left out."""
    return sum(len(text) for text, _styles in runs)


def inline(text: str, extra: Tuple[str, ...] = ()) -> List[Run]:
    """Split one line of text into runs of plain and emphasised characters.

    A marker without its closing twin stays as the characters it is written
    with, so a half-arrived emphasis never loses what the agent sent.
    """
    runs: List[Run] = []
    plain: List[str] = []
    position = 0
    while position < len(text):
        found: Optional[Tuple[str, str, Tuple[str, ...], int]] = None
        for opener, closer, styles in INLINE_MARKERS:
            if not text.startswith(opener, position):
                continue
            end = text.find(closer, position + len(opener))
            if end <= position + len(opener):
                continue
            if "_" in opener:
                # An underscore inside a word marks an identifier, never
                # emphasis: ``unknown_project`` keeps both of its underscores.
                before = text[position - 1] if position else " "
                after = text[end + len(closer):end + len(closer) + 1] or " "
                if before.isalnum() or after.isalnum():
                    continue
            found = (opener, closer, styles, end)
            break
        if found is None:
            plain.append(text[position])
            position += 1
            continue
        opener, closer, styles, end = found
        if plain:
            runs.append(("".join(plain), extra))
            plain = []
        runs.append((text[position + len(opener):end], tuple(extra) + styles))
        position = end + len(closer)
    if plain:
        runs.append(("".join(plain), extra))
    return runs


def _tokens(runs: Sequence[Run]) -> List[Tuple[str, List[Run]]]:
    """The runs as alternating words and whitespace, styles kept."""
    tokens: List[Tuple[str, List[Run]]] = []
    for text, styles in runs:
        current = ""
        kind = ""
        for character in text:
            character_kind = "space" if character in (" ", "\t") else "word"
            if kind and character_kind != kind:
                _append_token(tokens, kind, [(current, styles)])
                current = ""
            current += character
            kind = character_kind
        if current:
            _append_token(tokens, kind, [(current, styles)])
    return tokens


def _append_token(
    tokens: List[Tuple[str, List[Run]]], kind: str, runs: List[Run]
) -> None:
    if tokens and tokens[-1][0] == kind:
        tokens[-1][1].extend(runs)
    else:
        tokens.append((kind, list(runs)))


def wrap(runs: Sequence[Run], width: int) -> List[List[Run]]:
    """Break runs into lines of at most ``width`` visible characters."""
    limit = max(1, width)
    lines: List[List[Run]] = [[]]
    used = 0
    for kind, piece in _tokens(runs):
        size = width_of(piece)
        if kind == "space":
            # Whitespace never starts a wrapped line and never exceeds it.
            if used == 0 or used + size > limit:
                continue
            lines[-1].extend(piece)
            used += size
            continue
        if used and used + size > limit:
            lines.append([])
            used = 0
        if size > limit:
            # A word longer than the line is split; nothing is dropped.
            for text, styles in piece:
                offset = 0
                while offset < len(text):
                    take = text[offset:offset + limit - used]
                    lines[-1].append((take, styles))
                    used += len(take)
                    offset += len(take)
                    if offset < len(text):
                        lines.append([])
                        used = 0
            continue
        lines[-1].extend(piece)
        used += size
    return [_trim(line) for line in lines]


def _trim(line: List[Run]) -> List[Run]:
    """A line without the whitespace that ends it, never empty."""
    trimmed = list(line)
    while trimmed:
        text, styles = trimmed[-1]
        stripped = text.rstrip(" \t")
        if stripped:
            trimmed[-1] = (stripped, styles)
            break
        trimmed.pop()
    return trimmed or [("", ())]


# -- blocks -------------------------------------------------------------


def _fence(line: str) -> Optional[str]:
    stripped = line.strip()
    for marker in FENCES:
        if stripped.startswith(marker):
            return marker
    return None


def _fence_label(line: str, marker: str) -> str:
    return line.strip()[len(marker):].strip()


def _heading(line: str) -> Optional[Tuple[int, str]]:
    stripped = line.strip()
    if not stripped.startswith("#"):
        return None
    level = len(stripped) - len(stripped.lstrip("#"))
    if level > 6 or len(stripped) == level or stripped[level] != " ":
        return None
    return level, stripped[level:].strip()


def _list_item(line: str) -> Optional[Tuple[int, str, str]]:
    stripped = line.lstrip(" ")
    indent = len(line) - len(stripped)
    if stripped[:2] in ("- ", "* ", "+ "):
        return indent // 2, "•", stripped[2:]
    digits = 0
    while digits < len(stripped) and stripped[digits].isdigit():
        digits += 1
    if (
        digits
        and stripped[digits:digits + 1] in (".", ")")
        and stripped[digits + 1:digits + 2] == " "
    ):
        return indent // 2, stripped[:digits + 1], stripped[digits + 2:]
    return None


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    if "-" not in stripped or "|" not in stripped:
        return False
    body = stripped.strip("|").strip()
    if not body:
        return False
    for cell in body.split("|"):
        cell = cell.strip()
        if not cell or set(cell) - set("-: "):
            return False
    return True


def _cells(line: str) -> List[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _prefix(text: str, styles: Tuple[str, ...], styled: bool) -> str:
    return stylise([(text, styles)], styled)


def _render_code(
    body: Sequence[str],
    label: str,
    width: int,
    styled: bool,
    indent: int = 0,
) -> List[str]:
    """A fenced block: its language label, its text and its frame."""
    pad = " " * indent
    room = max(MIN_CODE_WIDTH, width - indent - 2)
    out = [_prefix(pad + "┌─" + (" " + label if label else ""), ("label",), styled)]
    for line in body:
        expanded = line.replace("\t", "    ")
        if not expanded:
            out.append(_prefix(pad + "│", ("code",), styled))
            continue
        for offset in range(0, len(expanded), room):
            out.append(
                _prefix(pad + "│ ", ("code",), styled)
                + expanded[offset:offset + room]
            )
    out.append(_prefix(pad + "└─", ("code",), styled))
    return out


def _render_table(
    header: Sequence[str], rows: Sequence[Sequence[str]], width: int, styled: bool
) -> List[str]:
    columns = max([len(header)] + [len(row) for row in rows])
    every = [list(header)] + [list(row) for row in rows]
    sizes = [
        max(1, max(len(row[column]) if column < len(row) else 0 for row in every))
        for column in range(columns)
    ]
    # The table fits the screen: a wide column becomes narrower and wraps its
    # text instead of pushing the other columns out of sight.
    budget = max(columns * MIN_COLUMN, width - (columns + 1) * 3)
    while sum(sizes) > budget:
        widest = sizes.index(max(sizes))
        if sizes[widest] <= MIN_COLUMN:
            break
        sizes[widest] -= 1

    def border(left: str, middle: str, right: str) -> str:
        return _prefix(
            left + middle.join("─" * (size + 2) for size in sizes) + right,
            ("table",),
            styled,
        )

    def row_lines(row: Sequence[str]) -> List[str]:
        chunks: List[List[str]] = []
        for column, size in enumerate(sizes):
            text = row[column] if column < len(row) else ""
            wrapped = wrap(inline(text), size)
            chunks.append([stylise(chunk, styled) for chunk in wrapped])
        height = max(len(chunk) for chunk in chunks)
        rendered = []
        for line_index in range(height):
            parts = []
            for column, size in enumerate(sizes):
                piece = (
                    chunks[column][line_index]
                    if line_index < len(chunks[column])
                    else ""
                )
                parts.append(" " + piece + " " * max(0, size - len(visible(piece))) + " ")
            edge = _prefix(TABLE_BORDER, ("table",), styled)
            rendered.append(edge + edge.join(parts) + edge)
        return rendered

    out = [border("┌", "┬", "┐")]
    out.extend(row_lines(header))
    out.append(border("├", "┼", "┤"))
    for row in rows:
        out.extend(row_lines(row))
    out.append(border("└", "┴", "┘"))
    return out


def visible(styled_text: str) -> str:
    """The visible text of a rendered line, its style codes left out."""
    out: List[str] = []
    index = 0
    while index < len(styled_text):
        if styled_text[index] == "\x1b":
            end = styled_text.find("m", index)
            if end < 0:
                break
            index = end + 1
            continue
        out.append(styled_text[index])
        index += 1
    return "".join(out)


def _render_heading(level: int, title: str, width: int, styled: bool) -> List[str]:
    marks = _prefix("#" * level + " ", ("dim",), styled)
    styles = ("heading",) if level == 1 else ("subheading",)
    chunks = wrap(inline(title, styles), max(MIN_CODE_WIDTH, width - level - 1))
    return [marks + stylise(chunk, styled) for chunk in chunks]


def _render_list(
    indent: int, marker: str, content: str, width: int, styled: bool
) -> List[str]:
    pad = " " * (indent * 2)
    room = max(MIN_CODE_WIDTH, width - indent * 2 - 2)
    chunks = wrap(inline(content), room) if content else [[("", ())]]
    out = [pad + _prefix(marker + " ", ("bold",), styled) + stylise(chunks[0], styled)]
    for chunk in chunks[1:]:
        out.append(pad + "  " + stylise(chunk, styled))
    return out


def _render_quote(line: str, width: int, styled: bool) -> List[str]:
    stripped = line.lstrip()
    indent = len(line) - len(stripped)
    content = stripped[1:]
    if content.startswith(" "):
        content = content[1:]
    room = max(MIN_CODE_WIDTH, width - indent - 2)
    border = _prefix(QUOTE_BORDER + " ", ("quote",), styled)
    return [
        " " * indent + border + stylise(chunk, styled)
        for chunk in wrap(inline(content), room)
    ]


def _render_paragraph(line: str, width: int, styled: bool, indent: int = 0) -> List[str]:
    pad = " " * indent
    return [
        pad + stylise(chunk, styled)
        for chunk in wrap(inline(line), max(MIN_CODE_WIDTH, width - indent))
    ]


def render(text: str, width: int = 80, styled: bool = True) -> List[str]:
    """Render a marked-up reply as terminal lines."""
    lines = text.split("\n")
    out: List[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        marker = _fence(line)
        if marker is not None:
            label = _fence_label(line, marker)
            body: List[str] = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith(marker):
                body.append(lines[index])
                index += 1
            index += 1  # the closing fence, when it has arrived
            out.extend(_render_code(body, label, width, styled))
            continue
        heading = _heading(line)
        if heading is not None:
            out.extend(_render_heading(heading[0], heading[1], width, styled))
            index += 1
            continue
        if (
            "|" in line
            and index + 1 < len(lines)
            and _is_table_separator(lines[index + 1])
        ):
            header = _cells(line)
            rows: List[List[str]] = []
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_cells(lines[index]))
                index += 1
            out.extend(_render_table(header, rows, width, styled))
            continue
        if line.lstrip().startswith(">"):
            out.extend(_render_quote(line, width, styled))
            index += 1
            continue
        item = _list_item(line)
        if item is not None:
            out.extend(_render_list(item[0], item[1], item[2], width, styled))
            index += 1
            continue
        if not line.strip():
            out.append("")
            index += 1
            continue
        out.extend(_render_paragraph(line, width, styled))
        index += 1
    while out and out[-1] == "":
        out.pop()
    return out


DIFF_HEADERS = ("+++", "---", "@@", "diff ", "index ")


def render_diff(
    diff: str, width: int = 80, styled: bool = True, path: str = ""
) -> List[str]:
    """Render a change as a diff: added, removed and unchanged context."""
    out: List[str] = []
    if path:
        out.append(_prefix(path, ("label",), styled))
    for line in diff.split("\n"):
        if line.startswith(DIFF_HEADERS) or line.startswith("\\"):
            out.append(_prefix(line, ("meta",), styled))
        elif line.startswith("+"):
            out.append(_prefix(line, ("added",), styled))
        elif line.startswith("-"):
            out.append(_prefix(line, ("removed",), styled))
        else:
            out.append(_prefix(line, ("dim",), styled))
    return out


def diff_between(before: str, after: str, path: str = "") -> str:
    """The unified diff of two texts the engine reported for one file."""
    return "\n".join(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=path or "before",
            tofile=path or "after",
            lineterm="",
        )
    )
