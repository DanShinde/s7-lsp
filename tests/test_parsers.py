"""Tests for parser edge cases not covered elsewhere."""

from __future__ import annotations

import logging
import time

import pytest
from lark import Lark
from lark import logger as lark_logger

from s7_lsp.ast_nodes import VarSectionKind
from s7_lsp.parsers import scl_parser
from s7_lsp.parsers.awl_parser import parse_awl
from s7_lsp.parsers.resource_parser import parse_resource
from s7_lsp.parsers.scl_parser import parse_scl

_AWL_URI = "file:///test/sample.awl"


# ---------------------------------------------------------------------------
# AWL parser - unsupported diagnostic
# ---------------------------------------------------------------------------


def test_awl_returns_informational_diagnostic():
    """parse_awl() must emit exactly one diagnostic with severity 3 (Information)."""
    doc = parse_awl("// some awl content", _AWL_URI)
    assert len(doc.diagnostics) == 1
    diag = doc.diagnostics[0]
    assert diag.severity == 3, f"Expected severity 3 (Information), got {diag.severity}"


def test_awl_diagnostic_mentions_awl():
    """Diagnostic message should name the unsupported language clearly."""
    doc = parse_awl("", _AWL_URI)
    assert "AWL" in doc.diagnostics[0].message or "awl" in doc.diagnostics[0].message.lower()


def test_awl_returns_empty_blocks():
    """parse_awl() should return no blocks (stub behaviour unchanged)."""
    doc = parse_awl("", _AWL_URI)
    assert doc.blocks == []


def test_awl_preserves_uri():
    """parse_awl() must echo back the uri passed in."""
    doc = parse_awl("", _AWL_URI)
    assert doc.uri == _AWL_URI


# ---------------------------------------------------------------------------
# Exception sanitization - no internal details in user-facing message
# ---------------------------------------------------------------------------


def test_scl_generic_error_message_does_not_contain_exception_text(monkeypatch):
    """The catch-all diagnostic must not expose raw exception strings."""
    import s7_lsp.parsers.scl_parser as _mod

    def _bad_parser():
        class _P:
            def parse(self, src):
                raise RuntimeError("secret internal path: C:\\dev\\s7-lsp\\secret.py")

        return _P()

    monkeypatch.setattr(_mod, "_get_parser", _bad_parser)
    doc = parse_scl("FUNCTION_BLOCK FB1 END_FUNCTION_BLOCK", "file:///x.scl")
    error_diags = [d for d in doc.diagnostics if d.severity == 1]
    assert error_diags, "Expected at least one Error diagnostic from catch-all"
    for d in error_diags:
        assert "secret" not in d.message, f"Exception detail leaked into message: {d.message!r}"
        assert "C:\\" not in d.message, f"File path leaked into message: {d.message!r}"


def test_resource_generic_error_message_does_not_contain_exception_text(monkeypatch):
    """The catch-all diagnostic in resource_parser must not expose raw exception strings."""
    import s7_lsp.parsers.resource_parser as _mod

    def _bad_parser():
        class _P:
            def parse(self, src):
                raise RuntimeError("secret internal path: C:\\dev\\s7-lsp\\secret.py")

        return _P()

    monkeypatch.setattr(_mod, "_get_parser", _bad_parser)
    doc = parse_resource("key = value", "file:///x.s7res")
    error_diags = [d for d in doc.diagnostics if d.severity == 1]
    assert error_diags, "Expected at least one Error diagnostic from catch-all"
    for d in error_diags:
        assert "secret" not in d.message, f"Exception detail leaked into message: {d.message!r}"


# ---------------------------------------------------------------------------
# NETWORK blocks and pragmas preceding block/network keywords
#
# TIA Portal wraps every exported code body in NETWORK ... END_NETWORK and
# precedes both the file's block declaration and each NETWORK with a
# pragma, e.g.:
#   { S7_EditorMode := 'SCL'; S7_Optimized := 'TRUE' }
#   FUNCTION_BLOCK "Name"
#       ...
#       { S7_Language := 'SCL' }
#       NETWORK
#           ...
#       END_NETWORK
#   END_FUNCTION_BLOCK
# Neither the leading pragma nor NETWORK/END_NETWORK were previously
# represented in the grammar, so real exported files never parsed cleanly.
# ---------------------------------------------------------------------------

_SCL_URI = "file:///test/network.scl"


def test_leading_pragma_before_function_block_parses():
    """A pragma preceding FUNCTION_BLOCK at the top of the file is not a syntax error."""
    source = """\
{ S7_EditorMode := 'SCL'; S7_Optimized := 'TRUE'; S7_Version := '0.1' }
FUNCTION_BLOCK "TestFB"
VAR
    Speed : INT;
END_VAR
    #Speed := 1;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert len(doc.blocks) == 1
    assert doc.blocks[0].name == "TestFB"


def test_leading_pragma_before_data_block_parses():
    """A pragma preceding DATA_BLOCK at the top of the file is not a syntax error."""
    source = """\
{ S7_Optimized := 'TRUE'; S7_StandardRetain := 'FALSE' }
DATA_BLOCK "TestDB"
VAR
    Speed : INT;
END_VAR
END_DATA_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert len(doc.blocks) == 1
    assert doc.blocks[0].name == "TestDB"


def test_network_block_parses():
    """A bare NETWORK ... END_NETWORK wrapping statements is not a syntax error."""
    source = """\
FUNCTION_BLOCK "TestFB"
VAR
    Speed : INT;
END_VAR
    NETWORK
        #Speed := 1;
    END_NETWORK
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert len(doc.blocks) == 1


def test_network_with_leading_pragma_parses():
    """A pragma preceding NETWORK inside a code body is not a syntax error."""
    source = """\
FUNCTION_BLOCK "TestFB"
VAR
    Speed : INT;
END_VAR
    { S7_Language := 'SCL' }
    NETWORK
        #Speed := 1;
    END_NETWORK
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert len(doc.blocks) == 1


def test_network_containing_region_parses():
    """NETWORK and REGION nest correctly, matching real exported code shape."""
    source = """\
FUNCTION_BLOCK "TestFB"
VAR
    Speed : INT;
END_VAR
    NETWORK
        REGION Some Title
            #Speed := 1;
        END_REGION
    END_NETWORK
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_full_export_shape_parses_without_diagnostics():
    """The complete real-world shape (header pragma, NETWORK with its own
    pragma, REGION, #-prefixed variable access) parses with zero diagnostics
    end to end, matching an actual TIA Portal export."""
    source = """\
{ S7_EditorMode := 'SCL'; S7_Optimized := 'TRUE'; S7_Version := '0.1' }
FUNCTION_BLOCK "TestFB"
    VAR
        Speed : INT;
    END_VAR

    { S7_Language := 'SCL' }
    NETWORK
        REGION Init
            #Speed := 1;
        END_REGION
    END_NETWORK
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert len(doc.blocks) == 1
    assert doc.blocks[0].name == "TestFB"
    assert doc.blocks[0].var_sections[0].declarations[0].name == "Speed"


# ---------------------------------------------------------------------------
# Further real-world constructs found in the same corpus sweep, unrelated to
# NETWORK/pragma placement.
# ---------------------------------------------------------------------------


def test_data_block_colon_type_spec_parses():
    """DATA_BLOCK "Name" : "Type" (colon-separated) parses, not just
    juxtaposition (DATA_BLOCK "Name" "Type")."""
    source = """\
DATA_BLOCK "TestDB" : "TestUDT"
END_DATA_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert len(doc.blocks) == 1


def test_data_block_without_begin_and_array_index_assign_parses():
    """A DB body with no BEGIN keyword and array-indexed initial values
    (e.g. exported lookup tables) parses, not just plain variable_ref := expr."""
    source = """\
DATA_BLOCK "TestDB"
    VAR
        Freq : Array[0..2] of Int;
    END_VAR
    Freq[0] := 8;
    Freq[1] := 9;
END_DATA_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_var_input_db_specific_modifier_parses():
    """VAR_INPUT DB_SPECIFIC ... END_VAR is accepted, including a per-variable
    pragma immediately following the modifier."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR_INPUT DB_SPECIFIC
        { S7_MLC := "MLC_56Q" }
        Speed : Time;
    END_VAR
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_struct_with_leading_pragma_parses():
    """A pragma directly after STRUCT (before the first field) parses,
    e.g. inside an array-of-struct element type."""
    source = """\
DATA_BLOCK "TestDB"
    VAR
        Rezept : Array[1..2] of STRUCT
            { S7_Access := "ReadOnly := External" }
            Speed : Real;
        END_STRUCT;
    END_VAR
END_DATA_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_pragma_after_variable_name_parses():
    """A pragma between the variable name and the colon (how TIA Portal
    exports variable attributes) parses and the declaration keeps its name,
    type and attribute, also for STRUCT members in a TYPE."""
    source = """\
FUNCTION_BLOCK "F"
 VAR_INPUT
  Start { ExternalAccessible := 'False'; ExternalVisible := 'False'; ExternalWritable := 'False'} : Bool;
  a { S7_SetPoint := 'True'} : Int;
 END_VAR
BEGIN
 ;
END_FUNCTION_BLOCK

TYPE "UDT_A"
VERSION : 0.1
   STRUCT
      Speed { S7_SetPoint := 'True'} : Real;
   END_STRUCT;
END_TYPE
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    decls = doc.blocks[0].var_sections[0].declarations
    assert [(d.name, d.type_name) for d in decls] == [("Start", "BOOL"), ("a", "INT")]
    assert decls[1].attribute == "{ S7_SetPoint := 'True'}"


def test_assignment_attempt_parses():
    """The assignment attempt operator "?=" (for references and VARIANT)
    parses like the other assignment operators."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        x : Int;
        y : Variant;
    END_VAR
    #x ?= #y;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.tree is not None
    assert len(list(doc.tree.find_data("assignment"))) == 1


def test_goto_and_jump_label_parse():
    """GOTO and the jump label it targets parse, including a label inside
    a nested statement list and one followed by an empty statement."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        x : Int;
    END_VAR
BEGIN
    IF #x > 0 THEN
        GOTO lbl;
    END_IF;
    #x := 2;
lbl: #x := 1;
    IF #x = 1 THEN
        GOTO done;
    END_IF;
    done: ;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.tree is not None
    gotos = [str(n.children[0]) for n in doc.tree.find_data("goto_stmt")]
    labels = [str(n.children[0]) for n in doc.tree.find_data("jump_label")]
    assert sorted(gotos) == ["done", "lbl"]
    assert sorted(labels) == ["done", "lbl"]
    assert len(list(doc.tree.find_data("assignment"))) == 2
    assert [d.name for s in doc.blocks[0].var_sections for d in s.declarations] == ["x"]


@pytest.mark.parametrize(
    "body",
    [
        "IF #x > 0 THEN #x := 1; ELSE: #x := 2; END_IF;",
        "END_IF: #x := 1;",
        "GOTO END_IF;",
        "goto end_if;",
        "END_NETWORK: #x := 1;",
    ],
)
def test_keyword_is_not_a_jump_label(body):
    """A statement keyword can't be a jump label or the target of a GOTO."""
    source = f"""\
FUNCTION_BLOCK "TestFB"
    VAR
        x : Int;
    END_VAR
BEGIN
    {body}
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics != []


def test_label_name_may_start_with_a_keyword():
    """Only whole keywords are excluded, "end_if_done" is a normal label."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        x : Int;
    END_VAR
BEGIN
    GOTO end_if_done;
    end_if_done: #x := 1;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.tree is not None
    assert [str(n.children[0]) for n in doc.tree.find_data("jump_label")] == ["end_if_done"]


@pytest.mark.parametrize(
    "keyword",
    ["END_IF", "END_CASE", "END_FOR", "END_WHILE", "END_REPEAT", "END_REGION", "END_NETWORK"],
)
def test_closing_keyword_is_not_a_variable(keyword):
    """A stray "END_IF;" is an error, not a variable used as a statement.

    Reading it as a variable also kept every IF inside a CASE open as a second
    interpretation, which made parsing quadratic in the number of branches."""
    source = f"""\
FUNCTION_BLOCK "TestFB"
    VAR
        x : Int;
    END_VAR
BEGIN
    #x := 1;
    {keyword};
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics != []


def test_variable_name_may_start_with_a_closing_keyword():
    """Only whole keywords are excluded, "end_if_done" is a normal variable."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        x : Int;
    END_VAR
BEGIN
    #x := end_if_done;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.tree is not None
    assert [str(n.children[0]) for n in doc.tree.find_data("ident_ref")] == ["end_if_done"]


def test_named_case_branches_with_nested_blocks():
    """Named branches that contain an IF or FOR block stay separate branches,
    and the names are not read as jump labels inside the previous block."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        x : Int;
        y : Int;
    END_VAR
BEGIN
    CASE #x OF
        C_A: IF #y = 1 THEN #y := 2; END_IF;
        C_B: FOR #y := 0 TO 3 DO #x := 1; END_FOR;
        C_C: IF #y = 3 THEN GOTO done; done: ; END_IF;
    END_CASE;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.tree is not None
    assert len(list(doc.tree.find_data("case_branch"))) == 3
    assert [str(n.children[0]) for n in doc.tree.find_data("jump_label")] == ["done"]


def test_case_label_name_is_not_taken_as_jump_label():
    """An unprefixed name before ":" inside CASE is still a new case branch,
    not a jump label at the end of the previous branch."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        x : Int;
        y : Int;
    END_VAR
BEGIN
    CASE #x OF
        1: #y := 1;
        C_A: #y := 2;
    END_CASE;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.tree is not None
    assert len(list(doc.tree.find_data("case_branch"))) == 2
    assert list(doc.tree.find_data("jump_label")) == []


def test_bit_access_member_parses():
    """Bit-select access on a WORD/DWORD tag (e.g. "myWord".%X0) parses."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Flag : Bool;
        Word_Value : Word;
    END_VAR
    #Flag := #Word_Value.%X0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def _parse_statements(body: str):
    return parse_scl(
        f"""\
FUNCTION_BLOCK "FB_Abs"
    VAR
        x : Int;
        db : DB_ANY;
    END_VAR
BEGIN
    {body}
END_FUNCTION_BLOCK
""",
        _SCL_URI,
    )


@pytest.mark.parametrize(
    "address",
    [
        "%MW10",
        "%M10.1",
        "%MX10.1",
        "%IB4",
        "%QD40",
        "%EW4",
        "%A1.0",
        "%IW2:P",
        "%Q0.7:P",
        "%DB1.DBW2",
        "%DB1.DBX0.0",
        "%DB1.DBB1",
        "%DB1.DBD4",
        "%db1.dbw2",
        "%DB1",
        "%T5",
        "%C3",
    ],
)
def test_absolute_address_parses(address):
    """An absolute address is one operand, usable on both sides of an assignment."""
    doc = _parse_statements(f"{address} := 5; #x := {address} + 1;")
    assert doc.diagnostics == []
    assert _var_names(doc.blocks[0]) == ["x", "db"]
    operands = [str(node.children[0]) for node in doc.tree.find_data("abs_address")]
    assert operands == [address, address]


def test_absolute_address_in_expressions_parses():
    """Addresses next to operators, brackets and call arguments."""
    doc = _parse_statements(
        """IF %M0.0 AND NOT %I0.1:P OR (%MW2 > 10) THEN
        "FC_Scale"(IN := %IW4, OUT => %MD20);
        "DB_Data".values[%MW6] := %MW8/2;
    END_IF;"""
    )
    assert doc.diagnostics == []


def test_absolute_address_in_db_any_parses():
    """A DB_ANY parameter takes the address inside the DB as a member."""
    doc = _parse_statements("#x := #db.%DBW2; #db.%DBX30.0 := TRUE;")
    assert doc.diagnostics == []


@pytest.mark.parametrize(
    "address",
    [
        pytest.param("%M10", id="bit-without-bit-number"),
        pytest.param("%M10.8", id="bit-number-out-of-range"),
        pytest.param("%MW10.1", id="word-with-bit-number"),
        pytest.param("%DB1.DBX0", id="db-bit-without-bit-number"),
        pytest.param("%MW", id="no-number"),
        pytest.param("%KW1", id="unknown-area"),
        pytest.param("%DBW2", id="db-address-without-db"),
    ],
)
def test_malformed_absolute_address_is_reported(address):
    """Catches: an address pattern loose enough to hide a typing mistake."""
    doc = _parse_statements(f"#x := {address};")
    assert len(_errors(doc)) == 1


@pytest.mark.parametrize("tag", ["#x", "#x[1]", '"DB_Data".status'])
@pytest.mark.parametrize("slice_", ["%X0", "%B1", "%W0", "%D0", "%x31", "%b1", "%w0", "%d0"])
def test_slice_access_parses(tag, slice_):
    """A bit, byte, word or double word slice can be read and written."""
    doc = _parse_statements(f"{tag}.{slice_} := 1; #x := {tag}.{slice_} + 1;")
    assert doc.diagnostics == []
    slices = [str(t) for t in doc.tree.scan_values(lambda t: t.type == "SLICE_ACCESS")]
    assert slices == [slice_, slice_]


def test_db_address_is_not_read_as_slice():
    """Catches: "%D" of a double word slice claiming the start of "%DBW2"."""
    doc = _parse_statements("#x := #db.%DBW2 + #x.%D0;")
    assert doc.diagnostics == []
    tokens = [
        (t.type, str(t))
        for t in doc.tree.scan_values(lambda t: t.type in ("DB_ADDRESS", "SLICE_ACCESS"))
    ]
    assert tokens == [("DB_ADDRESS", "%DBW2"), ("SLICE_ACCESS", "%D0")]


@pytest.mark.parametrize(
    "operand",
    [
        pytest.param("#x.%B", id="no-number"),
        pytest.param("#x.%L0", id="unknown-width"),
        pytest.param("#x.%B1x", id="text-after-number"),
        pytest.param("%B1", id="slice-without-tag"),
    ],
)
def test_malformed_slice_access_is_reported(operand):
    """Catches: a slice pattern loose enough to hide a typing mistake."""
    doc = _parse_statements(f"#x := {operand};")
    assert len(_errors(doc)) == 1


def test_dereference_snippet_from_issue_35_parses():
    """A dereferenced reference can be read and written; the declarations are kept."""
    source = """\
FUNCTION "FC_Ref" : Void
   VAR_INPUT
      source : REF_TO Int;
   END_VAR
   VAR_TEMP
      value : Int;
   END_VAR
BEGIN
   #value := #source^;
   #source^ := 5;
END_FUNCTION
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert _var_names(doc.blocks[0]) == ["source", "value"]
    assert len(list(doc.tree.find_data("dereference"))) == 2


@pytest.mark.parametrize(
    ("operand", "nodes"),
    [
        pytest.param("#ref^", ["dereference", "local_var"], id="plain"),
        pytest.param("#ref^.number", ["member_access", "dereference", "local_var"], id="member"),
        pytest.param("#ref^[1]", ["array_access", "dereference", "local_var"], id="index"),
        pytest.param(
            "#ref^[1].number",
            ["member_access", "array_access", "dereference", "local_var"],
            id="index-member",
        ),
    ],
)
def test_dereference_applies_before_what_follows_it(operand, nodes):
    """Catches: "^" binding to the whole operand instead of the reference before it.

    TIA Portal compiles each operand on both sides of an assignment.
    """
    doc = _parse_statements(f"{operand} := {operand};")
    assert doc.diagnostics == []
    (assignment,) = doc.tree.find_data("assignment")
    for side in (assignment.children[0], assignment.children[2]):
        # The operand of a postfix operator is always the first child.
        chain = []
        node = side
        while hasattr(node, "data"):
            chain.append(str(node.data))
            node = node.children[0]
        assert chain == nodes


def test_dereference_binds_tighter_than_operators():
    """Catches: "-#ref^ * 2" being read as "(-#ref)^ * 2"."""
    doc = _parse_statements("IF #ref^ > 3 THEN #x := -#ref^ * 2; END_IF;")
    assert doc.diagnostics == []
    (negation,) = doc.tree.find_data("unary_neg")
    assert negation.children[0].data == "dereference"


def test_dereference_of_assigned_reference_parses():
    """A reference made with REF() can be written through in the next statement."""
    doc = _parse_statements('#ref := REF("DB_Data".number); #ref^ := 7;')
    assert doc.diagnostics == []


@pytest.mark.parametrize(
    "expression",
    [
        pytest.param("^#ref", id="before-the-reference"),
        pytest.param("2 ^ 3", id="between-operands"),
    ],
)
def test_misplaced_dereference_is_reported(expression):
    """Catches: "^" accepted as a prefix or as a power operator (that is "**")."""
    doc = _parse_statements(f"#x := {expression};")
    assert len(_errors(doc)) == 1


def test_empty_statement_parses():
    """A bare semicolon with no expression (a no-op statement) parses,
    e.g. an intentionally-empty ELSIF branch."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Step : Int;
    END_VAR
    IF #Step = 1 THEN
        ;
    ELSIF #Step = 2 THEN
        #Step := 3;
    END_IF;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_end_region_trailing_title_parses():
    """TIA Portal sometimes re-echoes the title after END_REGION too
    (REGION Foo ... END_REGION Foo), not just after the opening REGION."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Speed : Int;
    END_VAR
    REGION Foo
        #Speed := 1;
    END_REGION Foo
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_identifier_may_start_with_umlaut():
    """An identifier whose first character is a German umlaut (e.g.
    "Änderungsstrecke") is a real, valid SCL identifier in TIA Portal, not
    just mid-word umlauts (already covered by the semantic-diagnostics fix
    in a separate PR)."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR_TEMP
        Änderungsstrecke : Real;
    END_VAR
    #Änderungsstrecke := 1.0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.blocks[0].var_sections[0].declarations[0].name == "Änderungsstrecke"


def test_quoted_ident_list_name_parses():
    """A quoted name in a variable declaration (needed when the name would
    be invalid unquoted, e.g. starting with a digit) parses, and the
    extracted declaration name has the surrounding quotes stripped."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        "1_PLC" : STRUCT
            Speed : Int;
        END_STRUCT;
    END_VAR
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.blocks[0].var_sections[0].declarations[0].name == "1_PLC"


def test_hash_quoted_local_var_parses():
    """A local/instance reference using #"quoted name" (needed when the
    name isn't a valid bare identifier, e.g. starts with a digit) parses,
    not just plain #identifier."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        "0.05Hz" : R_TRIG;
    END_VAR
    #"0.05Hz"(CLK := TRUE);
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_time_literal_with_decimal_fraction_parses():
    """A TIME literal with a fractional numeric component (e.g. T#1.5s) is
    accepted, not just whole-number components."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        TON_Test : TON_TIME;
    END_VAR
    #TON_Test(IN := TRUE, PT := T#1.5s);
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_function_string_return_type_is_extracted():
    """A FUNCTION returning String or WString keeps its return type, so hover
    and the outline show it like any other return type."""
    source = """\
FUNCTION "GetName" : String
    VAR_INPUT
        Id : Int;
    END_VAR
BEGIN
    #GetName := 'abc';
END_FUNCTION

FUNCTION "GetWName" : WString
BEGIN
    #GetWName := 'abc';
END_FUNCTION
"""
    doc = parse_scl(source, _SCL_URI)
    assert [b.return_type for b in doc.blocks] == ["STRING", "WSTRING"]


def test_qualified_type_ref_parses():
    """A dotted type reference (e.g. "_.Button" for a type nested under a
    namespace) parses as a type."""
    source = """\
FUNCTION "TestFC" : Void
    VAR_TEMP
        Button_Input : _.Button;
    END_VAR
END_FUNCTION
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


@pytest.mark.parametrize(
    ("type_ref", "type_name"),
    [
        ('Array[0..3] of "Nope"', "ARRAY OF Nope"),
        ("Array[0..3] of Nope", "ARRAY OF Nope"),
        ("Array[0..3] of DTL", "ARRAY OF DTL"),
        ('Array[0..1] of Array[0..1] of "Nope"', "ARRAY OF ARRAY OF Nope"),
        ('REF_TO Array[*] of "Nope"', "REF_TO ARRAY OF Nope"),
        ('Array[0..1] of REF_TO "Nope"', "ARRAY OF REF_TO Nope"),
        ("_.Button", "_.Button"),
        ('"Lib"."Button"', "Lib.Button"),
        ("Array[0..1] of _.Button", "ARRAY OF _.Button"),
        ("REF_TO _.Button", "REF_TO _.Button"),
    ],
)
def test_named_type_keeps_its_name(type_ref: str, type_name: str):
    """Named types stay readable inside arrays and references (issue #26)."""
    source = f"""\
FUNCTION_BLOCK "FB_Array"
    VAR
        v : {type_ref};
    END_VAR
BEGIN
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert doc.blocks[0].var_sections[0].declarations[0].type_name == type_name


def test_array_of_struct_type_parses():
    """STRUCT is reachable as an array element type ("Array[1..2] of STRUCT
    ... END_STRUCT"), not just as a direct var_decl type."""
    source = """\
DATA_BLOCK "TestDB"
    VAR
        Rezept : Array[1..2] of STRUCT
            Speed : Real;
        END_STRUCT;
    END_VAR
END_DATA_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


@pytest.mark.parametrize(
    ("type_ref", "expected"),
    [
        ("REF_TO Int", "REF_TO INT"),
        ("ref_to\n    Int", "REF_TO INT"),
        ('REF_TO "UDT1"', "REF_TO UDT1"),
        ("REF_TO MyType", "REF_TO MyType"),
        ("REF_TO Array[*] of Int", "REF_TO ARRAY OF INT"),
        ("REF_TO Array[0..3] of Int", "REF_TO ARRAY OF INT"),
        ("Array[*] of Int", "ARRAY OF INT"),
        ("Array[ * , * ] of Real", "ARRAY OF REAL"),
        # Not references: names that only start like the keyword.
        ("REF_TOInt", "REF_TOInt"),
        ("REF_TO_Buffer", "REF_TO_Buffer"),
    ],
)
def test_reference_and_open_array_declarations_parse(type_ref, expected):
    """REF_TO and Array[*] parameters keep their type, name and neighbours."""
    source = f"""\
FUNCTION "F" : Void
 VAR_IN_OUT
  p : {type_ref};
  q : Int;
 END_VAR
BEGIN
 ;
END_FUNCTION
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    decls = doc.blocks[0].var_sections[0].declarations
    assert [(d.name, d.type_name) for d in decls] == [("p", expected), ("q", "INT")]


def test_function_returning_reference_keeps_name_and_return_type():
    """A reference is also allowed as the return type of a function."""
    doc = parse_scl('FUNCTION "F" : REF_TO "UDT1"\nBEGIN\n ;\nEND_FUNCTION\n', _SCL_URI)
    assert doc.diagnostics == []
    assert (doc.blocks[0].name, doc.blocks[0].return_type) == ("F", "REF_TO UDT1")


def test_for_loop_with_hash_prefixed_counter_parses():
    """A FOR loop counter may be a local (#-prefixed) variable, not just a
    bare identifier, e.g. "FOR #i := 0 TO 3 DO"."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        i : Int;
    END_VAR
    FOR #i := 0 TO 3 DO
        ;
    END_FOR;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_region_with_leading_pragma_in_body_parses():
    """A pragma as the first thing inside a region body (before any real
    statement) parses, e.g. "REGION Foo { S7_MLC := ... } ... END_REGION"."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Speed : Int;
    END_VAR
    REGION Foo
        { S7_MLC := "MLC_4E9" }
        #Speed := 1;
    END_REGION
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_pragma_as_standalone_statement_parses():
    """A pragma appearing on its own between two ordinary statements (not
    tied to a block/network/region/var-decl) parses."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Speed : Int;
    END_VAR
    #Speed := 1;
    { S7_MLC := "MLC_4nf" }
    #Speed := 2;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_struct_literal_default_value_parses():
    """A struct-typed variable's default value may be a parenthesized
    named-value list, e.g. "x : TCON_IP_v4 := (ConnectionType := 19,
    LocalPort := 123);", not just a plain expression."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        statConParam : TCON_IP_v4 := (
            ConnectionType := 19,
            LocalPort := 123
        );
    END_VAR
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_array_literal_default_value_parses():
    """Catches: rejecting the bracketed initial values of an array variable,
    including the "count(value)" repeat factor, e.g. "[1, 2, 3]" or
    "[10(0)]"."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Setpoints : Array[1..3] of Int := [1, 2, 3];
        Buffer : Array[0..9] of Byte := [10(0)];
        Flags : Array[0..2] of Bool := [2(TRUE), FALSE];
    END_VAR
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    decls = doc.blocks[0].var_sections[0].declarations
    assert [d.name for d in decls] == ["Setpoints", "Buffer", "Flags"]
    assert all(d.has_default for d in decls)


def test_chained_assignment_parses():
    """A single statement may assign the same value to multiple targets,
    e.g. "a := b := c := FALSE;" (sets a, b, and c all to FALSE)."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        A : Bool;
        B : Bool;
        C : Bool;
    END_VAR
    #A := #B := #C := FALSE;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_hash_quoted_member_access_parses():
    """Member access where the member itself is a #-prefixed quoted name
    (e.g. "#Button.#"1"") parses, matching real exported code."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Flag : Bool;
    END_VAR
    #Flag := #Button.#"1";
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_hash_ident_member_access_parses():
    """Member access where the member itself is a plain #-prefixed local
    reference (e.g. "#Button.#Delete") parses."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Flag : Bool;
    END_VAR
    #Flag := #Button.#Delete;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_pragma_between_db_assign_lines_parses():
    """A pragma appearing standalone between db_assign lines in a DB body
    (not inside a code_body's stmt_list) parses."""
    source = """\
DATA_BLOCK "TestDB"
    VAR
        Speed : Int;
    END_VAR
    Speed := 1;
    { S7_MLC := "MLC_4nf" }
    Speed := 2;
END_DATA_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_empty_parens_default_initializer_parses():
    """An empty-parens default initializer (e.g. "Field := ();") parses,
    not just a parenthesized expression."""
    source = """\
DATA_BLOCK "TestDB"
    VAR
        Values : Array[0..3] of Int;
    END_VAR
    Values[1] := ();
END_DATA_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_short_word_typed_literal_parses():
    """The abbreviated "W#" prefix for a WORD-typed hex literal (e.g.
    "W#16#0") parses, not just the full "WORD#" prefix."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Value : Word;
    END_VAR
    #Value := W#16#0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


@pytest.mark.parametrize(
    ("type_name", "literal"),
    [
        ("REAL", "REAL#1.0"),
        ("LREAL", "LREAL#1.0"),
        ("STRING", "STRING#'x'"),
        ("WSTRING", "WSTRING#'x'"),
        ("CHAR", "CHAR#'a'"),
    ],
)
def test_typed_real_string_and_char_literals_parse(type_name, literal):
    source = f"""\
FUNCTION_BLOCK "TestFB"
    VAR
        Value : {type_name};
    END_VAR
    #Value := {literal};
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


@pytest.mark.parametrize(
    "literal",
    [
        pytest.param("'it$'s'", id="escaped-quote"),
        pytest.param("'$'Text$''", id="escaped-quote-at-both-ends"),
        pytest.param("'it''s'", id="doubled-quote"),
        pytest.param("'100$$'", id="escaped-dollar-before-closing-quote"),
        pytest.param("'$$$''", id="escaped-dollar-then-escaped-quote"),
        pytest.param("'a$Nb$$c$Td$27'", id="other-escapes"),
        pytest.param("''", id="empty"),
        pytest.param("STRING#'it$'s'", id="typed-string"),
        pytest.param("WSTRING#'100$$'", id="typed-wstring"),
        pytest.param("CHAR#'$''", id="typed-char"),
    ],
)
def test_string_escapes_parse(literal):
    """A "$" escapes the character after it, so "$'" does not end the string and
    "$$'" does. The second assignment catches a string that ends too late."""
    source = f"""\
FUNCTION_BLOCK "FB_Esc"
VAR
    s : String;
END_VAR
BEGIN
    #s := {literal};
    #s := 'next';
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    literals = [
        str(t) for t in doc.tree.scan_values(lambda v: v.type in ("STRING", "TYPED_STRING"))
    ]
    assert literals == [literal, "'next'"]


def test_escaped_quote_does_not_misplace_recovery():
    """Catches: the recovery scanner ending a string at an escaped quote, and
    taking a keyword in the rest of that string for the end of the block."""
    source = """\
FUNCTION_BLOCK "FB_A"
    VAR
        text : String;
        speed : Real;
    END_VAR
BEGIN
    #speed := REAL@1.0;
    #text := 'it$'s END_FUNCTION_BLOCK';
    #speed := REAL@2.0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert _var_names(doc.blocks[0]) == ["text", "speed"]
    assert len(_errors(doc)) == 1


def test_s5time_literal_parses():
    """An S5TIME duration literal, short "S5T#" or long "S5TIME#" prefix,
    parses like the other time literals."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Delay : S5Time := S5T#10s;
    END_VAR
    #Delay := S5TIME#2h46m30s;
    #Delay := s5t#1m_500ms;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_dtl_literal_parses():
    """A DTL# date-and-time literal (e.g. "DTL#1990-01-01-00:00:00") parses,
    not just the DT#/DATE_AND_TIME# variants."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Value : DTL;
    END_VAR
    #Value := DTL#1990-01-01-00:00:00;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


def test_time_literal_with_underscore_separators_parses():
    """Catches: rejecting the underscore IEC allows between the components of
    a duration, e.g. T#1h_30m or LT#1d_2h_3m_4s_5ms."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        delay : Time := T#1h_30m;
        longDelay : LTime;
    END_VAR
    #longDelay := LT#1d_2h_3m_4s_5ms;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []


@pytest.mark.parametrize(
    "literal",
    [
        pytest.param("T#1h__30m", id="doubled-underscore"),
        pytest.param("T#1h_", id="trailing-underscore"),
    ],
)
def test_malformed_time_literal_separator_is_reported(literal):
    doc = _parse_statements(f"#x := {literal};")
    assert len(_errors(doc)) == 1


# ---------------------------------------------------------------------------
# Error recovery: a syntax error inside a block's statement section must not
# discard that block's declarations. Without recovery the whole file drops to
# the regex fallback, which keeps only block names — hover, definition and
# completion then lose every local variable of the block.
# "REAL@1.0" is used as the bad statement only to trigger a statement-level
# syntax error; any invalid statement would do.
# ---------------------------------------------------------------------------


def _var_names(block) -> list[str]:
    return [d.name for s in block.var_sections for d in s.declarations]


def _errors(doc) -> list[tuple[int, int]]:
    return [
        (d.range.start.line, d.range.start.character) for d in doc.diagnostics if d.severity == 1
    ]


def test_statement_error_keeps_declarations_of_block():
    """Catches: a statement error wiping the block's VAR sections."""
    source = """\
FUNCTION_BLOCK "FB_A"
    VAR_INPUT
        start : Bool;
    END_VAR
    VAR
        speed : Real;
    END_VAR
BEGIN
    #speed := REAL@1.0;
    #speed := 2.0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert len(doc.blocks) == 1
    block = doc.blocks[0]
    assert block.name == "FB_A"
    assert _var_names(block) == ["start", "speed"]
    assert [d.type_name for s in block.var_sections for d in s.declarations] == ["BOOL", "REAL"]


def test_statement_error_still_reported_at_original_position():
    """Catches: recovery hiding the error or shifting its line/column."""
    source = """\
FUNCTION_BLOCK "FB_A"
    VAR
        speed : Real;
    END_VAR
BEGIN
    #speed := REAL@1.0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert _errors(doc) == [(5, 18)]


def test_recovered_declarations_keep_exact_positions():
    """Catches: recovery editing the text in a way that moves declaration ranges."""
    clean = """\
FUNCTION_BLOCK "FB_A"
    VAR
        speed : Real;
    END_VAR
BEGIN
    #speed := 1.0;
END_FUNCTION_BLOCK
"""
    broken = clean.replace("1.0;", "REAL@1.0;")
    good = parse_scl(clean, _SCL_URI).blocks[0]
    recovered = parse_scl(broken, _SCL_URI).blocks[0]
    assert recovered.var_sections == good.var_sections
    assert recovered.range.start == good.range.start


def test_statement_errors_in_two_blocks_are_both_recovered_and_reported():
    """Catches: recovery stopping after the first block, or reporting only one error."""
    source = """\
FUNCTION "FC_A" : Void
    VAR_INPUT
        a : Int;
    END_VAR
BEGIN
    #a := REAL@1.0;
END_FUNCTION

FUNCTION_BLOCK "FB_B"
    VAR
        b : Real;
    END_VAR
BEGIN
    #b := LREAL@2.0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert [b.name for b in doc.blocks] == ["FC_A", "FB_B"]
    assert [_var_names(b) for b in doc.blocks] == [["a"], ["b"]]
    assert _errors(doc) == [(5, 14), (13, 15)]


def test_statement_error_in_block_without_begin_is_recovered():
    """Catches: recovery depending on BEGIN, which TIA NETWORK-style exports omit."""
    source = """\
{ S7_Optimized := 'TRUE' }
FUNCTION_BLOCK "FB_A"
    VAR
        speed : Real;
    END_VAR
    { S7_Language := 'SCL' }
    NETWORK
        #speed := REAL@1.0;
    END_NETWORK
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert _var_names(doc.blocks[0]) == ["speed"]
    assert len(_errors(doc)) == 1


def test_block_keywords_in_comments_and_strings_do_not_misplace_recovery():
    """Catches: locating the statement section by keywords found inside comments,
    strings or pragmas instead of real code."""
    source = """\
FUNCTION_BLOCK "FB_A"
    VAR
        text : String;
        speed : Real;
    END_VAR
BEGIN
    #text := 'BEGIN END_VAR';
    #speed := REAL@1.0; // END_FUNCTION_BLOCK
    (* END_FUNCTION_BLOCK *)
    { note := 'END_FUNCTION_BLOCK' }
    #speed := 2.0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert _var_names(doc.blocks[0]) == ["text", "speed"]
    assert len(_errors(doc)) == 1


def test_declaration_error_is_not_recovered_into_partial_declarations():
    """Catches: blanking from an earlier END_VAR over a broken VAR section, which
    would silently return a block with that section missing."""
    source = """\
FUNCTION "FC_A" : Void
    VAR_INPUT
        a : Int;
    END_VAR
    VAR_IN_OUT
        p : Array[0..3] Int;
        q : Int;
    END_VAR
BEGIN
    ;
END_FUNCTION
"""
    doc = parse_scl(source, _SCL_URI)
    assert [b.name for b in doc.blocks] == ["FC_A"]
    assert doc.blocks[0].var_sections == []
    assert len(_errors(doc)) == 1


def test_hover_works_on_variable_in_block_with_statement_error():
    """Catches: recovery not reaching the features that users actually see."""
    from lsprotocol import types as lsp

    from s7_lsp.features.hover import get_hover
    from s7_lsp.semantic.symbol_table import SymbolTable

    source = """\
FUNCTION_BLOCK "FB_A"
    VAR
        speed : Real;
    END_VAR
BEGIN
    #speed := REAL@1.0;
    #speed := 2.0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    table = SymbolTable()
    table.add_from_document(_SCL_URI, doc.blocks)
    hover = get_hover(doc, lsp.Position(line=6, character=6), source, table)
    assert hover is not None
    assert "REAL" in hover.contents.value.upper()


def test_unrecoverable_error_is_reported_once():
    """Catches: a wrong END keyword (lark reports it at end of file) being
    "recovered" by blanking, or reported more than once."""
    source = """\
FUNCTION_BLOCK "FB_A"
    VAR
        x : Int;
    END_VAR
BEGIN
    #x := 1;
END_FUNCTION
"""
    doc = parse_scl(source, _SCL_URI)
    assert [b.name for b in doc.blocks] == ["FB_A"]
    assert len(_errors(doc)) == 1


def test_missing_end_keyword_does_not_swallow_next_block():
    """Catches: blanking from one block's bad statement to the next block's END
    keyword (FB_A has none), which would erase FB_B's header and declarations."""
    source = """\
FUNCTION_BLOCK "FB_A"
    VAR
        a : Int;
    END_VAR
BEGIN
    #a := REAL@1.0;

FUNCTION_BLOCK "FB_B"
    VAR
        b : Int;
    END_VAR
BEGIN
    #b := 1;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert sorted(b.name for b in doc.blocks) == ["FB_A", "FB_B"]
    assert len(_errors(doc)) == 1


_ERROR_BEFORE_ANY_BLOCK = """\
garbage
FUNCTION_BLOCK "FB_A"
BEGIN
    ;
END_FUNCTION_BLOCK
"""

_ERROR_IN_FIRST_VAR_SECTION = """\
FUNCTION "FC_A" : Void
    VAR_IN_OUT
        p : Array[0..3] Int;
    END_VAR
BEGIN
    ;
END_FUNCTION
"""


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(_ERROR_BEFORE_ANY_BLOCK, id="error-before-any-block"),
        pytest.param(_ERROR_IN_FIRST_VAR_SECTION, id="error-in-first-var-section"),
    ],
)
def test_error_outside_any_statement_section_falls_back(source):
    """Catches: treating an error that is not inside a statement section as
    recoverable (or crashing while looking for one)."""
    doc = parse_scl(source, _SCL_URI)
    assert len(doc.blocks) == 1
    assert doc.blocks[0].var_sections == []
    assert len(_errors(doc)) == 1


def test_keywords_in_region_titles_do_not_misplace_recovery():
    """Catches: taking a word in a free-text REGION title (here "Begin" and
    "Var") for the BEGIN / VAR keywords, which blocks or misplaces recovery."""
    source = """\
FUNCTION_BLOCK "FB_A"
    VAR
        speed : Real;
    END_VAR
BEGIN
    REGION Begin of cycle: reset Var values
        #speed := REAL@1.0;
    END_REGION Begin of cycle: reset Var values
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert _var_names(doc.blocks[0]) == ["speed"]
    assert len(_errors(doc)) == 1


@pytest.mark.parametrize(
    ("type_ref", "expected"),
    [
        ("String", "STRING"),
        ("String[20]", "STRING[20]"),
        ("wstring [ 5 ]", "WSTRING[5]"),
        ("String[MAX_LEN]", "STRING[MAX_LEN]"),
        ('String["MAX_LEN"]', 'STRING["MAX_LEN"]'),
        ("Array[0..3] of String[20]", "ARRAY OF STRING[20]"),
        # The parse tree drops operators, so a compound length is abbreviated
        # rather than shown wrongly (e.g. "-5" as "5").
        ("String[MAX_LEN + 1]", "STRING[...]"),
        ("String[-5]", "STRING[...]"),
    ],
)
def test_string_type_name_keeps_length(type_ref, expected):
    """The declared string length is preserved in the variable's type name."""
    source = f"""\
FUNCTION_BLOCK "FB_Str"
VAR
    name : {type_ref};
END_VAR
BEGIN
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, "file:///test.scl")
    assert doc.diagnostics == []
    assert doc.blocks[0].var_sections[0].declarations[0].type_name == expected


# ─── Comment sections ─────────────────────────────────────────


@pytest.mark.parametrize(
    "comment",
    [
        pytest.param("/* note */", id="single-line"),
        pytest.param("/* first line\n   second line */", id="multi-line"),
        pytest.param("/** boxed **/", id="extra-asterisks"),
        pytest.param("/**/", id="empty"),
        pytest.param("/* a (* b *) // c 'd */", id="other-comment-markers-inside"),
        pytest.param("(/* note */)", id="multilingual"),
        pytest.param("(/* a (* b *) // c */ d */)", id="multilingual-markers-inside"),
        pytest.param("(* note *)", id="parenthesis-asterisk"),
    ],
)
def test_comment_section_parses(comment):
    """Every SCL comment section form is skipped, and the code around it is kept."""
    source = f"""\
FUNCTION "F_T" : Void
VERSION : 0.1
   VAR_TEMP
      {comment}
      i : Int; {comment}
      j : Int;
   END_VAR

BEGIN
{comment}
#i := 1 {comment} + 2;
#j := #i / 2;
END_FUNCTION
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert _var_names(doc.blocks[0]) == ["i", "j"]


def test_code_between_two_comment_sections_is_not_swallowed():
    """Catches: a comment running on to the last "*/" instead of the first one,
    which would hide the statement error between the two comments."""
    source = """\
FUNCTION "F_T" : Void
BEGIN
/* one */
#i := REAL@1.0;
/* two */
END_FUNCTION
"""
    doc = parse_scl(source, _SCL_URI)
    assert [line for line, _ in _errors(doc)] == [3]


@pytest.mark.parametrize(
    "comment",
    [
        pytest.param("/* END_FUNCTION_BLOCK */", id="slash-asterisk"),
        pytest.param("(/* it's */ END_FUNCTION_BLOCK */)", id="multilingual"),
    ],
)
def test_block_keywords_in_slash_asterisk_comments_do_not_misplace_recovery(comment):
    """Catches: the recovery scanner not knowing a comment form the grammar accepts,
    and taking a keyword inside that comment for the end of the block."""
    source = f"""\
FUNCTION_BLOCK "FB_A"
    VAR
        speed : Real;
    END_VAR
BEGIN
    #speed := REAL@1.0;
    {comment}
    #speed := REAL@2.0;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert _var_names(doc.blocks[0]) == ["speed"]
    assert len(_errors(doc)) == 1


# LALR grammar: no conflicts, linear speed, and names that look like keywords


def test_grammar_has_no_conflicts(caplog):
    """Catches: a new rule that can be read in two ways. Lark resolves some of
    those silently by picking one reading, and only logs them in debug mode."""
    grammar = scl_parser._GRAMMAR_PATH.read_text(encoding="utf-8")
    previous_level = lark_logger.level
    lark_logger.addHandler(caplog.handler)
    lark_logger.setLevel(logging.DEBUG)
    try:
        Lark(grammar, parser="lalr", start="start", maybe_placeholders=False, debug=True)
    finally:
        lark_logger.removeHandler(caplog.handler)
        lark_logger.setLevel(previous_level)
    assert [r.getMessage() for r in caplog.records if "conflict" in r.getMessage()] == []


def test_large_block_parses_quickly():
    """Catches: parsing going back to seconds per 1,000 statements. It takes about
    0.4 s, and the Earley parser needed over 30 s, so the limit is generous."""
    body = "IF #x = 1 THEN #x := 2; ELSE #x := 3; END_IF;\n" * 1000
    start = time.perf_counter()
    doc = _parse_statements(body)
    elapsed = time.perf_counter() - start
    assert doc.diagnostics == []
    assert elapsed < 5


def test_keywords_are_allowed_as_names_where_no_keyword_fits():
    """Catches: "Type" or "Version" as a variable or member being read as a keyword."""
    source = """\
FUNCTION_BLOCK "TestFB"
    VAR
        Type : Int;
        Version : Int;
        Date : Date;
    END_VAR
BEGIN
    #x.Type := #x.Version;
    Type := 1;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert _var_names(doc.blocks[0]) == ["Type", "Version", "Date"]


def test_case_branches_hold_their_own_statements():
    """Catches: statements landing in the wrong branch when the flat list of a CASE
    is grouped, or ELSE being taken as part of the last branch."""
    doc = _parse_statements("""CASE #x OF
        1, 3..5: #x := 1; #x := 2;
        C_A: ;
        "DB".limit: #x := 3;
        ELSE #x := 4;
    END_CASE;""")
    assert doc.diagnostics == []
    (case,) = doc.tree.find_data("case_stmt")
    assert [str(c.data) for c in case.children] == [
        "local_var",
        *["case_branch"] * 3,
        "else_clause",
    ]
    bodies = [branch.children[-1] for branch in case.find_data("case_branch")]
    assert sorted(len(list(b.find_data("assignment"))) for b in bodies) == [0, 1, 2]
    first = case.children[1]
    assert [str(c.data) for c in first.children] == ["int_lit", "case_range", "stmt_list"]
    assert (first.meta.line, first.meta.end_line, first.meta.end_column) == (8, 8, 34)


def test_statement_before_first_case_label_is_an_error():
    doc = _parse_statements("CASE #x OF #x := 1; 1: ; END_CASE;")
    assert _errors(doc) != []


@pytest.mark.parametrize(
    "after",
    [
        pytest.param(";", id="semicolon"),
        pytest.param(" ;", id="space-semicolon"),
        pytest.param(" // done", id="comment"),
        pytest.param(" #x := 2;", id="assignment"),
        pytest.param(" IF; then what", id="title"),
    ],
)
def test_code_after_end_region_is_not_a_title(after):
    """Catches: the title pattern after END_REGION swallowing code on that line."""
    doc = _parse_statements(f"REGION Init\n#x := 1;\nEND_REGION{after}\n#x := 3;")
    assert doc.diagnostics == []
    expected = 3 if ":=" in after else 2
    assert len(list(doc.tree.find_data("assignment"))) == expected


def test_closing_keyword_on_the_end_region_line():
    doc = _parse_statements("IF #x = 1 THEN\nREGION Init\n#x := 1;\nEND_REGION END_IF;")
    assert doc.diagnostics == []


@pytest.mark.parametrize(
    ("section", "attributes"),
    [
        pytest.param("VAR { A := 'x' }\n a : Int;", [None], id="section"),
        pytest.param("VAR\n { A := 'x' } a : Int;", ["{ A := 'x' }"], id="variable"),
        pytest.param("VAR { A := 'x' } RETAIN\n a : Int;", [None], id="before-retain"),
        pytest.param("VAR { A := 'x' }\n { B := 'y' } a : Int;", ["{ B := 'y' }"], id="both"),
        pytest.param("VAR { A := 'x' }", [], id="empty-section"),
    ],
)
def test_pragma_belongs_to_section_or_variable(section, attributes):
    doc = parse_scl(f'FUNCTION_BLOCK "F"\n{section}\nEND_VAR\nEND_FUNCTION_BLOCK\n', _SCL_URI)
    assert doc.diagnostics == []
    decls = doc.blocks[0].var_sections[0].declarations
    assert [d.attribute for d in decls] == attributes


@pytest.mark.parametrize(
    "header",
    [
        pytest.param('"T"', id="quoted-type"),
        pytest.param("T", id="plain-type"),
        pytest.param(': "T"', id="colon"),
        pytest.param('{ A := 1 } "T"', id="pragma-type"),
        pytest.param("{ A := 1 }\nVERSION : 0.1\nVAR x : Int; END_VAR", id="pragma-version"),
        pytest.param("{ A := 1 }", id="pragma"),
        pytest.param("", id="nothing"),
    ],
)
@pytest.mark.parametrize("begin", ["BEGIN", ""])
def test_data_block_header_forms_parse(header, begin):
    source = f'DATA_BLOCK "D" {header}\n{begin}\nx := 1;\n"y".z[1] := -2;\nEND_DATA_BLOCK\n'
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert len(list(doc.tree.find_data("db_assign"))) == 2


# Forms found in real TIA Portal exports: NON_RETAIN after VERSION, and the fields in
# a STRUCT instead of a VAR section (issues #52 and #53).
_DB_VAR = "VAR\n    level : Int;\nEND_VAR"
_DB_STRUCT = "STRUCT\n    level : Int;\nEND_STRUCT;"


@pytest.mark.parametrize("pragma", ["", "{ S7_Optimized_Access := 'FALSE' }"])
@pytest.mark.parametrize("version", ["", "VERSION : 0.1"])
@pytest.mark.parametrize("retain", ["", "RETAIN", "NON_RETAIN"])
@pytest.mark.parametrize(
    ("declaration", "names"),
    [
        pytest.param(_DB_VAR, ["level"], id="var"),
        pytest.param(_DB_VAR.replace("VAR\n", "VAR RETAIN\n", 1), ["level"], id="var-retain"),
        pytest.param(_DB_STRUCT, ["level"], id="struct"),
        pytest.param(_DB_STRUCT.rstrip(";"), ["level"], id="struct-no-semicolon"),
        pytest.param('"MyUDT"', [], id="type"),
    ],
)
@pytest.mark.parametrize("body", ["BEGIN\n    level := 3;", "BEGIN", "level := 3;", ""])
def test_data_block_declaration_forms_parse(pragma, version, retain, declaration, names, body):
    header = "\n".join(part for part in (pragma, version, retain, declaration, body) if part)
    doc = parse_scl(f'DATA_BLOCK "RecipeDB"\n{header}\nEND_DATA_BLOCK\n', _SCL_URI)
    assert doc.diagnostics == []
    assert _var_names(doc.blocks[0]) == names
    assert len(list(doc.tree.find_data("db_assign"))) == body.count(":=")


@pytest.mark.parametrize("flags", ["READ_ONLY", "NON_RETAIN\nREAD_ONLY", "READ_ONLY\nNON_RETAIN"])
@pytest.mark.parametrize(
    ("declaration", "names"), [(_DB_VAR, ["level"]), (_DB_STRUCT, ["level"]), ('"MyUDT"', [])]
)
def test_read_only_data_block_parses(flags, declaration, names):
    source = f'DATA_BLOCK "D"\nVERSION : 0.1\n{flags}\n{declaration}\nBEGIN\nEND_DATA_BLOCK\n'
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert _var_names(doc.blocks[0]) == names


def test_data_block_struct_fields_reach_the_ast():
    """The snippet from issue #52, with the header lines of a real export."""
    source = """\
DATA_BLOCK "RecipeDB"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
NON_RETAIN
   STRUCT
      level : Int;
      motor : Struct
         speed : Real;
      END_STRUCT;
   END_STRUCT;
BEGIN
   level := 3;
END_DATA_BLOCK

FUNCTION_BLOCK "FB_Test"
   VAR
      x : Int;
   END_VAR
BEGIN
   #x := "RecipeDB".level;
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    db, fb = doc.blocks
    assert db.version == "0.1"
    (section,) = db.var_sections
    assert section.kind == VarSectionKind.VAR
    assert (section.range.start.line, section.range.end.line) == (4, 9)
    level, motor = section.declarations
    assert (level.name, level.type_name, level.range.start.line) == ("level", "INT", 5)
    assert [(f.name, f.type_name) for f in motor.fields] == [("speed", "REAL")]
    assert _var_names(fb) == ["x"]


def test_type_struct_is_not_a_var_section():
    """Catches: the STRUCT of a TYPE being listed twice, as fields and as a section."""
    doc = parse_scl('TYPE "T"\nSTRUCT\n    a : Int;\nEND_STRUCT;\nEND_TYPE\n', _SCL_URI)
    assert doc.blocks[0].var_sections == []
    assert [f.name for f in doc.blocks[0].fields] == ["a"]


# Header lines such as TITLE and AUTHOR (issue #56). The values are taken from real
# exports or made as awkward as the free text allows.
_HEADER_BLOCKS = {
    "fb": (
        'FUNCTION_BLOCK "B"',
        "VAR\n    x : Int;\nEND_VAR",
        "BEGIN\n    #x := 1;\nEND_FUNCTION_BLOCK",
    ),
    "fc": (
        'FUNCTION "B" : Void',
        "VAR_TEMP\n    x : Int;\nEND_VAR",
        "BEGIN\n    #x := 1;\nEND_FUNCTION",
    ),
    "ob": (
        'ORGANIZATION_BLOCK "B"',
        "VAR_TEMP\n    x : Int;\nEND_VAR",
        "BEGIN\n    #x := 1;\nEND_ORGANIZATION_BLOCK",
    ),
    "db-var": (
        'DATA_BLOCK "B"',
        "NON_RETAIN\nVAR\n    x : Int;\nEND_VAR",
        "BEGIN\n    x := 1;\nEND_DATA_BLOCK",
    ),
    "db-struct": (
        'DATA_BLOCK "B"',
        "STRUCT\n    x : Int;\nEND_STRUCT;",
        "BEGIN\n    x := 1;\nEND_DATA_BLOCK",
    ),
    "db-type": ('DATA_BLOCK "B"', '"T"', "BEGIN\n    x := 1;\nEND_DATA_BLOCK"),
    "type": ('TYPE "B"', "STRUCT\n    x : Int;\nEND_STRUCT;", "END_TYPE"),
}
_HEADER_PRAGMA = "{ S7_Optimized_Access := 'TRUE' }"


@pytest.mark.parametrize("block", _HEADER_BLOCKS)
@pytest.mark.parametrize("version", ["", "VERSION : 0.1"])
@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(("TITLE = Hello world",), id="title"),
        pytest.param(("AUTHOR : tester",), id="author"),
        pytest.param(("FAMILY : demo",), id="family"),
        pytest.param(("NAME : LGF_BitTest",), id="name"),
        pytest.param((_HEADER_PRAGMA, "AUTHOR : tester"), id="pragma-author"),
        pytest.param(("TITLE = Hello world", _HEADER_PRAGMA), id="title-pragma"),
        pytest.param(
            ("TITLE = Hello world", _HEADER_PRAGMA, "AUTHOR : tester", "FAMILY : demo"),
            id="issue-56",
        ),
        pytest.param(
            (
                "TITLE = Connection Parameters FOR TCON",
                _HEADER_PRAGMA,
                "AUTHOR : 'First Last'",
                "FAMILY : LGF // library",
                "NAME : '1'",
            ),
            id="all",
        ),
    ],
)
def test_header_lines_parse(block, version, lines):
    header, declaration, rest = _HEADER_BLOCKS[block]
    source = "\n".join(p for p in (header, *lines, version, declaration, rest) if p) + "\n"
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    (parsed,) = doc.blocks
    fields = [f.name for f in parsed.fields] if block == "type" else _var_names(parsed)
    assert fields == ([] if block == "db-type" else ["x"])
    assert parsed.version == ("0.1" if version else None)
    assert parsed.attribute == (_HEADER_PRAGMA if _HEADER_PRAGMA in lines else None)


@pytest.mark.parametrize(
    "title",
    [
        "TITLE =",
        "TITLE ='Check infinite values'",
        'TITLE = "Main Program Sweep (Cycle)"',
        "TITLE = Don't stop",
        "TITLE = UDT_FlowControl | vyen (* {",
        "title = Begin of FUNCTION",
    ],
)
def test_title_is_free_text(title):
    """The statement error also checks that the title doesn't disturb error recovery,
    e.g. by an apostrophe that is taken for the start of a string."""
    source = f"""\
FUNCTION_BLOCK "B"
{title}
VERSION : 0.1
VAR
    x : Int;
END_VAR
BEGIN
    #x := 1;
END_FUNCTION_BLOCK
// it's the end
"""
    assert parse_scl(source, _SCL_URI).diagnostics == []
    doc = parse_scl(source.replace("#x := 1;", "#x := := 1;"), _SCL_URI)
    assert [d.range.start.line for d in doc.diagnostics] == [7]
    assert _var_names(doc.blocks[0]) == ["x"]


@pytest.mark.parametrize("name", ["TITLE", "AUTHOR", "FAMILY", "NAME"])
def test_header_words_are_still_names_in_code(name):
    """Catches: a variable or jump label being swallowed as a header line. There is no
    BEGIN, so the first statement stands where a header line could."""
    source = f"""\
FUNCTION_BLOCK "B"
VERSION : 0.1
    {name}: #x := 1;
    {name} := 2;
    GOTO {name};
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source, _SCL_URI)
    assert doc.diagnostics == []
    assert len(list(doc.tree.find_data("jump_label"))) == 1
    assert len(list(doc.tree.find_data("assignment"))) == 2
    doc = parse_scl(source.replace(f"{name}: #x := 1;", f"{name} := 1;"), _SCL_URI)
    assert doc.diagnostics == []


def test_error_message_hides_internal_token_names():
    """Catches: "expected: ..., _HEADER_LINE" in a message shown to the user."""
    (diagnostic,) = parse_scl('TYPE "T"\nfoo\nEND_TYPE\n', _SCL_URI).diagnostics
    assert diagnostic.message.endswith("(expected: ATTRIBUTE, STRUCT, VERSION)")


def test_header_line_is_an_error_among_statements():
    source = 'FUNCTION_BLOCK "B"\nBEGIN\n    AUTHOR : tester\nEND_FUNCTION_BLOCK\n'
    assert parse_scl(source, _SCL_URI).diagnostics != []


def test_void_function_keeps_return_type():
    doc = parse_scl('FUNCTION "F" : Void\n#x := 1;\nEND_FUNCTION\n', _SCL_URI)
    assert doc.diagnostics == []
    assert doc.blocks[0].return_type == "Void"


@pytest.mark.parametrize(
    ("body", "position", "message"),
    [
        pytest.param(
            "#x := 1\n#x := 2;", (7, 0), "Unexpected token: '#x' (expected: ';')", id="semicolon"
        ),
        pytest.param(
            "IF #x\n#x := 2; END_IF;", (7, 0), "Unexpected token: '#x' (expected: THEN)", id="then"
        ),
        pytest.param("#x.", (7, 0), None, id="member-being-typed"),
        pytest.param("IF #x THEN #x := 1;", (7, 0), None, id="end-if"),
        pytest.param('"DB".run(', (7, 0), None, id="call-being-typed"),
    ],
)
def test_unfinished_statement_keeps_declarations(body, position, message):
    """Catches: code that is still being typed hiding the block's variables, which
    completion needs right then."""
    doc = _parse_statements(body)
    assert _errors(doc) == [position]
    assert _var_names(doc.blocks[0]) == ["x", "db"]
    if message is not None:
        assert doc.diagnostics[0].message == message


def test_missing_block_end_is_reported_at_end_of_file():
    doc = parse_scl('FUNCTION_BLOCK "F"\nBEGIN\n    #x := 1;\n', _SCL_URI)
    assert [d.message for d in doc.diagnostics] == ["Unexpected end of file"]
    assert _errors(doc) == [(2, 11)]
    assert [b.name for b in doc.blocks] == ["F"]


# ─── Structure fields (#44) ───────────────────────────────────


@pytest.mark.parametrize(
    ("prefix", "type_name"),
    [
        ("", "STRUCT"),
        ("Array[0..3] of ", "ARRAY OF STRUCT"),
        ("REF_TO ", "REF_TO STRUCT"),
        ("Array[0..3] of REF_TO ", "ARRAY OF REF_TO STRUCT"),
    ],
)
def test_inline_struct_keeps_its_fields(prefix: str, type_name: str):
    """The fields are stored on the variable, its type name stays the same."""
    source = f"""\
FUNCTION_BLOCK "FB"
VAR_INPUT
    data : {prefix}STRUCT
        speed : Int;
        a, b : STRUCT
            deep : "Motor";
        END_STRUCT;
    END_STRUCT;
    plain : Int;
END_VAR
BEGIN
END_FUNCTION_BLOCK
"""
    doc = parse_scl(source)
    assert doc.diagnostics == []
    data, plain = doc.blocks[0].var_sections[0].declarations
    assert data.type_name == type_name
    assert [(f.name, f.type_name) for f in data.fields] == [
        ("speed", "INT"),
        ("a", "STRUCT"),
        ("b", "STRUCT"),
    ]
    assert data.fields[0].range.start.line == 3
    assert data.fields[0].section_kind == VarSectionKind.VAR_INPUT
    for nested in data.fields[1:]:
        assert [(f.name, f.type_name) for f in nested.fields] == [("deep", "Motor")]
    assert plain.fields == []


def test_type_keeps_its_fields():
    """The fields of a TYPE are stored on the block, not as a VAR section."""
    source = """\
TYPE "Motor"
STRUCT
    speed : Int;
    limits : STRUCT
        high : Real;
    END_STRUCT;
END_STRUCT;
END_TYPE
"""
    doc = parse_scl(source)
    assert doc.diagnostics == []
    block = doc.blocks[0]
    assert block.var_sections == []
    assert [(f.name, f.type_name, f.range.start.line) for f in block.fields] == [
        ("speed", "INT", 2),
        ("limits", "STRUCT", 3),
    ]
    assert [f.name for f in block.fields[1].fields] == ["high"]
