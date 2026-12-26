"""Find-references provider (Phase 2).

Provides:
- Find all usages of a variable within the file where its block is defined
- Find all call sites of a function/FB across all open documents
- Find all uses of a UDT across the workspace
- Cross-file reference search for BlockSymbols
"""

from __future__ import annotations

import re

from lsprotocol import types as lsp

from s7_lsp.ast_nodes import ParsedDocument
from s7_lsp.features.utils import word_at_position
from s7_lsp.parsers.scl_parser import mask_non_code
from s7_lsp.semantic.scope import ScopeManager
from s7_lsp.semantic.symbol_table import BlockSymbol, SymbolTable, VariableSymbol


def get_references(
    document: ParsedDocument,
    position: lsp.Position,
    source: str,
    symbol_table: SymbolTable | None = None,
    include_declaration: bool = False,
    documents: dict[str, str] | None = None,
) -> list[lsp.Location]:
    """Return all reference locations for the symbol at *position*.

    Parameters
    ----------
    document:
        The parsed document in which the cursor resides.
    position:
        Zero-based line/character of the cursor.
    source:
        Raw source text of the document at *document.uri*.
    symbol_table:
        Workspace-wide symbol registry. If ``None``, returns ``[]``.
    include_declaration:
        When ``True``, prepend the symbol's definition location to the results.
    documents:
        Mapping of URI -> source text for all open documents. Used for
        cross-file scanning of BlockSymbol references. When ``None``, only the
        current *source* is scanned.
    """
    # Step 1: extract the word under the cursor.
    word_info = word_at_position(source, position.line, position.character)
    if word_info is None or symbol_table is None:
        return []

    # Step 2: create scope manager and resolve the symbol.
    scope_manager = ScopeManager(symbol_table)
    symbol = scope_manager.resolve_name(word_info.word, document.uri, position.line)
    if symbol is None:
        return []

    locations: list[lsp.Location] = []

    if isinstance(symbol, VariableSymbol):
        # Variable: scan only the file where the variable's block is defined.
        target_uri = symbol.definition_uri
        if documents is not None and target_uri in documents:
            target_source = documents[target_uri]
        elif target_uri == document.uri:
            target_source = source
        else:
            # Fall back to current source when target doc is not available.
            target_source = source
            target_uri = document.uri

        # Build regex pattern: hash-prefixed or plain word-boundary.
        if word_info.prefix == "#":
            pattern = re.compile(r"\#" + re.escape(symbol.name) + r"\b", re.IGNORECASE)
        else:
            pattern = re.compile(r"\b" + re.escape(symbol.name) + r"\b", re.IGNORECASE)

        locations = _find_occurrences(
            target_source, pattern, target_uri, quoted_identifier=symbol.name
        )
        block = symbol_table.get_block_at(target_uri, symbol.definition_range_start_line)
        if block is not None:
            # Another block in the file may have its own variable of the same name.
            masked = mask_non_code(target_source, quoted_identifier=symbol.name).splitlines()
            rows = target_source.splitlines()
            locations = [
                loc
                for loc in locations
                if block.definition_range_start_line
                <= loc.range.start.line
                <= block.definition_range_end_line
                or _can_be_variable(symbol, loc, rows, masked, scope_manager)
            ]

        if include_declaration:
            decl_location = _symbol_location(symbol)
            locations = [decl_location, *locations]

    elif isinstance(symbol, BlockSymbol):
        # Block: scan all open documents (or just current source).
        scan_docs = documents if documents is not None else {document.uri: source}

        # Match both quoted form "BlockName" and plain \bBlockName\b.
        pattern = re.compile(
            r'"' + re.escape(symbol.name) + r'"' + r"|" + r"\b" + re.escape(symbol.name) + r"\b",
            re.IGNORECASE,
        )

        for uri, doc_source in scan_docs.items():
            locations.extend(
                _find_occurrences(doc_source, pattern, uri, quoted_identifier=symbol.name)
            )

        if include_declaration:
            decl_location = _symbol_location(symbol)
            locations = [decl_location, *locations]

    return locations


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _find_occurrences(
    source: str, pattern: re.Pattern, uri: str, *, quoted_identifier: str | None = None
) -> list[lsp.Location]:
    """Scan *source* line-by-line for *pattern* and return LSP Location objects."""
    if not source:
        return []
    locations: list[lsp.Location] = []
    masked = mask_non_code(source, quoted_identifier=quoted_identifier)
    for line_num, line_text in enumerate(masked.splitlines()):
        for match in pattern.finditer(line_text):
            start_char = match.start()
            end_char = match.end()
            locations.append(
                lsp.Location(
                    uri=uri,
                    range=lsp.Range(
                        start=lsp.Position(line=line_num, character=start_char),
                        end=lsp.Position(line=line_num, character=end_char),
                    ),
                )
            )
    return locations


# What follows a name that gets a value: "Speed :=", "Speed =>", "Speed[1].x :="
_ASSIGNED_RE = re.compile(r'"?(?:\s*\[[^\]]*\]|\s*\.\s*\w*)*\s*(?::=|=>)')


def _can_be_variable(
    symbol: VariableSymbol,
    location: lsp.Location,
    rows: list[str],
    masked: list[str],
    scope_manager: ScopeManager,
) -> bool:
    """Tell whether a match outside the block of *symbol* can be that variable.

    It can after a dot (``#motor.Speed``), as a named parameter
    (``#motor(Speed := 3)``) and as a start value (``Speed := 3``). A match that
    belongs to something unknown is kept: an extra result is safer than a
    missing one.
    """
    line = location.range.start.line
    start = location.range.start.character
    if start > 0 and rows[line][start - 1] == '"':
        start -= 1
    if rows[line][start] == "#" or rows[line][:start].endswith("#"):
        return False  # always a variable of its own block

    code_before = masked[line][:start].rstrip()
    previous = line
    while not code_before and previous > 0:
        previous -= 1
        code_before = masked[previous].rstrip()
    if code_before.endswith(".") and not code_before.endswith(".."):
        return _is_member(symbol, rows[line][:start], line, location.uri, scope_manager)

    if not _ASSIGNED_RE.match(masked[line], location.range.end.character):
        return False

    bracket = _open_bracket(masked, line, start)
    if bracket is None:
        # A start value in a data block, or an assignment without '#'.
        own = scope_manager.resolve_name(symbol.name, location.uri, line)
        return not isinstance(own, VariableSymbol)

    # The name in front of the bracket can be on an earlier line.
    line, end = bracket
    while line > 0 and not rows[line][:end].strip():
        line -= 1
        end = len(rows[line])
    callee = rows[line][:end].rstrip()
    if not callee or (masked[line][len(callee) - 1] == " " and callee[-1] != '"'):
        return True  # there is a comment in between
    return _is_member(symbol, f"{callee}.", line, location.uri, scope_manager)


def _is_member(
    symbol: VariableSymbol, path: str, line: int, uri: str, scope_manager: ScopeManager
) -> bool:
    """Tell whether the member of *path*, which ends with a dot, can be *symbol*."""
    info = word_at_position(f'{path}"{symbol.name}"', 0, len(path))
    if info is None or len(info.chain) < 2:
        return True

    # word_at_position() stops at a space around a dot, so the path can be cut off.
    head = len(path)
    for part in reversed(info.chain[:-1]):
        head = path.rfind(part, 0, head)
    if path[:head].rstrip().endswith("."):
        return True

    member = scope_manager.resolve_member_chain(info.chain, uri, line)
    return member is None or member == symbol


def _open_bracket(masked: list[str], line: int, end: int) -> tuple[int, int] | None:
    """Return the position of the '(' that is still open before *end*, if any."""
    depth = 0
    while line >= 0:
        for char in range(end - 1, -1, -1):
            token = masked[line][char]
            if token == ";":
                return None
            if token == ")":
                depth += 1
            elif token == "(":
                if depth == 0:
                    return line, char
                depth -= 1
        line -= 1
        end = len(masked[line]) if line >= 0 else 0
    return None


def _symbol_location(symbol) -> lsp.Location:
    """Convert a Symbol's definition range to an LSP Location."""
    return lsp.Location(
        uri=symbol.definition_uri,
        range=lsp.Range(
            start=lsp.Position(
                line=symbol.definition_range_start_line,
                character=symbol.definition_range_start_char,
            ),
            end=lsp.Position(
                line=symbol.definition_range_end_line,
                character=symbol.definition_range_end_char,
            ),
        ),
    )
