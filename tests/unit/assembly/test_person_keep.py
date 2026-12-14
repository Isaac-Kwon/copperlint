"""A replace keeps what a person made (``edits.keep_person``)."""

from __future__ import annotations

from typing import Any

from copperlint.intent.assembly import model
from copperlint.intent.assembly.edits import keep_person

from .boards import build, cap, ic


def _static() -> Any:
    parts = [ic(f"U{i}", [f"V{i}"]) for i in range(1, 5)] + [cap("C2", "V2")]
    return build(parts)[0]


def _doc(static: Any, *clusters: tuple[str, str | None, str, list[str]]) -> dict[str, Any]:
    """``(id, parent, origin, refs)``; a cluster without refs is a block, else seeded by its first."""
    key = {f.ref: f.key for f in static.footprints}
    out = [
        {
            "id": cid, "parent": parent, "kind": "block" if not refs else "digital", "origin": origin,
            "seed": {"id": key[refs[0]]} if refs else None, "members": [{"id": key[r]} for r in refs],
        }
        for cid, parent, origin, refs in clusters
    ]  # fmt: skip
    return model.normalize(
        {"schema": model.SCHEMA, "board": {"file": "b.kicad_pcb"}, "clusters": out}, static
    )


def _by(doc: dict[str, Any]) -> dict[str, tuple[str | None, list[str]]]:
    return {c["id"]: (c["parent"], sorted(m["ref"] for m in c["members"])) for c in doc["clusters"]}


def test_person_clusters_survive_a_replace() -> None:
    static = _static()
    old = _doc(
        static,
        ("blk", None, "planner", []),
        ("p1", "blk", "person", ["U2", "C2"]),
        ("p2", None, "person", ["U3"]),
    )
    new = _doc(
        static,
        ("blk", None, "planner", []),
        ("n1", "blk", "planner", ["U2", "U1"]),
        ("n2", None, "planner", ["U3"]),
        ("p2", None, "planner", ["U4"]),
    )
    out, report = keep_person(old, new, static)
    by = _by(out)
    assert by["p1"] == ("blk", ["C2", "U2"]) and by["p2"] == (None, ["U3"])
    assert by["n1"] == ("blk", ["U1"]) and "n2" not in by
    assert next(c for c in out["clusters"] if c["id"] == "n1")["seed"]["ref"] == "U1"
    assert sorted(report["clusters"]) == ["p1", "p2"] and report["parts"] == 3
    assert report["loosened"] == ["U4"] and report["dropped_new"] == ["p2"]
    assert report["dissolved"] == ["n2"]


def test_a_missing_parent_leaves_the_cluster_at_the_top_and_no_person_means_no_report() -> None:
    static = _static()
    old = _doc(static, ("blk", None, "planner", []), ("p1", "blk", "person", ["U2"]))
    new = _doc(static, ("n1", None, "planner", ["U1"]))
    assert _by(keep_person(old, new, static)[0])["p1"] == (None, ["U2"])
    assert keep_person(new, old, static)[1] == {}
