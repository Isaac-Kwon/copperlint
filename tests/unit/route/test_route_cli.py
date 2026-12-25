"""``copperlint route`` without KiCad: it writes only the copy and the result (and a rules file when a join
asks for one), leaves the input alone, refuses unsafe targets and gives the same bytes twice."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from route_cli_support import board_text

from copperlint.cli import main
from copperlint.core.model import Track, Via
from copperlint.io.kicad_file.kicad_cli import ENV_VAR, DrcRun
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import PipelineError
from copperlint.routing import _prune_dangling, route_file  # pyright: ignore[reportPrivateUsage]
from copperlint.rules.report import body_hash
from copperlint.solver.route import RouteOptions

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = json.loads((ROOT / "schemas" / "route.schema.json").read_text(encoding="utf-8"))


def _valid(doc: dict[str, Any]) -> None:
    Draft202012Validator.check_schema(SCHEMA)
    errors = sorted(Draft202012Validator(SCHEMA, format_checker=FormatChecker()).iter_errors(doc), key=str)
    assert not errors, "\n".join(f"{list(e.absolute_path)}: {e.message}" for e in errors)


@pytest.fixture(autouse=True)
def no_kicad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "missing" / "kicad-cli.exe"))


@pytest.fixture
def src(tmp_path: Path) -> Path:
    d = tmp_path / "in"
    d.mkdir()
    p = d / "board.kicad_pcb"
    p.write_bytes(board_text().encode("utf-8"))
    return p


def test_writes_only_the_copy_and_the_result(src: Path, tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    before = (src.read_bytes(), src.stat().st_mtime_ns)
    res = route_file(src, out_dir / "a.kicad_pcb")
    assert (src.read_bytes(), src.stat().st_mtime_ns) == before
    assert list(src.parent.iterdir()) == [src]
    assert sorted(p.name for p in out_dir.iterdir()) == ["a.kicad_pcb", "a.kicad_pcb.route.json"]
    assert res.dru_path is None
    _valid(res.result)
    b = res.result["body"]
    nets = {n["net"]: n for n in b["nets"]}
    assert nets["GND"]["method"] == "pour" and nets["GND"]["status"] == "poured_unverified"
    assert nets["SIG"]["status"] == "routed" and nets["VCC"]["status"] == "routed"
    assert b["counts"]["joins"] == {"thermal": 0, "solid": 0, "trace": 2}
    back = parse_board(res.text)
    assert [z.name for z in back.routing.zones] == ["copperlint:pour:GND:B.Cu"]
    assert len(back.routing.tracks) == b["counts"]["tracks"]
    assert len(back.routing.vias) == b["counts"]["vias"]

    # the same input routed again to the same file name in another folder gives the same bytes (the body
    # records the output names, so the second run keeps the name)
    other = tmp_path / "out2"
    other.mkdir()
    again = route_file(src, other / "a.kicad_pcb")
    assert again.text == res.text
    assert again.result["body"] == res.result["body"]
    assert again.result["envelope"]["body_hash"] == res.result["envelope"]["body_hash"]


def test_a_solid_join_writes_the_rules_file(src: Path, tmp_path: Path) -> None:
    intent = tmp_path / "intent.yaml"
    entry = {
        "id": "main",
        "scope": {"nets": "all"},
        "joins": [{"pad": "R2.2", "join": "solid", "reason": "carries the return current"}],
        "provenance": {"by": "human"},
        "status": "approved",
    }
    intent.write_text(
        yaml.safe_dump({"schema": "copperlint/intent@0", "project": {"name": "t"}, "routing": [entry]}),
        encoding="utf-8",
    )
    options = RouteOptions(pour_layers=("F.Cu",))
    res = route_file(src, tmp_path / "o.kicad_pcb", intent=intent, options=options)
    assert res.dru_path is not None and res.dru_path == tmp_path / "o.kicad_dru"
    rules = res.dru_path.read_text(encoding="utf-8")
    assert "A.Reference == 'R2' && A.Pad_Number == '2'" in rules
    assert "(constraint zone_connection solid)" in rules
    assert "(constraint min_resolved_spokes 2)" in rules
    assert res.result["body"]["counts"]["joins"]["solid"] == 1


def test_refuses_unsafe_targets(src: Path, tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="input board"):
        route_file(src, src)
    out = tmp_path / "o.kicad_pcb"
    out.write_text("x", encoding="utf-8")
    with pytest.raises(PipelineError, match="--overwrite-copy"):
        route_file(src, out)
    with pytest.raises(PipelineError, match="private"):
        route_file(src, ROOT / "private" / "o.kicad_pcb")
    with pytest.raises(PipelineError, match="kicad_dru"):
        route_file(src, src.with_suffix(".copy"))


def test_command_line(src: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "c.kicad_pcb"
    assert main(["route", str(src), "-o", str(out), "--nets", "SIG", "--no-refill", "--lint"]) == 0
    assert "routed 1 of 1 connections" in capsys.readouterr().out
    assert main(["route", str(src), "-o", str(tmp_path / "d.kicad_pcb"), "--nets", "NOPE"]) == 2


def test_with_two_pour_layers_surface_pads_still_drop_to_the_plane(src: Path, tmp_path: Path) -> None:
    """A front pour is cut up by tracks, so it alone does not count as joining a pad."""
    options = RouteOptions(pour_layers=("F.Cu", "B.Cu"))
    res = route_file(src, tmp_path / "o.kicad_pcb", options=options)
    back = parse_board(res.text)
    assert len([v for v in back.routing.vias if v.net == "GND"]) == 2  # R2.2 and R3.2


def test_the_result_file_cannot_replace_project_or_existing_files(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "o.kicad_pcb"
    for name in ("board.kicad_pro", "board.kicad_dru", "board.kicad_prl", "other.kicad_sch"):
        sibling = src.parent / name
        sibling.write_text("{}", encoding="utf-8")
        with pytest.raises(PipelineError, match="input board's project"):
            route_file(src, out, result_path=sibling, overwrite_copy=True)
        assert sibling.read_text(encoding="utf-8") == "{}"
        sibling.unlink()
    notes = tmp_path / "notes.txt"
    notes.write_text("keep", encoding="utf-8")
    with pytest.raises(PipelineError, match="--overwrite-copy"):
        route_file(src, out, result_path=notes)
    assert notes.read_text(encoding="utf-8") == "keep" and not out.exists()


def test_a_dangling_via_goes_with_its_stub() -> None:
    stub = Track((0, 0), (1_000_000, 0), 200_000, "F.Cu", "GND", "stub")
    other = Track((0, 0), (0, 1_000_000), 200_000, "F.Cu", "SIG", "other")
    drop = Via((1_000_000, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), net="GND", uuid="drop")

    def report(kind: str, uid: str) -> dict[str, Any]:
        return {"violations": [{"type": kind, "items": [{"uuid": uid}]}]}

    # the second finding names a track that is not one of the new items, so it stays
    rounds = iter([report("track_dangling", "stub"), report("track_dangling", "of-the-input")])
    calls: list[tuple[int, int]] = []

    def refill(tracks: Sequence[Track], vias: Sequence[Via]) -> tuple[str, dict[str, Any]]:
        calls.append((len(tracks), len(vias)))
        return f"round {len(calls)}", next(rounds)

    text, _, tracks, vias = _prune_dangling(
        refill, "first", report("via_dangling", "drop"), [stub, other], [drop]
    )
    assert calls == [(2, 0), (1, 0)]
    assert (text, tracks, vias) == ("round 2", [other], [])


def _hash_of(src: Path, out_dir: Path, **kw: Any) -> str:
    out_dir.mkdir()
    res = route_file(src, out_dir / "out.kicad_pcb", **kw)
    return res.result["envelope"]["body_hash"]


def test_body_hash_moves_with_fab_and_project(src: Path, tmp_path: Path) -> None:
    base = _hash_of(src, tmp_path / "base")
    assert _hash_of(src, tmp_path / "again") == base
    assert _hash_of(src, tmp_path / "fab_a", fab="jlcpcb_2l_standard") != _hash_of(
        src, tmp_path / "fab_b", fab="jlcpcb_4l_standard"
    )
    src.with_suffix(".kicad_pro").write_text(
        json.dumps({"net_settings": {"classes": [{"name": "Default", "track_width": 0.3}]}}), encoding="utf-8"
    )
    assert _hash_of(src, tmp_path / "pro") != base


def test_units_are_recorded_per_stage(src: Path, tmp_path: Path) -> None:
    res = route_file(src, tmp_path / "u.kicad_pcb", options=RouteOptions(budget=0))
    _valid(res.result)
    b = res.result["body"]
    units = b["stats"]["units"]
    assert list(units) == ["negotiate", "legal", "ripup", "retry", "joins"]
    assert sum(units.values()) - units["joins"] == b["stats"]["expansions_used"]
    assert b["params"]["units"] == b["params"]["budget"] == 0
    split = res.result["envelope"]["wall_split"]
    assert split["route_s"] >= 0 and split["kicad_s"] == 0


def test_units_option_is_the_budget(src: Path, tmp_path: Path) -> None:
    # the same copy name in two folders: the body records the output names
    (tmp_path / "units").mkdir()
    (tmp_path / "budget").mkdir()
    a, b = tmp_path / "units" / "a.kicad_pcb", tmp_path / "budget" / "a.kicad_pcb"
    args = ["route", str(src), "--nets", "SIG", "--no-refill"]
    assert main([*args, "-o", str(a), "--units", "500000"]) == 0
    assert main([*args, "-o", str(b), "--budget", "500000"]) == 0
    da = json.loads(a.with_name(a.name + ".route.json").read_text(encoding="utf-8"))
    db = json.loads(b.with_name(b.name + ".route.json").read_text(encoding="utf-8"))
    _valid(da)
    assert da["body"]["params"]["units"] == 500000
    assert da["envelope"]["body_hash"] == db["envelope"]["body_hash"]


def test_route_file_keeps_the_options_of_the_caller(src: Path, tmp_path: Path) -> None:
    """``route_file`` takes the via sizes from the project and keeps every other option: ``units`` is the
    budget, the stage shares reach the router and ``trace_only`` routes the poured net with tracks."""
    options = RouteOptions(units=12345, shares={"negotiate": 0})
    res = route_file(src, tmp_path / "u.kicad_pcb", options=options)
    b = res.result["body"]
    assert b["params"]["units"] == b["params"]["budget"] == 12345
    assert b["stats"]["units"]["negotiate"] == 0
    trace = route_file(src, tmp_path / "t.kicad_pcb", options=RouteOptions(trace_only=True))
    nets = {n["net"]: n for n in trace.result["body"]["nets"]}
    assert nets["GND"]["method"] == "trace"


def test_zones_with_no_partition_change_nothing(src: Path, tmp_path: Path) -> None:
    """A board without partitions builds no zone: ``--zones wall`` gives the bytes of ``--zones off``, with
    no zone field in the result (same copy name: the result names its copy)."""
    docs = []
    for mode in ("off", "wall"):
        (tmp_path / mode).mkdir()
        out = tmp_path / mode / "z.kicad_pcb"
        assert main(["route", str(src), "-o", str(out), "--no-refill", "--zones", mode]) == 0
        docs.append(
            (out.read_bytes(), json.loads(out.with_name(out.name + ".route.json").read_text("utf-8")))
        )
    (copy_a, doc_a), (copy_b, doc_b) = docs
    _valid(doc_b)
    assert copy_a == copy_b
    assert doc_a["envelope"]["body_hash"] == doc_b["envelope"]["body_hash"]
    assert "partition_zones" not in doc_b["body"] and "zone_relaxed" not in doc_b["body"]["stats"]
    with pytest.raises(ValueError, match="one of off, cost, wall"):
        RouteOptions(zones="maybe")


def test_the_yield_option_reaches_the_zones_and_the_result(src: Path, tmp_path: Path) -> None:
    """``--yield`` with a built zone: the result records the order, lists the relaxed connections with their
    cause and counts them per net, and validates; without the option the intent's value (else
    ``analog_first``) is used; an unknown order is a usage error."""
    by = {"by": "human"}
    part = {"ground_policy": "solid_partitioned", "provenance": by, "status": "approved"}
    intent = {
        "schema": "copperlint/intent@0",
        "project": {"name": "t"},
        "partitions": [
            {
                "id": "ANA",
                "kind": "analog",
                "components": ["R1"],
                "region_mm": [[2, 2], [10, 2], [10, 8], [2, 8]],
            }
            | part,
            {"id": "DIG", "kind": "digital", "components": ["R2", "R3"]} | part,
        ],
    }
    path = tmp_path / "intent.yaml"
    path.write_text(yaml.safe_dump(intent), encoding="utf-8")
    seen: dict[str | None, str] = {}
    for order in ("off", "faster", None):
        out = tmp_path / str(order) / "z.kicad_pcb"
        out.parent.mkdir()
        args = ["route", str(src), "-o", str(out), "--no-refill", "--zones", "wall", "--intent", str(path)]
        assert main(args + ([] if order is None else ["--yield", order])) == 0
        doc = json.loads(out.with_name(out.name + ".route.json").read_text("utf-8"))
        _valid(doc)
        pz = doc["body"]["partition_zones"]
        seen[order] = pz["yield_by_speed"]
        assert pz["per_net"] == [] and pz["relaxed"] == []
    assert seen == {"off": "off", "faster": "faster", None: "analog_first"}
    assert main(["route", str(src), "-o", str(tmp_path / "x.kicad_pcb"), "--yield", "sideways"]) == 2


class _FakeRefill:
    """Stands in for kicad-cli: the refill returns the board text as it is, with an empty DRC report that
    names ``version`` as the KiCad version."""

    def __init__(self, version: str) -> None:
        self.version = version

    def refill_drc(self, text: str, **_: Any) -> tuple[str, DrcRun]:
        return text, DrcRun({"kicad_version": self.version, "violations": [], "unconnected_items": []}, 0, "")


def test_body_hash_moves_with_the_refill_version(
    src: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two routes of one board that differ only in the KiCad version of the refill have different body hashes;
    the same version gives the same hash."""
    import copperlint.routing as routing

    def routed(name: str, version: str) -> dict[str, Any]:
        monkeypatch.setattr(routing, "_cli", lambda: _FakeRefill(version))
        out_dir = tmp_path / name
        out_dir.mkdir()
        return route_file(src, out_dir / "out.kicad_pcb").result

    one, same, other = routed("a", "9.0.1"), routed("b", "9.0.1"), routed("c", "9.0.2")
    assert one["body"]["refill"] == {"kicad_version": "9.0.1"}
    assert other["body"]["refill"] == {"kicad_version": "9.0.2"}
    assert {**one["body"], "refill": None} == {**other["body"], "refill": None}  # nothing else differs
    assert one["envelope"]["body_hash"] == same["envelope"]["body_hash"] == body_hash(one["body"])
    assert other["envelope"]["body_hash"] != one["envelope"]["body_hash"]
