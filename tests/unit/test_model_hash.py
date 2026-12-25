import ast
import dataclasses
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from copperlint.core import model as m
from copperlint.core.units import CoordinateBoundError

CORE_DIR = Path(m.__file__).parent


def rect(x0: int, y0: int, x1: int, y1: int) -> m.Polygon:
    return m.Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]))


def make_static() -> m.BoardStatic:
    c10 = m.Footprint(
        ref="C10",
        fp_uuid="9b0f3e11-0000-4000-8000-000000000010",
        lib_id="Capacitor_SMD:C_0402_1005Metric",
        symbol_path="/5d1e7c2a-0000-4000-8000-000000000010",
        package_class="chip_0402",
        height=550_000,
        pads=(
            m.Pad(
                "1",
                m.PadKind.SMD,
                m.PadShape.ROUNDRECT,
                (-480_000, 0),
                0,
                (560_000, 620_000),
                ("F.Cu", "F.Mask", "F.Paste"),
                net="+3V3",
                roundrect_ratio_ppm=250_000,
            ),
            m.Pad(
                "2",
                m.PadKind.SMD,
                m.PadShape.ROUNDRECT,
                (480_000, 0),
                0,
                (560_000, 620_000),
                ("F.Cu", "F.Mask", "F.Paste"),
                net="GND",
                roundrect_ratio_ppm=250_000,
            ),
        ),
        courtyard_mount=(rect(-910_000, -460_000, 910_000, 460_000),),
        fields=(("Reference", "C10"), ("Value", "100n")),
        attributes=("smd",),
        model_path="${KICAD9_3DMODEL_DIR}/Capacitor_SMD.3dshapes/C_0402_1005Metric.wrl",
    )
    h1 = m.Footprint(
        ref="H1",
        fp_uuid="9b0f3e11-0000-4000-8000-000000000101",
        lib_id="MountingHole:MountingHole_3.2mm_M3",
        pads=(
            m.Pad(
                "",
                m.PadKind.NPTH,
                m.PadShape.CIRCLE,
                (0, 0),
                0,
                (3_200_000, 3_200_000),
                ("*.Cu", "*.Mask"),
                drill=(3_200_000, 3_200_000),
            ),
        ),
        courtyard_mount=(rect(-3_450_000, -3_450_000, 3_450_000, 3_450_000),),
        courtyard_opposite=(rect(-3_450_000, -3_450_000, 3_450_000, 3_450_000),),
        attributes=("board_only", "exclude_from_bom", "exclude_from_pos_files"),
    )
    stack = m.StackUp(
        layers=(
            m.StackLayer("F.Cu", "copper", 35_000),
            m.StackLayer("dielectric 1", "core", 1_510_000, "FR4", 4_500),
            m.StackLayer("B.Cu", "copper", 35_000),
        ),
        board_thickness=1_600_000,
    )
    return m.BoardStatic(
        footprints=tuple(sorted((c10, h1), key=lambda f: f.key)),
        nets=(m.Net("+3V3", plane_net=True), m.Net("GND", plane_net=True), m.Net("SIG")),
        stackup=stack,
        rule_areas=(
            m.RuleArea("copperlint:keepout", ("F.Cu",), rect(0, 0, 1_000_000, 1_000_000), ("footprints",)),
        ),
        origin=(100_000_000, 80_000_000),
    )


def make_placement(n: int = 2) -> m.Placement:
    return m.Placement(
        x=np.array([1_000_000, 45_000_000][:n]),
        y=np.array([2_000_000, 3_000_000][:n]),
        rot=np.array([90_000, 0][:n]),
        side=np.array([0, 0][:n], dtype=np.int8),
        locked=np.array([False, True][:n]),
        outline=m.Outline(rect(-25_000_000, -20_000_000, 25_000_000, 20_000_000)),
    )


def make_routing() -> m.Routing:
    return m.Routing(
        tracks=(m.Track((0, 0), (1_000_000, 0), 200_000, "F.Cu", "SIG"),),
        vias=(m.Via((1_000_000, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), net="SIG"),),
    )


INTENT: dict[str, Any] = {
    "schema": "copperlint/intent@0",
    "project": {"name": "demo", "layers": {"preferred": 2, "allow_upgrade": True}},
    "proximity_rules": [
        {
            "id": "D1",
            "rule": "PROX-DECAP",
            "component": "C10",
            "params": {"max_distance_mm": 2.0},
            "provenance": {"by": "auto"},
            "status": "approved",
        }
    ],
    "attestations": [],
}
FAB: dict[str, Any] = {
    "schema": "copperlint/fab@0",
    "name": "demo@2026-12",
    "values": {"min_clearance": {"unit": "mm", "hard_min": 0.1, "preferred": 0.2}},
}


def full_hash(
    static: m.BoardStatic | None = None,
    placement: m.Placement | None = None,
    intent: dict[str, Any] | None = None,
    fab: dict[str, Any] | None = None,
    ruleset: str = "0.1.0",
    routing: m.Routing | None = None,
) -> str:
    return m.state_hash(
        m.static_hash(static or make_static()),
        placement or make_placement(),
        m.intent_hash(intent if intent is not None else INTENT),
        m.fab_hash(fab if fab is not None else FAB),
        ruleset,
        m.routing_hash(routing if routing is not None else make_routing()),
    )


# The canonical form is a contract: a change here must be deliberate (and documented).
# Changed when the via protection, zone fill / connection and pad zone override fields and the stack-up
# usage and origin fields were added: every dataclass field is part of the canonical form.
GOLDEN_STATE_HASH = "sha256:fcdb38633bf32038b12bfbe6cec89edd2528ae0bdc16cb099feed172db6fa18f"


def test_hash_golden() -> None:
    assert full_hash() == GOLDEN_STATE_HASH


def test_hash_stable_across_processes() -> None:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2]);"
        "import test_model_hash as t; print(t.full_hash())"
    )
    src = str(CORE_DIR.parents[1])
    outs = set()
    for seed in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        res = subprocess.run(
            [sys.executable, "-c", code, str(Path(__file__).parent), src],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        outs.add(res.stdout.strip())
    assert outs == {full_hash()}


def test_document_hash_ignores_key_order() -> None:
    a = {"schema": "x", "b": {"y": 1, "x": [1, 2.5]}, "a": None}
    b = {"a": None, "b": {"x": [1, 2.5], "y": 1}, "schema": "x"}
    assert m.document_hash(a) == m.document_hash(b)
    assert m.document_hash({"v": -0.0}) == m.document_hash({"v": 0.0})
    assert m.document_hash({"v": [1, 2]}) != m.document_hash({"v": [2, 1]})


def test_attestations_outside_intent_hash() -> None:
    attested = {
        **INTENT,
        "attestations": [
            {
                "item": "MANUAL-TIDY",
                "by": "owner",
                "at": "2026-12-07T10:00:00Z",
                "state_hash": "sha256:" + "0" * 64,
                "verdict": "pass",
            }
        ],
    }
    assert m.intent_hash(attested) == m.intent_hash(INTENT)
    assert m.attestations_hash(attested) != m.attestations_hash(INTENT)


def _replace_fp(static: m.BoardStatic, i: int, **kw: Any) -> m.BoardStatic:
    fps = list(static.footprints)
    fps[i] = dataclasses.replace(fps[i], **kw)
    return dataclasses.replace(static, footprints=tuple(fps))


def _static_variants() -> list[Callable[[], m.BoardStatic]]:
    s = make_static
    return [
        lambda: _replace_fp(s(), 0, height=560_000),
        lambda: _replace_fp(s(), 0, package_class="chip_0603"),
        lambda: _replace_fp(s(), 0, ref="C11"),
        lambda: _replace_fp(s(), 0, fields=(("Reference", "C10"), ("Value", "1u"))),
        lambda: _replace_fp(s(), 0, courtyard_mount=(rect(-910_000, -460_000, 910_001, 460_000),)),
        lambda: _replace_fp(
            s(),
            0,
            pads=(dataclasses.replace(s().footprints[0].pads[0], net="GND"), s().footprints[0].pads[1]),
        ),
        lambda: _replace_fp(
            s(),
            0,
            pads=(
                dataclasses.replace(s().footprints[0].pads[0], pinfunction="VDD"),
                s().footprints[0].pads[1],
            ),
        ),
        lambda: _replace_fp(
            s(),
            0,
            pads=(dataclasses.replace(s().footprints[0].pads[0], angle=90_000), s().footprints[0].pads[1]),
        ),
        lambda: dataclasses.replace(s(), nets=(m.Net("+3V3"), m.Net("GND", plane_net=True), m.Net("SIG"))),
        lambda: dataclasses.replace(s(), stackup=m.StackUp(s().stackup.layers, 1_000_000)),
        lambda: dataclasses.replace(s(), origin=(0, 0)),
        lambda: dataclasses.replace(s(), rule_areas=()),
    ]


@pytest.mark.parametrize("variant", range(len(_static_variants())))
def test_hash_changes_with_static(variant: int) -> None:
    assert full_hash(static=_static_variants()[variant]()) != full_hash()


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.with_pose(0, x=1_000_001),
        lambda p: p.with_pose(1, y=3_000_001),
        lambda p: p.with_pose(0, rot=90_001),
        lambda p: p.with_pose(0, side=m.Side.BOTTOM),
        lambda p: m.Placement(p.x, p.y, p.rot, p.side, np.array([True, True]), p.outline),
        lambda p: m.Placement(
            p.x,
            p.y,
            p.rot,
            p.side,
            p.locked,
            m.Outline(rect(-25_000_000, -20_000_000, 25_000_000, 20_000_001)),
        ),
        lambda p: m.Placement(
            p.x, p.y, p.rot, p.side, p.locked, m.Outline(p.outline.outer, (rect(0, 0, 1_000_000, 1_000_000),))
        ),
    ],
)
def test_hash_changes_with_placement(change: Callable[[m.Placement], m.Placement]) -> None:
    assert full_hash(placement=change(make_placement())) != full_hash()


def test_hash_changes_with_documents_ruleset_routing() -> None:
    base = full_hash()
    intent2 = {
        **INTENT,
        "proximity_rules": [{**INTENT["proximity_rules"][0], "params": {"max_distance_mm": 2.5}}],
    }
    fab2 = {**FAB, "values": {"min_clearance": {"unit": "mm", "hard_min": 0.1, "preferred": 0.15}}}
    assert full_hash(intent=intent2) != base
    assert full_hash(fab=fab2) != base
    assert full_hash(ruleset="0.1.1") != base
    assert full_hash(routing=m.Routing()) != base
    assert m.routing_hash(m.Routing()) == m.EMPTY_ROUTING_HASH


def test_placement_is_immutable_copy() -> None:
    x = np.array([1, 2])
    p = m.Placement(
        x,
        x,
        np.array([0, 0]),
        np.array([0, 1], dtype=np.int8),
        np.array([False, False]),
        make_placement().outline,
    )
    x[0] = 99
    assert p.x[0] == 1
    with pytest.raises(ValueError):
        p.x[0] = 5
    assert p == m.Placement(p.x, p.y, p.rot, p.side, p.locked, p.outline)


@pytest.mark.parametrize(
    "build",
    [
        lambda: make_placement().with_pose(0, x=2**31),
        lambda: make_placement().with_pose(0, y=-(2**31)),
        lambda: rect(0, 0, 2**31, 1),
        lambda: m.Pad("1", m.PadKind.SMD, m.PadShape.RECT, (2**31, 0), 0, (1, 1), ("F.Cu",)),
        lambda: m.Track((0, 0), (0, -(2**31)), 1, "F.Cu"),
        lambda: m.Via((2**32, 0), 2, 1, ("F.Cu", "B.Cu")),
        lambda: dataclasses.replace(make_static(), origin=(2**31, 0)),
    ],
)
def test_bound_violations_raise(build: Callable[[], object]) -> None:
    with pytest.raises(CoordinateBoundError):
        build()


@pytest.mark.parametrize(
    "build",
    [
        lambda: make_placement().with_pose(0, rot=360_000),
        lambda: m.Placement(
            np.array([0]),
            np.array([0]),
            np.array([0]),
            np.array([2], dtype=np.int8),
            np.array([False]),
            make_placement().outline,
        ),
        lambda: m.Placement(
            np.array([0, 1]),
            np.array([0]),
            np.array([0]),
            np.array([0], dtype=np.int8),
            np.array([False]),
            make_placement().outline,
        ),
        lambda: m.Polygon(np.array([[0, 0], [1, 0], [0, 0]])),
        lambda: m.Polygon(np.array([[0, 0], [1, 0]])),
        lambda: m.Pad("1", m.PadKind.SMD, m.PadShape.RECT, (0, 0), 360_000, (1, 1), ("F.Cu",)),
        lambda: m.Pad("1", m.PadKind.SMD, m.PadShape.RECT, (0, 0), 0, (0, 1), ("F.Cu",)),
        lambda: m.Pad("1", m.PadKind.SMD, m.PadShape.RECT, (0, 0), 0, (1, 1), ("F.Mask", "F.Cu")),
        lambda: m.Footprint("R1", "", "lib:x", ()),
        lambda: m.Footprint("R1", "u", "lib:x", (), symbol_path="no-slash"),
        lambda: dataclasses.replace(make_static(), footprints=tuple(reversed(make_static().footprints))),
        lambda: dataclasses.replace(make_static(), nets=(m.Net("GND"),)),
        lambda: m.state_hash(
            "sha256:bad", make_placement(), "sha256:" + "0" * 64, "sha256:" + "0" * 64, "0.1.0"
        ),
    ],
)
def test_invalid_values_raise(build: Callable[[], object]) -> None:
    with pytest.raises(ValueError):
        build()


def test_floats_rejected_in_model() -> None:
    with pytest.raises(TypeError):
        m.canonical_json({"a": 1.5})
    with pytest.raises(TypeError):
        m.Placement(
            np.array([0.0]),
            np.array([0]),
            np.array([0]),
            np.array([0], dtype=np.int8),
            np.array([False]),
            make_placement().outline,
        )


def test_identity_key() -> None:
    s = make_static()
    keys = [fp.key for fp in s.footprints]
    assert "/5d1e7c2a-0000-4000-8000-000000000010" in keys
    assert "fp:9b0f3e11-0000-4000-8000-000000000101" in keys
    assert s.index[keys[1]] == 1
    assert s.stackup.copper_layers == ("F.Cu", "B.Cu")


ALLOWED_CORE_IMPORTS = {
    "__future__",
    "collections",
    "dataclasses",
    "decimal",
    "enum",
    "fractions",
    "functools",
    "hashlib",
    "json",
    "math",
    "numbers",
    "numpy",
    "re",
    "threading",  # the lock of the prepared-outline cache in geometry.py
    "typing",
    "copperlint",
}


def test_core_imports_allowlist() -> None:
    for path in CORE_DIR.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] in ALLOWED_CORE_IMPORTS, f"{path.name} imports {name}"


def _zone(**kw: Any) -> m.Zone:
    return m.Zone(("F.Cu",), rect(0, 0, 10, 10), net="GND", **kw)


def test_routing_hash_covers_via_and_zone_fields() -> None:
    def via(**kw: Any) -> m.Routing:
        return m.Routing(vias=(m.Via((0, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), **kw),))

    base = m.routing_hash(via())
    for kw in (
        {"filling": True},
        {"capping": False},
        {"plugging": (True, False)},
        {"covering": (False, True)},
    ):
        assert m.routing_hash(via(**kw)) != base
    assert m.routing_hash(via(plugging=(True, False))) != m.routing_hash(via(plugging=(False, True)))
    zbase = m.routing_hash(m.Routing(zones=(_zone(),)))
    for kw in (
        {"is_filled": True},
        {"hatched": True},
        {"connect_pads": "solid"},
        {"thermal_gap": 1},
        {"thermal_bridge_width": 1},
        {"min_thickness": 1},
        {"teardrop": True},
    ):
        assert m.routing_hash(m.Routing(zones=(_zone(**kw),))) != zbase


def test_static_hash_covers_pad_and_stackup_fields() -> None:
    static = make_static()
    base = m.static_hash(static)
    fp = static.footprints[0]
    for kw in ({"zone_connect": "solid"}, {"thermal_gap": 1}, {"thermal_bridge_width": 1}, {"die_length": 1}):
        pad = dataclasses.replace(fp.pads[0], **kw)
        changed = dataclasses.replace(
            static, footprints=(dataclasses.replace(fp, pads=(pad, *fp.pads[1:])), *static.footprints[1:])
        )
        assert m.static_hash(changed) != base
    su = static.stackup
    for new in (
        dataclasses.replace(su, from_file=not su.from_file),
        dataclasses.replace(su, layers=(dataclasses.replace(su.layers[0], usage="power"), *su.layers[1:])),
    ):
        assert m.static_hash(dataclasses.replace(static, stackup=new)) != base


def test_new_model_fields_reject_bad_values() -> None:
    with pytest.raises(ValueError):
        _zone(connect_pads="bogus")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        _zone(thermal_gap=-1)
    with pytest.raises(ValueError):
        m.Via((0, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), plugging=(True,))  # type: ignore[arg-type]
