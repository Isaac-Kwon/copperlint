"""Minimal s-expression tokenizer and parser for KiCad files. No dependencies, no I/O.

A parsed expression is a ``list`` whose first element is normally the head symbol; atoms are ``str``.
Quoted strings are ``QStr`` (a ``str`` subclass), so ``(net 3)`` (a number) and ``(net "3")`` (a name)
stay distinguishable. Parsing is iterative, so nesting depth is not limited by the Python stack.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TypeAlias

from copperlint import _native

Node: TypeAlias = "str | list[Node]"

_TOKEN = re.compile(r'\(|\)|"((?:[^"\\]|\\.)*)"|([^\s()"]+)', re.DOTALL)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}
_UNESCAPE = re.compile(r"\\(.)", re.DOTALL)


class SExprError(ValueError):
    """The text is not a well-formed s-expression."""


class QStr(str):
    """A quoted string atom."""

    __slots__ = ()


def _unescape(m: re.Match[str]) -> str:
    c = m.group(1)
    return _ESCAPES.get(c, "\\" + c)


def parse(text: str) -> list[Node]:
    """Parse one top-level expression (``(kicad_pcb ...)``) and return it as a list.

    Runs in the optional native module when it is built; a malformed text is declined there and parsed
    here, so errors (and their messages) come from this code only. Both build the same tree."""
    mod = _native.NATIVE
    if mod is not None:
        try:
            fast = mod.sexpr_parse(text, QStr)
        except _native.BAD_ARGUMENT:
            fast = None
        if fast is not None:
            return fast
    return parse_py(text)


def parse_py(text: str) -> list[Node]:
    """The pure-Python parser (the reference the native one is tested against)."""
    stack: list[list[Node]] = []
    root: list[Node] | None = None
    pos = 0
    n = len(text)
    finditer = _TOKEN.finditer
    for m in finditer(text):
        if m.start() != pos:
            gap = text[pos : m.start()]
            if not gap.isspace():
                raise SExprError(f"unexpected text at offset {pos}: {gap[:20]!r}")
        pos = m.end()
        tok = m.group(0)
        if tok == "(":
            new: list[Node] = []
            if stack:
                stack[-1].append(new)
            elif root is not None:
                raise SExprError("more than one top-level expression")
            stack.append(new)
        elif tok == ")":
            if not stack:
                raise SExprError(f"unbalanced ')' at offset {m.start()}")
            done = stack.pop()
            if not stack:
                root = done
        else:
            if not stack:
                raise SExprError(f"atom outside any list at offset {m.start()}")
            q = m.group(1)
            if q is not None:
                stack[-1].append(QStr(_UNESCAPE.sub(_unescape, q) if "\\" in q else q))
            else:
                stack[-1].append(m.group(2))
    if text[pos:n].strip():
        raise SExprError(f"unexpected text at offset {pos}")
    if stack:
        raise SExprError("unbalanced '(': unexpected end of input")
    if root is None:
        raise SExprError("empty input")
    return root


def head(node: Node) -> str:
    """Head symbol of a list, or ``""`` for an atom or an empty list."""
    if isinstance(node, list) and node and isinstance(node[0], str):
        return node[0]
    return ""


def lists(node: list[Node], name: str | None = None) -> Iterator[list[Node]]:
    """Child lists of ``node``, optionally only those with head ``name``."""
    for c in node:
        if isinstance(c, list) and (name is None or (c and c[0] == name)):
            yield c


def find(node: list[Node], name: str) -> list[Node] | None:
    """First child list with head ``name``."""
    for c in node:
        if isinstance(c, list) and c and c[0] == name:
            return c
    return None


def atoms(node: list[Node]) -> list[str]:
    """Atom children after the head."""
    return [c for c in node[1:] if isinstance(c, str)]


def arg(node: list[Node] | None, index: int = 0) -> str | None:
    """``index``-th atom after the head of ``node`` (``None`` when missing)."""
    if node is None:
        return None
    count = 0
    for c in node[1:]:
        if isinstance(c, str):
            if count == index:
                return c
            count += 1
    return None
