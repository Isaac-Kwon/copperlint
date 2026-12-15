"""The hand read on a synthetic board of 1000 parts built in code: pages stay within the MCP budget."""

from __future__ import annotations

import json
from pathlib import Path

from assembly_support import FAST
from pattern_board_builder import PadSpec, PartSpec, _footprint, _id, _num  # pyright: ignore[reportPrivateUsage]

from copperlint.daemon.board import BoardSession
from copperlint.daemon.jobs import JobRegistry

PARTS = 1000
GROUP = 120
PAGE_LIMIT = 6000


def board_text() -> str:
    parts: list[PartSpec] = []
    for i in range(PARTS):
        a, b = f"N{i}", f"N{i + 1}" if (i + 1) % GROUP else "GND"
        pads = (PadSpec("1", -0.8, 0, 0.8, 0.9, a), PadSpec("2", 0.8, 0, 0.8, 0.9, b))
        x, y = 5.0 + (i % 40) * 5.0, 5.0 + (i // 40) * 5.0
        parts.append(
            PartSpec(
                f"r{i}", f"R{i + 1}", "10k", "R_0603", f"/{_id(f'sym/{i}')}", "/", (1.2, 0.8), pads, x, y
            )
        )
    outline = (
        f"(gr_rect (start 0 0) (end {_num(210)} {_num(140)}) (stroke (width 0.1) (type default))"
        f' (fill no) (layer "Edge.Cuts") (uuid "{_id("outline")}"))\n'
    )
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A3")\n'
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user)'
        ' (31 "F.CrtYd" user "F.Courtyard") (35 "F.Fab" user))\n(setup)\n'
        + outline
        + "".join(_footprint(p) for p in parts)
        + ")\n"
    )


def test_a_hand_group_of_120_parts_pages_within_the_mcp_budget(tmp_path: Path) -> None:
    board = tmp_path / "big" / "big.kicad_pcb"
    board.parent.mkdir()
    board.write_text(board_text(), encoding="utf-8", newline="")
    s = BoardSession(
        "s7", "offline", emit=lambda t, d: None, data_dir=tmp_path / "data", tmp_dir=tmp_path / "run" / "tmp",
        options=FAST, board_path=board, job_registry=JobRegistry(),
    )  # fmt: skip
    try:
        assert s.propose_assembly({"start": "empty"}, "agent:t")["written"]
        members = [f"/{_id(f'sym/{i}')}" for i in range(GROUP)]
        ops = [
            {"op": "add", "id": "g1", "kind": "power", "members": members, "seed": members[0]},
            {"op": "set", "cluster": "g1", "fields": {"placement": "person"}},
        ]
        assert s.propose_assembly({"ops": ops}, "human:ui")["written"]
        first = s.get_assembly("hand", "g1", None, "agent:t", compact=True)
        seen: list[dict[str, object]] = []
        page, pages = first, 0
        while True:
            assert len(json.dumps(page, separators=(",", ":"), ensure_ascii=False)) <= PAGE_LIMIT
            seen += [r for r in page["rows"] if r["t"] == "m"]
            pages += 1
            cur = page["page"]["next_cursor"]
            if cur is None:
                break
            page = s.get_assembly("hand", "g1", cur, "agent:t", compact=True)
        assert len(seen) == GROUP and pages > 1
        refs = [str(r["ref"]) for r in seen]
        assert refs == sorted(refs, key=lambda r: int(r[1:]))
        window = s.get_assembly("hand", "g1", None, "human:ui")
        assert [r["ref"] for r in window["rows"] if r["t"] == "m"] == refs
        index = s.get_assembly("hand", None, None, "agent:t", compact=True)
        assert len(json.dumps(index, separators=(",", ":"))) <= PAGE_LIMIT
    finally:
        s.close()


def test_the_index_head_caps_the_open_list_with_many_open_groups(tmp_path: Path) -> None:
    board = tmp_path / "big" / "big.kicad_pcb"
    board.parent.mkdir()
    board.write_text(board_text(), encoding="utf-8", newline="")
    s = BoardSession(
        "s8", "offline", emit=lambda t, d: None, data_dir=tmp_path / "data", tmp_dir=tmp_path / "run" / "tmp",
        options=FAST, board_path=board, job_registry=JobRegistry(),
    )  # fmt: skip
    try:
        assert s.propose_assembly({"start": "empty"}, "agent:t")["written"]
        ops: list[dict[str, object]] = []
        count, size = 80, 10
        for g in range(count):
            members = [f"/{_id(f'sym/{g * size + j}')}" for j in range(size)]
            ops.append(
                {"op": "add", "id": f"group-with-a-long-identifier-{g:03d}", "kind": "power",
                 "members": members, "seed": members[0]}
            )  # fmt: skip
            ops.append({"op": "set", "cluster": f"group-with-a-long-identifier-{g:03d}",
                        "fields": {"placement": "person"}})  # fmt: skip
        assert s.propose_assembly({"ops": ops}, "human:ui")["written"]
        index = s.get_assembly("hand", None, None, "agent:t", compact=True)
        assert len(index["open"]) <= 8 and index["open_more"] == count - len(index["open"])
        assert len(json.dumps(index, separators=(",", ":"))) <= PAGE_LIMIT
    finally:
        s.close()
