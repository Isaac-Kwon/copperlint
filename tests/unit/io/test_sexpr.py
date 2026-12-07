import pytest

from copperlint.io.kicad_file.sexpr import QStr, SExprError, arg, atoms, find, head, lists, parse


def test_parse_nested_and_atoms() -> None:
    root = parse('(a (b 1 2.5) (c "x y" -3) d)')
    assert head(root) == "a"
    assert find(root, "b") == ["b", "1", "2.5"]
    assert arg(find(root, "b"), 1) == "2.5"
    assert atoms(root) == ["d"]
    assert [head(c) for c in lists(root)] == ["b", "c"]
    assert arg(find(root, "missing")) is None


def test_quoted_strings_are_distinguishable_and_unescaped() -> None:
    root = parse(r'(net "3" 3 "a \"q\" \ b" "")')
    a = root[1:]
    assert isinstance(a[0], QStr) and a[0] == "3"
    assert not isinstance(a[1], QStr)
    assert a[2] == 'a "q" ' + chr(92) + " b"
    assert a[3] == "" and isinstance(a[3], QStr)


def test_parens_inside_quotes_and_whitespace_variants() -> None:
    root = parse('(\r\n\t(p "a (b) c"\n)\t)')
    assert find(root, "p") == ["p", "a (b) c"]


def test_deep_nesting_does_not_hit_recursion_limit() -> None:
    depth = 5000
    root = parse("(" * depth + ")" * depth)
    assert isinstance(root, list)


@pytest.mark.parametrize("text", ["", "(a", "a)", "(a))", "(a) (b)", "foo", '(a "unterminated)', "(a) x"])
def test_malformed_input_raises(text: str) -> None:
    with pytest.raises(SExprError):
        parse(text)
