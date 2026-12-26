"""Tests for the find-references feature (features/references.py).

Covers:
- Variable references returns all lines where the variable name appears as a whole word
- Block references returns matches across all open documents
- #hashIdent variables are searched with the # prefix
- include_declaration=True adds the definition location to results
- include_declaration=False omits the definition location
- Returns empty list for unresolvable symbols
"""

from __future__ import annotations

import pytest
from lsprotocol import types as lsp

from s7_lsp.features.references import get_references
from s7_lsp.parsers.scl_parser import parse_scl
from s7_lsp.semantic.symbol_table import SymbolTable

# ---------------------------------------------------------------------------
# Test URIs and sources
# ---------------------------------------------------------------------------

_URI_A = "file:///workspace/blockA.scl"
_URI_B = "file:///workspace/blockB.scl"

# Source A contains FUNCTION_BLOCK "MotorFB" with a VAR_INPUT named "Enable"
# and several usages of #Enable in its body.
_SOURCE_A = """\
FUNCTION_BLOCK "MotorFB"
VAR_INPUT
    Enable : BOOL;
    Speed : INT;
END_VAR
VAR_TEMP
    TempVal : DINT;
END_VAR

    IF #Enable THEN
        IF #Enable AND #Speed > 0 THEN
            #TempVal := 1;
        END_IF;
    END_IF;

END_FUNCTION_BLOCK
"""

# Source B calls "MotorFB" (as a block reference) and also uses "MotorFB" as a type.
_SOURCE_B = """\
FUNCTION_BLOCK "ControllerFB"
VAR
    myMotor : "MotorFB";
END_VAR

    myMotor(Enable := TRUE, Speed := 100);

END_FUNCTION_BLOCK
"""


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def symbol_table_ab() -> SymbolTable:
    """SymbolTable populated from both _SOURCE_A and _SOURCE_B."""
    st = SymbolTable()
    doc_a = parse_scl(_SOURCE_A, _URI_A)
    doc_b = parse_scl(_SOURCE_B, _URI_B)
    st.add_from_document(_URI_A, doc_a.blocks)
    st.add_from_document(_URI_B, doc_b.blocks)
    return st


@pytest.fixture(scope="module")
def parsed_doc_a():
    return parse_scl(_SOURCE_A, _URI_A)


@pytest.fixture(scope="module")
def parsed_doc_b():
    return parse_scl(_SOURCE_B, _URI_B)


@pytest.fixture(scope="module")
def documents_ab() -> dict[str, str]:
    return {_URI_A: _SOURCE_A, _URI_B: _SOURCE_B}


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _pos(line: int, character: int) -> lsp.Position:
    return lsp.Position(line=line, character=character)


def _uris(locations: list[lsp.Location]) -> list[str]:
    return [loc.uri for loc in locations]


def _lines(locations: list[lsp.Location]) -> list[int]:
    return [loc.range.start.line for loc in locations]


# ---------------------------------------------------------------------------
# Test: empty list for None symbol_table
# ---------------------------------------------------------------------------


def test_returns_empty_when_no_symbol_table(parsed_doc_a):
    """Returns [] when symbol_table is None."""
    result = get_references(
        parsed_doc_a,
        _pos(9, 13),  # cursor on #Enable in body
        _SOURCE_A,
        symbol_table=None,
    )
    assert result == []


# ---------------------------------------------------------------------------
# Test: empty list for unresolvable symbol
# ---------------------------------------------------------------------------


def test_returns_empty_for_unresolvable_symbol(parsed_doc_a, symbol_table_ab):
    """Returns [] when the cursor is on whitespace or an unknown identifier."""
    # Position on whitespace
    result = get_references(
        parsed_doc_a,
        _pos(0, 0),  # 'F' of FUNCTION_BLOCK keyword (not in symbol table)
        _SOURCE_A,
        symbol_table=symbol_table_ab,
    )
    # FUNCTION_BLOCK is not a known symbol — should return []
    assert result == []


# ---------------------------------------------------------------------------
# Test: hash variable references (whole-word, current file only)
# ---------------------------------------------------------------------------


def test_hash_variable_references(parsed_doc_a, symbol_table_ab, documents_ab):
    """#Enable usages are found with the # prefix on every occurrence line."""
    # Cursor is on "#Enable" at line 9 (0-based), character 8 ('E' after '#')
    # Line 9: "    IF #Enable THEN"
    result = get_references(
        parsed_doc_a,
        _pos(9, 8),  # character 8 is inside "Enable" (after the '#' at col 7)
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        include_declaration=False,
        documents=documents_ab,
    )

    assert len(result) >= 2, f"Expected at least 2 #Enable occurrences, got: {result}"
    # All results must be in _URI_A (variable is local to MotorFB defined there)
    assert all(loc.uri == _URI_A for loc in result), "Variable refs must be in the defining file"
    # The matches must include the '#' prefix character
    found_lines = _lines(result)
    assert 9 in found_lines, "Line 9 should be in results (IF #Enable THEN)"
    assert 10 in found_lines, "Line 10 should be in results (IF #Enable AND ...)"


def test_hash_variable_references_exclude_declaration(parsed_doc_a, symbol_table_ab, documents_ab):
    """include_declaration=False does not include the VAR section definition line."""
    result = get_references(
        parsed_doc_a,
        _pos(9, 8),  # #Enable usage in body
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        include_declaration=False,
        documents=documents_ab,
    )
    # Definition of Enable is on line 2 ("    Enable : BOOL;")
    assert 2 not in _lines(result), (
        "Declaration line must NOT appear when include_declaration=False"
    )


def test_hash_variable_references_include_declaration(parsed_doc_a, symbol_table_ab, documents_ab):
    """include_declaration=True prepends the definition location."""
    result = get_references(
        parsed_doc_a,
        _pos(9, 8),  # #Enable usage in body
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        include_declaration=True,
        documents=documents_ab,
    )
    assert len(result) >= 1
    # The first location should be the declaration
    first = result[0]
    assert first.uri == _URI_A
    # Enable is declared on line 2 of _SOURCE_A
    assert first.range.start.line == 2


# ---------------------------------------------------------------------------
# Test: block references across all documents
# ---------------------------------------------------------------------------


def test_block_references_across_documents(parsed_doc_a, symbol_table_ab, documents_ab):
    """BlockSymbol references are found across all open documents."""
    # Cursor on "MotorFB" in the FUNCTION_BLOCK declaration line (line 0, col 17)
    # Line 0: FUNCTION_BLOCK "MotorFB"
    result = get_references(
        parsed_doc_a,
        _pos(0, 17),  # inside "MotorFB"
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        include_declaration=False,
        documents=documents_ab,
    )
    uris = _uris(result)
    # "MotorFB" is used in _SOURCE_B as a type (line 2: myMotor : "MotorFB";)
    assert _URI_B in uris, "Block references must be found in other open documents"


def test_block_references_include_declaration(parsed_doc_a, symbol_table_ab, documents_ab):
    """include_declaration=True prepends the block's own definition location."""
    result = get_references(
        parsed_doc_a,
        _pos(0, 17),  # "MotorFB"
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        include_declaration=True,
        documents=documents_ab,
    )
    assert len(result) >= 1
    first = result[0]
    # Declaration of MotorFB is in _URI_A at line 0
    assert first.uri == _URI_A
    assert first.range.start.line == 0


def test_block_references_no_documents_falls_back_to_current(parsed_doc_a, symbol_table_ab):
    """When documents=None, scan only the current source."""
    result = get_references(
        parsed_doc_a,
        _pos(0, 17),  # "MotorFB"
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        include_declaration=False,
        documents=None,
    )
    # Only _SOURCE_A is scanned — occurrences of "MotorFB" in _SOURCE_B are absent
    uris = set(_uris(result))
    assert uris <= {_URI_A}, f"Expected only URI_A but got: {uris}"


# ---------------------------------------------------------------------------
# Test: plain (non-hash) variable references (whole-word)
# ---------------------------------------------------------------------------


def test_plain_variable_whole_word_match(parsed_doc_b, symbol_table_ab, documents_ab):
    """Plain variable names are matched as whole words only."""
    # "Speed" appears in _SOURCE_A declarations; cursor on Speed in _SOURCE_A line 3
    # Line 3: "    Speed : INT;"
    doc_a = parse_scl(_SOURCE_A, _URI_A)
    result = get_references(
        doc_a,
        _pos(3, 5),  # 'S' of Speed on line 3
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        include_declaration=False,
        documents=documents_ab,
    )
    # Speed is on line 3 (declaration) and line 10 (#Speed > 0)
    # At minimum we should find it at least once (the declaration itself is found by regex)
    assert len(result) >= 1


# ---------------------------------------------------------------------------
# Test: variable references stay within the defining file
# ---------------------------------------------------------------------------


def test_variable_references_confined_to_defining_uri(parsed_doc_a, symbol_table_ab, documents_ab):
    """Variable references for MotorFB.Enable must only appear in _URI_A."""
    result = get_references(
        parsed_doc_a,
        _pos(9, 8),
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        include_declaration=False,
        documents=documents_ab,
    )
    assert all(loc.uri == _URI_A for loc in result)


# ---------------------------------------------------------------------------
# Comment-line exclusion in find-references
# ---------------------------------------------------------------------------

_COMMENT_SKIP_URI = "file:///test/comment_skip.scl"

_COMMENT_SKIP_SOURCE = """\
FUNCTION_BLOCK "CommentFB"
VAR
  Speed : INT;
END_VAR
  // Speed := 10;
  Speed := 42;
END_FUNCTION_BLOCK
"""


def test_references_skip_full_line_comments():
    """References must not match identifiers that appear only inside // comments."""
    doc = parse_scl(_COMMENT_SKIP_SOURCE, _COMMENT_SKIP_URI)
    st = SymbolTable()
    st.add_from_document(_COMMENT_SKIP_URI, doc.blocks)

    result = get_references(
        doc,
        lsp.Position(line=5, character=2),
        _COMMENT_SKIP_SOURCE,
        st,
        include_declaration=False,
        documents={_COMMENT_SKIP_URI: _COMMENT_SKIP_SOURCE},
    )

    ref_lines = [loc.range.start.line for loc in result]
    assert 4 not in ref_lines, "Line 4 is a comment line - must not appear in references"
    assert 5 in ref_lines, "Line 5 has a real usage - must appear in references"


def test_references_skip_block_comments_and_strings():
    source = """\
FUNCTION_BLOCK "FB_Refs"
   VAR
      speed : Int;
      text : String;
   END_VAR
BEGIN
   #speed := 1;
   (* #speed := 2; *)
   /* #speed := 3; */
   (* old code:
      #speed := 4;
   *)
   #text := 'set #speed';
   #text := 'http://plc'; #speed := 5;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _URI_A)
    symbols = SymbolTable()
    symbols.add_from_document(_URI_A, doc.blocks)

    result = get_references(doc, _pos(6, 4), source, symbols)
    expected = [(line, source.splitlines()[line].index("#speed")) for line in (6, 13)]
    assert [(loc.range.start.line, loc.range.start.character) for loc in result] == expected
    assert all(
        loc.range.end.character - loc.range.start.character == len("#speed") for loc in result
    )


def test_block_references_preserve_quoted_identifiers(parsed_doc_a, symbol_table_ab):
    source = """\
    myMotor : "MotorFB";
    (* "MotorFB" *)
    /* MotorFB */
    note := 'MotorFB';
    other : "Other MotorFB";
    // "MotorFB"
    another : MotorFB;
    note := 'http://plc'; instance : "motorfb";
"""
    result = get_references(
        parsed_doc_a,
        _pos(0, 17),
        _SOURCE_A,
        symbol_table=symbol_table_ab,
        documents={_URI_A: _SOURCE_A, _URI_B: source},
    )

    found = [
        (loc.range.start.line, loc.range.start.character, loc.range.end.character)
        for loc in result
        if loc.uri == _URI_B
    ]
    lines = source.splitlines()
    expected = []
    for line, name in ((0, '"MotorFB"'), (6, "MotorFB"), (7, '"motorfb"')):
        start = lines[line].index(name)
        expected.append((line, start, start + len(name)))
    assert found == expected


def test_references_preserve_quoted_db_variable():
    source = """\
DATA_BLOCK "RandomDB"
   VAR
      "1" : Int;
   END_VAR
BEGIN
   "1" := 3;
END_DATA_BLOCK

FUNCTION_BLOCK "FB_Test"
   VAR
      x : Int;
   END_VAR
BEGIN
   #x := "RandomDB"."1";
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _URI_A)
    symbols = SymbolTable()
    symbols.add_from_document(_URI_A, doc.blocks)

    result = get_references(doc, _pos(2, 7), source, symbols)
    expected = [(2, 7, 8), (5, 4, 5), (13, 21, 22)]
    assert [
        (loc.range.start.line, loc.range.start.character, loc.range.end.character) for loc in result
    ] == expected


def test_references_preserve_quoted_local_variable():
    source = """\
FUNCTION_BLOCK "FB_Quoted"
   VAR
      "my var" : Int;
      note : String;
   END_VAR
BEGIN
   #"my var" := 3;
   (* #"my var" := 4; *)
   #note := 'my var';
   #note := 'http://plc'; #"my var" := 5;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _URI_A)
    symbols = SymbolTable()
    symbols.add_from_document(_URI_A, doc.blocks)
    expected = []
    for line in (2, 6, 9):
        start = source.splitlines()[line].index('"my var"') + 1
        expected.append((line, start, start + len("my var")))
    for cursor in (_pos(2, 7), _pos(6, 6)):
        result = get_references(doc, cursor, source, symbols)
        assert [
            (loc.range.start.line, loc.range.start.character, loc.range.end.character)
            for loc in result
        ] == expected


# ---------------------------------------------------------------------------
# Same variable name in another block of the file
# ---------------------------------------------------------------------------

_SAME_NAME_SOURCE = """\
DATA_BLOCK "MotorDB"
   VAR
      Speed : Int;
   END_VAR
BEGIN
END_DATA_BLOCK

FUNCTION_BLOCK "FirstFB"
   VAR
      Speed : Int;
   END_VAR
BEGIN
   #Speed := 1;
END_FUNCTION_BLOCK

FUNCTION_BLOCK "SecondFB"
   VAR
      Speed : Int;
   END_VAR
BEGIN
   #Speed := "MotorDB".Speed;
END_FUNCTION_BLOCK
"""


def _same_name_references(line: int, character: int) -> list[tuple[int, int]]:
    doc = parse_scl(_SAME_NAME_SOURCE, _URI_A)
    symbols = SymbolTable()
    symbols.add_from_document(_URI_A, doc.blocks)
    result = get_references(doc, _pos(line, character), _SAME_NAME_SOURCE, symbols)
    return [(loc.range.start.line, loc.range.start.character) for loc in result]


def test_references_skip_same_name_in_other_block():
    assert _same_name_references(12, 5) == [(12, 3)]


def test_references_on_db_member_keep_uses_in_other_blocks():
    assert _same_name_references(2, 7) == [(2, 6), (20, 23)]


# The example from the review of #51.
_INSTANCE_SOURCE = """\
FUNCTION_BLOCK "Motor"
   VAR_INPUT
      Speed : Int;
   END_VAR
BEGIN
   ;
END_FUNCTION_BLOCK

FUNCTION_BLOCK "Valve"
   VAR_INPUT
      Speed : Int;
   END_VAR
BEGIN
   ;
END_FUNCTION_BLOCK

FUNCTION_BLOCK "Plant"
   VAR
      m : "Motor";
      v : "Valve";
      motors : Array[1..2] of "Motor";
      valves : Array[1..2] of "Valve";
      Speed : Int;
   END_VAR
BEGIN
{body}
END_FUNCTION_BLOCK
"""


def _references_in(source: str, body_line: int) -> list[int]:
    """Search from ``Speed`` in line 2 and return the lines from *body_line* on."""
    doc = parse_scl(source, _URI_A)
    symbols = SymbolTable()
    symbols.add_from_document(_URI_A, doc.blocks)
    lines = _lines(get_references(doc, _pos(2, 7), source, symbols))
    assert [line for line in lines if line < body_line] == [2]
    return [line - body_line for line in lines if line >= body_line]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("   #m(Speed := 3);", [0]),
        ("   #v(Speed := 3);", []),
        ("   #m.Speed := 1;", [0]),
        ("   #v.Speed := 1;", []),
        ("   #m(\n      Speed := 3\n   );", [1]),
        ("   #v(\n      Speed := 3\n   );", []),
        ("   #m\n   (Speed := 3);", [1]),
        ("   #v\n   (Speed := 3);", []),
        ("   #m(Speed := (1 + 2) * #v.Speed);", [0]),
        ("   #motors[1](Speed := 3);", [0]),
        ("   #valves[1](Speed := 3);", []),
        ("   #motors[#v.Speed].Speed := 3;", [0]),
        ("   #valves[1].Speed := 3;", []),
        ("   #Speed := 3;", []),
        ("   Speed := 3;", []),
        ("   #m(Speed := #Speed);", [0]),
    ],
)
def test_references_outside_block_follow_the_instance_type(body, expected):
    assert _references_in(_INSTANCE_SOURCE.replace("{body}", body), 25) == expected


@pytest.mark.parametrize(
    "body",
    [
        "   #m . Speed := 3;",
        "   #m\n      .Speed := 3;",
        '   "M_DB"(Speed := 3);',
        "   #unknown(Speed := 3);",
        "   #unknown.Speed := 3;",
        "   #m (* motor *) (Speed := 3);",
    ],
)
def test_references_keep_a_use_with_an_unresolved_owner(body):
    source = _INSTANCE_SOURCE.replace("{body}", body)
    line = next(i for i, row in enumerate(body.split("\n")) if "Speed" in row)
    assert _references_in(source, 25) == [line]


def test_references_outside_block_with_a_quoted_name():
    body = '   #m."Speed" := 1;\n   #v."Speed" := 1;\n   #m("Speed" := 3);\n   #v("Speed" := 3);'
    source = _INSTANCE_SOURCE.replace("{body}", body)
    assert _references_in(source, 25) == [0, 2]


def test_references_keep_start_values_in_an_instance_db():
    source = """\
FUNCTION_BLOCK "Motor"
   VAR_INPUT
      Speed : Int;
   END_VAR
BEGIN
   ;
END_FUNCTION_BLOCK

DATA_BLOCK "M_DB"
"Motor"
BEGIN
   Speed := 5;
END_DATA_BLOCK
"""
    assert _references_in(source, 7) == [4]


def test_references_keep_fields_in_a_udt_initializer():
    source = """\
TYPE "U"
   STRUCT
      Speed : Int;
   END_STRUCT;
END_TYPE

FUNCTION_BLOCK "Plant"
   VAR
      Speed : Int;
      u : "U" := (Speed := 3);
   END_VAR
BEGIN
   ;
END_FUNCTION_BLOCK
"""
    assert _references_in(source, 5) == [4]
