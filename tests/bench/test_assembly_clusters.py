"""Bench: how much of each proposed leaf the human placed close to its seed (read-only, local corpus).

Reads boards from the git-ignored local corpus when it exists, prints one line per board and writes nothing.
No threshold yet: the numbers go into a review note, never into the repository.
"""

from __future__ import annotations

from math import isqrt
from pathlib import Path

import pytest

from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import part_area, propose_plan
from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import load_board

CORPUS = Path(__file__).resolve().parents[2] / "private" / "corpus"

pytestmark = pytest.mark.bench


@pytest.mark.skipif(not CORPUS.is_dir(), reason="no local corpus")
def test_leaf_members_sit_near_their_seed() -> None:
    boards = sorted(CORPUS.glob("**/*.kicad_pcb"))
    if not boards:
        pytest.skip("empty corpus")
    for path in boards:
        r = load_board(path)
        facts = extract_facts(r.static, r.routing, {}, {})
        d = propose_plan(r.static, facts, {}, DEFAULT, None, board_file=path.name)
        near = total = 0
        for c in d.doc["clusters"]:
            if c["kind"] == "block" or not c["seed"]:
                continue
            seed = r.static.index[c["seed"]["id"]]
            area = sum(part_area(r.static.footprints[r.static.index[m["id"]]]) for m in c["members"])
            radius = isqrt(area * DEFAULT.area_factor_permille // 1000) // 2
            sx, sy = int(r.placement.x[seed]), int(r.placement.y[seed])
            for m in c["members"]:
                row = r.static.index[m["id"]]
                if row == seed:
                    continue
                total += 1
                dx, dy = int(r.placement.x[row]) - sx, int(r.placement.y[row]) - sy
                near += dx * dx + dy * dy <= radius * radius
        print(f"{path.name}: clusters {len(d.doc['clusters'])}, members near seed {near}/{total}")
