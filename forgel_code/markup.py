"""The plain-text markup an agent writes in a reply, read as its constructs.

An agent answers in the plain-text markup people write in documents: headings,
lists, emphasis, inline code, quotes, rules, tables and fenced code. Inside a
terminal the owner reads the same answer as structure, so a reply is read here
into blocks and spans, and its fenced code into the tokens that tell a keyword,
a string, a comment and a number apart.

Nothing is rewritten and nothing is thrown away: every block keeps the source it
was read from, and a construct that is malformed, unsupported or unknown stays
the text it was written as, so the drawing side can always fall back to it.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

# How a reply is presented.
RAW = "raw"  # as it was written
MARKUP = "markup"  # read as structure, its structure carried by characters
COLOUR = "colour"  # read as structure, carried by characters and terminal styling

# The kinds of inline content of a line.
TEXT = "text"
STRONG = "strong"
EM = "em"
CODE = "code"
LINK = "link"

# The kinds of a block of a reply.
PARAGRAPH = "paragraph"
HEADING = "heading"
LIST = "list"
QUOTE = "quote"
RULE = "rule"
TABLE = "table"
FENCE = "fence"
DIFF = "diff"  # a file change, shown as the diff it is written as

# The markers a change writes at the start of a line: the line it adds, the
# line it removes and the line it keeps as context for the two.
ADDED = "+"
REMOVED = "-"
CONTEXT = " "

# The languages under which a fenced block declares itself a file change.
CHANGE_LANGUAGES = frozenset(
    ("diff", "patch", "udiff", "gitdiff", "git-diff", "file-change")
)

# What a change opens with, so a block that does not declare itself one is
# still read as a change and ordinary prose or code is never turned into one.
_GIT_HEADER = "diff --git "
_OLD_HEADER = "--- "
_NEW_HEADER = "+++ "
_HUNK = "@@"

# The kinds of a token of fenced code.
PLAIN = "plain"
KEYWORD = "keyword"
STRING = "string"
COMMENT = "comment"
NUMBER = "number"

# The characters a backslash takes the meaning away from.
_ESCAPABLE = set("\\`*_{}[]()#+-.!|>~")

# How deep a construct is followed before the rest is kept as text: a reply
# that nests quotes or lists without end must still be drawn.
MAX_DEPTH = 6


class Span:
    """One run of a line with one meaning: text, emphasis, code or a link."""

    def __init__(self, kind: str, text: str, target: str = "") -> None:
        self.kind = kind
        self.text = text
        # The target of a link, kept beside the text the reader sees.
        self.target = target


class ListItem:
    """One entry of a list: how deep it sits, its number or bullet, its text."""

    def __init__(
        self,
        depth: int,
        ordered: bool,
        number: int,
        lines: Sequence[Sequence[Span]] = (),
    ) -> None:
        self.depth = depth
        self.ordered = ordered
        self.number = number
        # The entry's own lines, the first of which carries the marker.
        self.lines: List[List[Span]] = [list(line) for line in lines]


class Block:
    """One construct of a reply, with what it was read from."""

    def __init__(
        self,
        kind: str,
        *,
        level: int = 0,
        lines: Optional[Sequence[Sequence[Span]]] = None,
        spans: Optional[Sequence[Span]] = None,
        items: Optional[Sequence[ListItem]] = None,
        code: Optional[Sequence[str]] = None,
        language: str = "",
        closed: bool = True,
        blocks: Optional[Sequence["Block"]] = None,
        header: Optional[Sequence[Sequence[Span]]] = None,
        align: Optional[Sequence[str]] = None,
        rows: Optional[Sequence[Sequence[Sequence[Span]]]] = None,
        files: Optional[Sequence[str]] = None,
        change: Optional[Sequence[Tuple[str, str]]] = None,
    ) -> None:
        self.kind = kind
        # The lines of the parsed text this block was read from, its first
        # line and the line after its last one, so a block of a reply that
        # only grows can be parsed again from where it starts.
        self.start = 0
        self.end = 0
        # A paragraph's own lines and a heading's one line.
        self.lines: List[List[Span]] = [list(line) for line in (lines or ())]
        self.level = level
        self.spans: List[Span] = list(spans or ())
        # A list's entries, a quote's inner blocks.
        self.items: List[ListItem] = list(items or ())
        self.blocks: List[Block] = list(blocks or ())
        # A fenced block: its code, the language it declares, and whether its
        # closing fence has arrived yet.
        self.code: List[str] = list(code or ())
        self.language = language
        self.closed = closed
        # A table: its header cells, each column's alignment and its rows.
        self.header: List[List[Span]] = [list(cell) for cell in (header or ())]
        self.align: List[str] = list(align or ())
        self.rows: List[List[List[Span]]] = [
            [list(cell) for cell in row] for row in (rows or ())
        ]
        # A change: the files it touches and its own lines, each with the
        # marker it was written with, in the order it wrote them.
        self.files: List[str] = list(files or ())
        self.change: List[Tuple[str, str]] = [
            (str(marker), str(text)) for marker, text in (change or ())
        ]


# -- reading a reply ----------------------------------------------------

_FENCE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})[ \t]*(?P<language>[^`\s]*)")
_FENCE_END = re.compile(r"^ {0,3}(?P<fence>`+|~+)[ \t]*$")
_HEADING = re.compile(
    r"^ {0,3}(?P<hashes>#{1,6})[ \t]+(?P<text>.*?)(?:[ \t]+#+)?[ \t]*$"
)
_RULE = re.compile(r"^ {0,3}(?P<char>[-*_])(?:[ \t]*(?P=char)){2,}[ \t]*$")
_QUOTE = re.compile(r"^ {0,3}>[ \t]?(?P<text>.*)$")
_ORDERED = re.compile(r"^(?P<indent>[ \t]*)(?P<number>\d{1,9})[.)][ \t]+(?P<text>.*)$")
_UNORDERED = re.compile(r"^(?P<indent>[ \t]*)[-*+][ \t]+(?P<text>.*)$")
_DELIMITER = re.compile(r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")


def parse(text: str) -> List[Block]:
    """The reply ``text`` as the blocks it is written as, in order."""
    return _blocks(text.split("\n"), 0)


def _blocks(lines: Sequence[str], depth: int) -> List[Block]:
    blocks: List[Block] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        start = index
        fence = _FENCE.match(line)
        if fence is not None:
            block, index = _fence(lines, index, fence)
        elif _opens_change(lines, index):
            block, index = _change_block(lines, index)
        elif _HEADING.match(line) is not None:
            heading = _HEADING.match(line)
            block = Block(
                HEADING,
                level=len(heading.group("hashes")),
                spans=inline(heading.group("text")),
            )
            index += 1
        elif _RULE.match(line) is not None:
            block = Block(RULE)
            index += 1
        elif _QUOTE.match(line) is not None:
            block, index = _quote(lines, index, depth)
        elif _is_table(lines, index):
            block, index = _table(lines, index)
        elif _ORDERED.match(line) is not None or _UNORDERED.match(line) is not None:
            block, index = _list(lines, index)
        else:
            block, index = _paragraph(lines, index)
        block.start = start
        block.end = index
        blocks.append(block)
    return blocks


def paragraph_break(
    lines: Sequence[str], start: int, index: int
) -> Optional[int]:
    """Where the paragraph that opened at ``start`` stops before line ``index``.

    A paragraph that only grows keeps its rows: each line after its first
    either continues it or opens a construct of its own. Two lines together
    can turn the opening line into a table or a file change instead, so the
    block has to be read again from its start rather than past it. ``None``
    says the line continues the paragraph; otherwise the line the block is
    parsed again from is returned.
    """
    if _starts_block(lines, index):
        return index
    if index > start and (
        _opens_change(lines, index - 1) or _is_table(lines, index - 1)
    ):
        return max(start, index - 1)
    return None


def _starts_block(lines: Sequence[str], index: int) -> bool:
    """Whether the line at ``index`` opens a construct of its own, not prose."""
    line = lines[index]
    if not line.strip():
        return True
    if _opens_change(lines, index):
        return True
    return any(
        pattern.match(line) is not None
        for pattern in (_FENCE, _HEADING, _RULE, _QUOTE, _ORDERED, _UNORDERED)
    )


def _paragraph(lines: Sequence[str], index: int) -> Tuple[Block, int]:
    """The lines of running text that follow, one line of the reply each.

    A paragraph keeps the line breaks it was written with: the reader sees the
    text in the order it was written, and no line is joined into another.
    """
    kept: List[List[Span]] = []
    while index < len(lines) and not _starts_block(lines, index):
        kept.append(inline(lines[index]))
        index += 1
    return Block(PARAGRAPH, lines=kept), index


def _fence(lines: Sequence[str], index: int, match: "re.Match[str]") -> Tuple[Block, int]:
    """A fenced block, from its opening fence to its closing one.

    A block whose closing fence has not arrived yet is still a block: while the
    answer streams in, the code that arrived is shown as code instead of being
    shown once as prose and again as code a moment later.
    """
    marker = match.group("fence")
    character = marker[0]
    code: List[str] = []
    closed = False
    index += 1
    while index < len(lines):
        end = _FENCE_END.match(lines[index])
        if end is not None and end.group("fence")[0] == character:
            if len(end.group("fence")) >= len(marker):
                closed = True
                index += 1
                break
            if not any(line.strip() for line in lines[index + 1:]):
                # A shorter run of the fence characters is the closing fence
                # still arriving: it ends the block instead of being read as a
                # line of code that a moment later disappears.
                index += 1
                break
        code.append(lines[index])
        index += 1
    if code and not code[-1]:
        # The newline that ends the last line of code is not a line of its own.
        code.pop()
    language = match.group("language")
    change = read_change(code, language)
    if change is not None:
        # A block that declares itself a change, or whose own lines are one,
        # is a diff rather than code, from the fence that opens it.
        change.closed = closed
        return change, index
    return Block(FENCE, code=code, language=language, closed=closed), index


# -- reading a file change ----------------------------------------------


def is_change(language: str) -> bool:
    """Whether a block declaring ``language`` declares itself a file change."""
    return language.strip().lower() in CHANGE_LANGUAGES


def read_change(code: Sequence[str], language: str = "") -> Optional[Block]:
    """The file change ``code`` is written as, or nothing when it is not one.

    A block that declares itself a change is read line by line, so its drawing
    begins with the fence that opens it. Anything else is read as a change only
    from the headers a change opens with, so code and prose are never turned
    into one; a line a change never writes leaves the block as it was written.
    """
    files: List[str] = []
    rows: List[Tuple[str, str]] = []
    opened = False
    previous = False
    for line in code:
        if line.startswith(_GIT_HEADER):
            opened = True
            _keep_file(files, _git_name(line[len(_GIT_HEADER):]))
            continue
        if line.startswith(_OLD_HEADER):
            previous = True
            _keep_file(files, _header_name(line[4:]))
            continue
        if line.startswith(_NEW_HEADER):
            # A change names the file it writes beside the one it leaves
            # behind; one header alone is not a change.
            opened = opened or previous
            _keep_file(files, _header_name(line[4:]))
            continue
        if line.startswith(_HUNK):
            continue
        marker = line[:1]
        if marker in (ADDED, REMOVED):
            rows.append((marker, line[1:]))
            continue
        if marker == CONTEXT:
            rows.append((CONTEXT, line[1:]))
            continue
        if not line:
            # A change writes an empty line as one it keeps as context.
            rows.append((CONTEXT, ""))
            continue
        if is_change(language):
            # A change declares itself one, so a line of it that is not a
            # marker stays the text it was written as rather than the whole
            # change becoming code.
            rows.append((CONTEXT, line))
            continue
        return None
    if not opened and not is_change(language):
        return None
    return Block(DIFF, files=files, change=rows, language=language)


def _keep_file(files: List[str], name: str) -> None:
    """Keep one file a change touches once, where the change first names it."""
    if not name or name == "/dev/null" or (files and files[-1] == name):
        return
    files.append(name)


def _header_name(text: str) -> str:
    """The file one header of a change names, without its date."""
    return _plain_name(re.split(r"\t| {2,}", text)[0])


def _git_name(text: str) -> str:
    """The file a git change names, the name it has after the change."""
    parts = [part for part in text.split(" ") if part]
    return _plain_name(parts[-1]) if parts else ""


def _plain_name(name: str) -> str:
    """A file name as the reader knows it, without the prefix a change adds."""
    kept = name.strip()
    for prefix in ("a/", "b/"):
        if kept.startswith(prefix):
            return kept[len(prefix):]
    return kept


def _opens_change(lines: Sequence[str], index: int) -> bool:
    """Whether a file change, rather than prose, opens at ``index``."""
    line = lines[index]
    if line.startswith(_GIT_HEADER):
        return True
    return (
        line.startswith(_OLD_HEADER)
        and index + 1 < len(lines)
        and lines[index + 1].startswith(_NEW_HEADER)
    )


def _change_line(line: str) -> bool:
    """Whether ``line`` is one a file change writes."""
    if line.startswith((_GIT_HEADER, _OLD_HEADER, _NEW_HEADER, _HUNK)):
        return True
    return line[:1] in (ADDED, REMOVED, CONTEXT)


def _change_block(lines: Sequence[str], index: int) -> Tuple[Block, int]:
    """A file change written in the reply itself, and where it ends."""
    end = index
    while end < len(lines) and _change_line(lines[end]):
        end += 1
    block = read_change(lines[index:end])
    if block is not None:
        # A change written in the reply itself ends where the change lines
        # end, so its border is not settled while the answer is still arriving.
        block.closed = False
        return block, end
    # The markers of a change that is not one stay the text they were written
    # as, so nothing the answer said is dropped.
    return Block(PARAGRAPH, lines=[inline(line) for line in lines[index:end]]), end


def _quote(lines: Sequence[str], index: int, depth: int) -> Tuple[Block, int]:
    """A quoted region, read again as the blocks it quotes."""
    inner: List[str] = []
    while index < len(lines):
        match = _QUOTE.match(lines[index])
        if match is None:
            break
        inner.append(match.group("text"))
        index += 1
    if depth >= MAX_DEPTH:
        return Block(PARAGRAPH, lines=[inline(line) for line in inner]), index
    return Block(QUOTE, blocks=_blocks(inner, depth + 1)), index


def _list(lines: Sequence[str], index: int) -> Tuple[Block, int]:
    """A run of list entries, each with the depth its indentation gives it."""
    items: List[ListItem] = []
    base = 0
    while index < len(lines):
        line = lines[index]
        match = _ORDERED.match(line) or _UNORDERED.match(line)
        if match is not None:
            indent = len(match.group("indent").expandtabs(2))
            number = int(match.groupdict().get("number") or 0)
            if not items:
                base = indent
            depth = max(0, min((indent - base) // 2, MAX_DEPTH))
            items.append(
                ListItem(
                    depth,
                    number > 0,
                    number,
                    [inline(match.group("text"))],
                )
            )
            index += 1
            continue
        # An indented line continues the entry it sits under.
        if items and line.strip() and line[:1] in (" ", "\t"):
            items[-1].lines.append(inline(line.strip()))
            index += 1
            continue
        break
    return Block(LIST, items=items), index


def _is_table(lines: Sequence[str], index: int) -> bool:
    """Whether a header row and its delimiter row open a table here."""
    if index + 1 >= len(lines) or "|" not in lines[index]:
        return False
    if _DELIMITER.match(lines[index + 1]) is None:
        return False
    return len(_cells(lines[index])) == len(_cells(lines[index + 1]))


def _table(lines: Sequence[str], index: int) -> Tuple[Block, int]:
    """A table's header, its alignments and its rows, one source row each."""
    header = _cells(lines[index])
    align = [_alignment(cell) for cell in _cells(lines[index + 1])]
    raw: List[List[str]] = []
    index += 2
    while index < len(lines):
        line = lines[index]
        if not line.strip() or "|" not in line:
            break
        raw.append(_cells(line))
        index += 1
    # A row with more cells than the header still shows every cell it has.
    columns = max([len(header)] + [len(row) for row in raw] or [0])
    header.extend([""] * (columns - len(header)))
    rows: List[List[List[Span]]] = []
    for row in raw:
        row.extend([""] * (columns - len(row)))
        rows.append([inline(cell) for cell in row])
    align.extend(["left"] * (columns - len(align)))
    return (
        Block(
            TABLE,
            header=[inline(cell) for cell in header],
            align=align,
            rows=rows,
        ),
        index,
    )


def _alignment(cell: str) -> str:
    """How a column's delimiter row places its cells."""
    kept = cell.strip()
    if kept.startswith(":") and kept.endswith(":"):
        return "center"
    if kept.endswith(":"):
        return "right"
    return "left"


def _cells(line: str) -> List[str]:
    """The cells of one table row, an escaped bar staying inside a cell."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells: List[str] = []
    kept: List[str] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character == "\\" and index + 1 < len(text) and text[index + 1] == "|":
            kept.append("|")
            index += 2
            continue
        if character == "|":
            cells.append("".join(kept))
            kept = []
            index += 1
            continue
        kept.append(character)
        index += 1
    cells.append("".join(kept))
    return [cell.strip() for cell in cells]


# -- reading one line ---------------------------------------------------


def inline(text: str) -> List[Span]:
    """One line of a reply as the runs of content it is written as.

    A construct that is not closed before the line ends is not a construct: its
    opening characters stay the text they were written as, so nothing vanishes
    while an emphasis or a code span is still arriving.
    """
    spans: List[Span] = []
    plain: List[str] = []

    def flush() -> None:
        if plain:
            spans.append(Span(TEXT, "".join(plain)))
            del plain[:]

    index = 0
    while index < len(text):
        character = text[index]
        if (
            character == "\\"
            and index + 1 < len(text)
            and text[index + 1] in _ESCAPABLE
        ):
            plain.append(text[index + 1])
            index += 2
            continue
        if character == "`":
            found = _code_span(text, index)
            if found is not None:
                span, index = found
                flush()
                spans.append(span)
                continue
        if character == "!" and text.startswith("[", index + 1):
            # An image is not one of the constructs of this slice: its source
            # stays as it was written.
            found = _link(text, index + 1)
            if found is not None:
                span, end = found
                flush()
                spans.append(Span(TEXT, text[index:end]))
                index = end
                continue
        if character in "*_" and text.startswith(character * 2, index):
            found = _emphasis(text, index, character * 2, STRONG)
            if found is not None:
                span, index = found
                flush()
                spans.append(span)
                continue
        if character in "*_":
            found = _emphasis(text, index, character, EM)
            if found is not None:
                span, index = found
                flush()
                spans.append(span)
                continue
        if character == "[":
            found = _link(text, index)
            if found is not None:
                span, index = found
                flush()
                spans.append(span)
                continue
        plain.append(character)
        index += 1
    flush()
    return spans


def _run(text: str, index: int, character: str) -> int:
    """How many times ``character`` repeats from ``index``."""
    end = index
    while end < len(text) and text[end] == character:
        end += 1
    return end - index


def _code_span(text: str, index: int) -> Optional[Tuple[Span, int]]:
    """An inline code span, closed by a run of backticks as long as it opened."""
    run = _run(text, index, "`")
    position = index + run
    while True:
        position = text.find("`", position)
        if position < 0:
            return None
        closing = _run(text, position, "`")
        if closing == run:
            body = text[index + run:position]
            if body.startswith(" ") and body.endswith(" ") and body.strip():
                body = body[1:-1]
            return Span(CODE, body), position + run
        position += closing


def _emphasis(
    text: str, index: int, marker: str, kind: str
) -> Optional[Tuple[Span, int]]:
    """Emphasis inside a marker, when the marker opens and closes a run of words."""
    if marker == "_":
        if index and (text[index - 1].isalnum() or text[index - 1] == "_"):
            # An underscore inside a word is part of the word, not emphasis.
            return None
    start = index + len(marker)
    position = start
    while True:
        position = text.find(marker, position)
        if position < 0:
            return None
        body = text[start:position]
        closed = position + len(marker)
        if marker == "_" and closed < len(text) and text[closed].isalnum():
            position += len(marker)
            continue
        if body.strip() and not body[0].isspace() and not body[-1].isspace():
            return Span(kind, body), closed
        position += len(marker)


def _link(text: str, index: int) -> Optional[Tuple[Span, int]]:
    """A link's text and target, both shown so neither is lost."""
    close = text.find("]", index + 1)
    if close < 0 or not text.startswith("(", close + 1):
        return None
    end = text.find(")", close + 2)
    if end < 0:
        return None
    label = text[index + 1:close]
    target = text[close + 2:end]
    if not label.strip() or not target.strip():
        return None
    return Span(LINK, label, target), end + 1


# -- reading fenced code -------------------------------------------------


class Token:
    """One run of a code line with one meaning."""

    def __init__(self, kind: str, text: str) -> None:
        self.kind = kind
        self.text = text


class Language:
    """How one language marks up a keyword, a string, a comment and a number."""

    def __init__(
        self,
        keywords: Sequence[str],
        line_comments: Sequence[str] = (),
        block_comments: Sequence[Tuple[str, str]] = (),
        quotes: Sequence[str] = (),
        multiline: Sequence[Tuple[str, str]] = (),
    ) -> None:
        self.keywords = frozenset(keywords)
        self.line_comments = tuple(line_comments)
        self.block_comments = tuple(block_comments)
        self.quotes = tuple(quotes)
        self.multiline = tuple(multiline)


_PYTHON = Language(
    """
    and as assert async await break class continue def del elif else except
    finally for from global if import in is lambda nonlocal not or pass raise
    return try while with yield None True False
    """.split(),
    line_comments=("#",),
    quotes=('"', "'"),
    multiline=(('"""', '"""'), ("'''", "'''")),
)

_JAVASCRIPT = Language(
    """
    async await break case catch class const continue debugger default delete do
    else export extends finally for from function get if import in instanceof
    let new of return set static super switch this throw try typeof undefined
    null true false var void while with yield interface type enum implements
    namespace declare readonly public private protected as keyof infer satisfies
    """.split(),
    line_comments=("//",),
    block_comments=(("/*", "*/"),),
    quotes=('"', "'", "`"),
)

_JSON = Language(
    "true false null".split(),
    quotes=('"',),
)

_SHELL = Language(
    """
    case do done elif else esac fi for function if in local return select then
    time until while export readonly declare unset shift eval exec set break
    continue true false
    """.split(),
    line_comments=("#",),
    quotes=('"', "'", "`"),
)

_GO = Language(
    """
    break case chan const continue default defer else fallthrough for func go
    goto if import interface map package range return select struct switch type
    var nil true false iota
    """.split(),
    line_comments=("//",),
    block_comments=(("/*", "*/"),),
    quotes=('"', "'", "`"),
)

_RUST = Language(
    """
    as async await break const continue crate dyn else enum extern false fn for
    if impl in let loop match mod move mut pub ref return self Self static struct
    super trait true type unsafe use where while
    """.split(),
    line_comments=("//",),
    block_comments=(("/*", "*/"),),
    quotes=('"', "'"),
)

_JAVA = Language(
    """
    abstract assert boolean break byte case catch char class const continue
    default do double else enum extends final finally float for if implements
    import instanceof int interface long native new null package private
    protected public return short static strictfp super switch synchronized this
    throw throws transient true false try void volatile while var record
    """.split(),
    line_comments=("//",),
    block_comments=(("/*", "*/"),),
    quotes=('"', "'"),
    multiline=(('"""', '"""'),),
)

_C = Language(
    """
    auto break case char const continue default do double else enum extern float
    for goto if int long register return short signed sizeof static struct switch
    typedef union unsigned void volatile while
    """.split(),
    line_comments=("//",),
    block_comments=(("/*", "*/"),),
    quotes=('"', "'"),
)

_CPP = Language(
    sorted(
        set(_C.keywords)
        | set(
            """
            alignas alignof asm bool catch class constexpr const_cast decltype
            delete dynamic_cast explicit export false friend inline mutable
            namespace new noexcept nullptr operator override private protected
            public reinterpret_cast static_assert static_cast template this
            throw true try typename using virtual
            """.split()
        )
    ),
    line_comments=("//",),
    block_comments=(("/*", "*/"),),
    quotes=('"', "'"),
)

_SQL = Language(
    """
    all alter and as asc between by case cast count create default delete desc
    distinct drop else end foreign from group having in index inner insert into
    is join key left like limit not null offset on or order outer primary
    references right select set sum table then union unique update using values
    when where
    """.split(),
    line_comments=("--",),
    block_comments=(("/*", "*/"),),
    quotes=("'", '"'),
)

_RUBY = Language(
    """
    alias begin break case class def defined do else elsif end ensure for if in
    module next nil not or raise redo rescue retry return self super then true
    false undef unless until when while yield require include extend
    """.split(),
    line_comments=("#",),
    quotes=('"', "'"),
)

_LANGUAGES: Dict[str, Language] = {
    "python": _PYTHON,
    "javascript": _JAVASCRIPT,
    "typescript": _JAVASCRIPT,
    "json": _JSON,
    "shell": _SHELL,
    "go": _GO,
    "rust": _RUST,
    "java": _JAVA,
    "c": _C,
    "cpp": _CPP,
    "sql": _SQL,
    "ruby": _RUBY,
}

_ALIASES = {
    "py": "python",
    "python3": "python",
    "js": "javascript",
    "jsx": "javascript",
    "mjs": "javascript",
    "cjs": "javascript",
    "node": "javascript",
    "ts": "typescript",
    "tsx": "typescript",
    "sh": "shell",
    "bash": "shell",
    "zsh": "shell",
    "shellscript": "shell",
    "console": "shell",
    "golang": "go",
    "rs": "rust",
    "c++": "cpp",
    "cc": "cpp",
    "cxx": "cpp",
    "hpp": "cpp",
    "rb": "ruby",
    "postgres": "sql",
    "postgresql": "sql",
    "mysql": "sql",
    "sqlite": "sql",
}


def language_of(name: str) -> Optional[Language]:
    """The markup of a language Forgel Code can tell apart, or nothing.

    An undeclared or unfamiliar language still gets a delimited block; it just
    gets no token colouring, which is what a reader expects of it.
    """
    if not name:
        return None
    kept = name.strip().lower()
    return _LANGUAGES.get(_ALIASES.get(kept, kept))


def highlight(code: Sequence[str], language: str) -> List[List[Token]]:
    """The tokens of every line of ``code``, joined back it is the same code."""
    spec = language_of(language)
    if spec is None:
        return [[Token(PLAIN, line)] for line in code]
    open_construct: Optional[Tuple[str, str]] = None
    rows: List[List[Token]] = []
    for line in code:
        tokens, open_construct = _scan(line, spec, open_construct)
        rows.append(tokens)
    return rows


def _scan(
    line: str, spec: Language, open_construct: Optional[Tuple[str, str]]
) -> Tuple[List[Token], Optional[Tuple[str, str]]]:
    """One code line as its tokens, and the construct it leaves open."""
    tokens: List[Token] = []
    index = 0
    while index < len(line):
        if open_construct is not None:
            closing, kind = open_construct
            end = line.find(closing, index)
            if end < 0:
                _add(tokens, Token(kind, line[index:]))
                return tokens, open_construct
            _add(tokens, Token(kind, line[index:end + len(closing)]))
            index = end + len(closing)
            open_construct = None
            continue
        opened = _opens(line, index, spec)
        if opened is not None:
            kind, marker, closing, multiline = opened
            if closing is None:
                _add(tokens, Token(kind, line[index:]))
                return tokens, None
            end = _closing(line, index + len(marker), closing)
            if end < 0:
                _add(tokens, Token(kind, line[index:]))
                carried = (closing, kind) if multiline else None
                return tokens, carried
            _add(tokens, Token(kind, line[index:end + len(closing)]))
            index = end + len(closing)
            continue
        character = line[index]
        if character.isdigit():
            end = _number_end(line, index)
            _add(tokens, Token(NUMBER, line[index:end]))
            index = end
            continue
        if character.isalpha() or character == "_":
            end = index
            while end < len(line) and (line[end].isalnum() or line[end] == "_"):
                end += 1
            word = line[index:end]
            _add(tokens, Token(KEYWORD if word in spec.keywords else PLAIN, word))
            index = end
            continue
        _add(tokens, Token(PLAIN, character))
        index += 1
    return tokens, None


def _opens(
    line: str, index: int, spec: Language
) -> Optional[Tuple[str, str, Optional[str], bool]]:
    """The construct that opens at ``index``, if one does.

    The result is its token kind, its opening marker, the marker that closes it
    and whether it may run past the end of the line.
    """
    for start, end in spec.block_comments:
        if line.startswith(start, index):
            return COMMENT, start, end, True
    for start, end in spec.multiline:
        if line.startswith(start, index):
            return STRING, start, end, True
    for marker in spec.line_comments:
        if line.startswith(marker, index):
            return COMMENT, marker, None, False
    for quote in spec.quotes:
        if line.startswith(quote, index):
            return STRING, quote, quote, False
    return None


def _closing(line: str, start: int, closing: str) -> int:
    """Where the marker that closes a construct starts, or -1 if it does not."""
    index = start
    while index < len(line):
        if line[index] == "\\":
            index += 2
            continue
        if line.startswith(closing, index):
            return index
        index += 1
    return -1


def _number_end(line: str, index: int) -> int:
    """Where the number that starts at ``index`` ends."""
    end = index
    while end < len(line) and (line[end].isalnum() or line[end] == "_"):
        end += 1
    if end + 1 < len(line) and line[end] == "." and line[end + 1].isdigit():
        end += 1
        while end < len(line) and (line[end].isdigit() or line[end] == "_"):
            end += 1
    return end


def _add(tokens: List[Token], token: Token) -> None:
    """Keep ``token`` beside the last one, joining two of the same kind."""
    if token.text and tokens and tokens[-1].kind == token.kind:
        tokens[-1] = Token(token.kind, tokens[-1].text + token.text)
        return
    if token.text:
        tokens.append(token)
