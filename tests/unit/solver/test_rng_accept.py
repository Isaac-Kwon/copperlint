"""The generator, the acceptance table and the rule that keeps transcendental functions out of the solver."""

import ast
from pathlib import Path

from copperlint.solver.place.accept import TABLE_SIZE, accept, neglog_table, table_digest
from copperlint.solver.rng import MASK64, Rng, splitmix64

SRC = Path(__file__).resolve().parents[3] / "src" / "copperlint" / "solver"

# Reference values: SplitMix64 from state 0 starts 0xE220A8397B1DCDAF, and xoshiro256** from the state
# (1, 2, 3, 4) starts 11520, 0, 1509978240, 1215971899390074240 (both from the authors' C reference).
# The seeded streams below were recorded once from this implementation.
SEED0 = [
    11091344671253066420,
    13793997310169335082,
    1900383378846508768,
    7684712102626143532,
    13521403990117723737,
    18442103541295991498,
    7788427924976520344,
    9881088229871127103,
]
SEED1 = [
    12966619160104079557,
    9600361134598540522,
    10590380919521690900,
    7218738570589545383,
    12860671823995680371,
    2648436617965840162,
    1310552918490157286,
    7031611932980406429,
]
TABLE_SHA256 = "1de6004f0de5523b2a27b4ff009707baa6cffd5407bf20e0613225dd02b89ea8"


def test_splitmix_reference() -> None:
    assert splitmix64(0)[1] == 0xE220A8397B1DCDAF


def test_xoshiro_reference_vector() -> None:
    r = Rng.from_state(1, 2, 3, 4)
    assert [r.next() for _ in range(4)] == [11520, 0, 1509978240, 1215971899390074240]


def test_seeded_streams_are_fixed() -> None:
    assert [Rng(0).next() for _ in range(1)] == SEED0[:1]
    r0, r1 = Rng(0), Rng(1)
    assert [r0.next() for _ in range(8)] == SEED0
    assert [r1.next() for _ in range(8)] == SEED1
    assert Rng(2**64).next() == SEED0[0]  # seed taken mod 2**64
    assert all(0 <= v <= MASK64 for v in SEED0)


def test_below_is_unbiased_on_three() -> None:
    r = Rng(7)
    counts = [0, 0, 0]
    for _ in range(30_000):
        counts[r.below(3)] += 1
    assert all(abs(c - 10_000) <= 200 for c in counts)  # +-2 %


def test_choice_index_follows_weights() -> None:
    r = Rng(3)
    hits = [0, 0, 0]
    for _ in range(10_000):
        hits[r.choice_index([1, 0, 3])] += 1
    assert hits[1] == 0 and 2300 < hits[0] < 2700


def test_neglog_table_digest_and_shape() -> None:
    t = neglog_table()
    assert len(t) == TABLE_SIZE
    assert all(a > b for a, b in zip(t, t[1:], strict=False))  # strictly decreasing in u
    assert abs(t[32767] - 0.6931471) < 1e-4  # about ln 2 near u = 1/2
    assert table_digest() == TABLE_SHA256


def test_accept_rule() -> None:
    assert accept(-1.0, 0.0, 0) and accept(0.0, 0.0, 0)
    assert not accept(1.0, 0.0, 65535)
    assert accept(1.0, 10.0, 0)  # -ln(u) is large for small u
    assert not accept(100.0, 1.0, 65535)  # -ln(u) is tiny for u near 1


BANNED = {
    "exp",
    "log",
    "log2",
    "log10",
    "log1p",
    "expm1",
    "pow",
    "sin",
    "cos",
    "tan",
    "atan",
    "atan2",
    "hypot",
}


def test_no_transcendental_names_in_solver() -> None:
    bad: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = None
            if isinstance(node, ast.Attribute):
                name = node.attr
            elif isinstance(node, ast.Name):
                name = node.id
            elif isinstance(node, ast.alias):
                name = node.name.split(".")[-1]
            if name in BANNED:
                bad.append(f"{path.name}:{getattr(node, 'lineno', 0)} {name}")
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
                for side in (node.left, node.right):
                    if isinstance(side, ast.Constant) and isinstance(side.value, float):
                        bad.append(f"{path.name}:{node.lineno} ** with a float operand")
    assert not bad, bad
