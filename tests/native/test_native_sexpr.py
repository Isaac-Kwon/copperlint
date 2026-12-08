"""The native s-expression parser builds the same tree as the Python one, and declines every malformed text
(so the Python parser raises its own error with its own message)."""

from __future__ import annotations

from typing import Any

import pytest

nat: Any = pytest.importorskip("copperlint_native")

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402
from native_support import both  # noqa: E402  # pyright: ignore[reportMissingImports]

from copperlint.io.kicad_file import sexpr  # noqa: E402
from copperlint.io.kicad_file.sexpr import QStr, SExprError, parse, parse_py  # noqa: E402

pytestmark = pytest.mark.native

# every whitespace character ``str.isspace`` knows, plus characters that are not whitespace but look odd
SPACES = [
    " ",
    "\t",
    "\n",
    "\r",
    "\x0b",
    "\x0c",
    "\x1c",
    "\x1d",
    "\x1e",
    "\x1f",
    "\x85",
    "\xa0",
    " ",
    " ",
    " ",
    " ",
    " ",
    " ",
    " ",
    "　",
]
NOT_SPACE = ["​", "﻿", "᠎", "\x00", "\x7f", "­", "é", "한", "𝄞", "\\", "'", ";", "#"]
ATOM_CHARS = [*"abcXYZ019.-+_:*/<>=!?,", *NOT_SPACE]


def _trees(depth: int = 3) -> st.SearchStrategy[str]:
    sp = st.lists(st.sampled_from(SPACES), max_size=3).map("".join)
    atom = st.lists(st.sampled_from(ATOM_CHARS), min_size=1, max_size=8).map("".join)
    esc = st.sampled_from(["\\n", "\\t", "\\r", "\\\\", '\\"', "\\x", "\\é", "\\ ", "\\\n"])
    plain = st.sampled_from([*"abc 1.", "(", ")", "\n", "é", " ", "한", "𝄞", "'"])
    quoted = st.lists(st.one_of(esc, plain), max_size=6).map(lambda xs: '"' + "".join(xs) + '"')
    leaf = st.one_of(atom, quoted)

    def lst(children: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
        return st.lists(st.tuples(sp, children), max_size=5).map(
            lambda items: "(" + "".join(a + b for a, b in items) + "".join(SPACES[:1]) + ")"
        )

    return st.recursive(leaf, lst, max_leaves=12 if depth else 1)


def _same(x: object, y: object) -> bool:
    stack = [(x, y)]
    while stack:
        a, b = stack.pop()
        if type(a) is not type(b):
            return False
        if isinstance(a, list):
            assert isinstance(b, list)
            if len(a) != len(b):
                return False
            stack.extend(zip(a, b, strict=True))
        elif a != b:
            return False
    return True


def _outcome(fn, text: str):  # type: ignore[no-untyped-def]
    try:
        return ("ok", fn(text))
    except SExprError as exc:
        return ("err", str(exc))


@settings(deadline=None)
@given(
    body=_trees(),
    lead=st.lists(st.sampled_from(SPACES), max_size=3).map("".join),
    tail=st.lists(st.sampled_from(SPACES), max_size=3).map("".join),
)
def test_well_formed_texts_give_the_same_tree(body: str, lead: str, tail: str) -> None:
    text = lead + "(root " + body + ")" + tail
    fast, slow = both(lambda: parse(text))
    assert _same(fast, slow)
    assert _same(nat.sexpr_parse(text, QStr), parse_py(text))


@settings(deadline=None)
@given(
    text=st.one_of(
        st.text(max_size=40),
        st.lists(st.sampled_from(["(", ")", " ", "a", '"', "\\", "1", "\n", "　"]), max_size=24).map("".join),
    )
)
def test_any_text_gives_the_same_tree_or_the_same_error(text: str) -> None:
    fast, slow = both(lambda: _outcome(parse, text))
    assert fast[0] == slow[0]
    if fast[0] == "ok":
        assert _same(fast[1], slow[1])
    else:
        assert fast[1] == slow[1]  # the message (with its offset) comes from the Python parser in both runs
        assert nat.sexpr_parse(text, QStr) is None


def test_lone_surrogates_fall_back() -> None:
    text = '(a "\ud800" b\udfff)'
    fast, slow = both(lambda: parse(text))
    assert _same(fast, slow)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "(",
        ")",
        "(a))",
        "(a)(b)",
        "(a) b",
        "a",
        '(a "unterminated)',
        '(a "x\\")',
        '(a "x\\',
        "(a (b (c)",
        '(a "q"b"r")',
    ],
)
def test_malformed_and_edge_texts(text: str) -> None:
    fast, slow = both(lambda: _outcome(parse, text))
    assert fast[0] == slow[0]
    if fast[0] == "err":
        assert fast == slow
        assert nat.sexpr_parse(text, QStr) is None
    else:
        assert _same(fast[1], slow[1])


def test_quoted_strings_stay_distinguishable_from_atoms() -> None:
    tree = parse('(net 3 "3" "a\\nb" x"y")')
    assert [type(v) for v in tree[1:]] == [str, QStr, QStr, str, QStr]
    assert tree[2:4] == ["3", "a\nb"]
    assert tree[1] == "3" and not isinstance(tree[1], QStr)


def test_deep_nesting_does_not_use_the_stack() -> None:
    n = 50_000
    text = "(" * n + ")" * n
    fast, slow = both(lambda: parse(text))
    depth = 0
    node = fast
    while node:
        node = node[0]
        depth += 1
    assert depth == n - 1 and slow is not None


def test_a_real_board_gives_the_same_tree() -> None:
    from pathlib import Path

    board = next(Path(__file__).resolve().parents[2].glob("fixtures/boards/*/*.kicad_pcb"))
    text = board.read_text(encoding="utf-8")
    assert _same(nat.sexpr_parse(text, QStr), sexpr.parse_py(text))
