"""Heights from real KiCad STEP models, the transform math and the cache."""

from pathlib import Path

import pytest

from copperlint.intent.components import ModelTransform, height_nm_from_bbox
from copperlint.io.component_loader import (
    ComponentKnowledge,
    ModelLocations,
    resolve_model_file,
    scan_board_models,
)
from copperlint.io.model3d import BoxCache, StepBox, read_step_box

ROOT = ModelLocations.from_environment().root
needs_models = pytest.mark.skipif(not ROOT.is_dir(), reason="KiCad 3D model library not installed")

# (model path, documented height in mm)
REAL_MODELS = [
    ("Capacitor_SMD.3dshapes/C_0402_1005Metric.step", 0.5),
    ("Package_SO.3dshapes/SOIC-8_3.9x4.9mm_P1.27mm.step", 1.75),
    ("Capacitor_SMD.3dshapes/CP_Elec_6.3x5.4.step", 5.4),
    ("Connector_JST.3dshapes/JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical.step", 7.0),
    ("Inductor_SMD.3dshapes/L_Bourns_SRR1260.step", 6.0),
]


@needs_models
@pytest.mark.parametrize(("rel", "mm"), REAL_MODELS)
def test_step_height(rel: str, mm: float) -> None:
    box = read_step_box(ROOT / rel)
    assert box is not None
    nm = height_nm_from_bbox(box.lo, box.hi)
    assert nm is not None
    assert abs(nm / 1e6 - mm) <= 0.1


@needs_models
def test_usb_c_receptacle_height() -> None:
    box = read_step_box(
        ROOT / "Connector_USB.3dshapes/USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal.step"
    )
    assert box is not None
    assert 3.2 <= box.hi[2] <= 3.8


def test_transform_offset_scale_rotation() -> None:
    lo, hi = (-1.0, -2.0, 0.0), (1.0, 2.0, 1.0)
    assert height_nm_from_bbox(lo, hi) == 1_000_000
    assert height_nm_from_bbox(lo, hi, ModelTransform(offset=(0, 0, 0.5))) == 1_500_000
    assert height_nm_from_bbox(lo, hi, ModelTransform(scale=(1, 1, 2))) == 2_000_000
    # Standing the part on its long side: the y extent (2 mm) becomes the height.
    assert height_nm_from_bbox(lo, hi, ModelTransform(rotate=(90, 0, 0))) == 2_000_000
    assert height_nm_from_bbox((0, 0, -3.0), (1, 1, -1.0)) is None


def test_synthetic_step_units_and_chunking(tmp_path: Path) -> None:
    pts = "\n".join(f"#{i} = CARTESIAN_POINT('',({i * 0.001:.4f},0.,{i % 7}.));" for i in range(1, 200_000))
    p = tmp_path / "big.step"
    p.write_text(
        "ISO-10303-21;\nDATA;\n#1 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n" + pts,
        encoding="ascii",
    )
    assert p.stat().st_size > 1 << 20  # crosses a chunk boundary
    box = read_step_box(p)
    assert box is not None
    assert box.hi[2] == 6.0
    inch = tmp_path / "inch.step"
    inch.write_text(
        "#1 = CONVERSION_BASED_UNIT('INCH',#2);\n#3 = CARTESIAN_POINT('',(0.,0.,0.1));\n", encoding="ascii"
    )
    ibox = read_step_box(inch)
    assert ibox is not None
    assert ibox.hi[2] == pytest.approx(2.54)
    empty = tmp_path / "empty.step"
    empty.write_text("ISO-10303-21;\n", encoding="ascii")
    assert read_step_box(empty) is None


def test_cache_hit_and_invalidation(tmp_path: Path) -> None:
    step = tmp_path / "m.step"
    step.write_text("#1 = CARTESIAN_POINT('',(0.,0.,2.));\n", encoding="ascii")
    calls: list[Path] = []

    def reader(p: Path) -> StepBox | None:
        calls.append(p)
        return read_step_box(p)

    cache_file = tmp_path / "cache" / "boxes.json"
    c1 = BoxCache(cache_file, reader)
    assert c1.get_box(step) is not None
    c1.get_box(step)
    c1.save()
    assert len(calls) == 1 and c1.hits == 1

    c2 = BoxCache(cache_file, reader)  # new process: served from the JSON file
    box = c2.get_box(step)
    assert box is not None and box.hi[2] == 2.0
    assert len(calls) == 1 and c2.hits == 1 and c2.misses == 0

    step.write_text("#1 = CARTESIAN_POINT('',(0.,0.,3.));\n", encoding="ascii")  # size or mtime changes
    box = c2.get_box(step)
    assert box is not None and box.hi[2] == 3.0
    assert len(calls) == 2


@needs_models
def test_resolve_variables_and_wrl_to_step() -> None:
    loc = ModelLocations(root=ROOT)
    for var in ("KICAD10_3DMODEL_DIR", "KICAD9_3DMODEL_DIR", "KISYS3DMOD"):
        found = resolve_model_file(f"${{{var}}}/Capacitor_SMD.3dshapes/C_0402_1005Metric.wrl", loc)
        assert found is not None and found.suffix.lower() == ".step"
    assert resolve_model_file("${KIPRJMOD}/3d/x.step", loc) is None
    assert resolve_model_file("${KICAD10_3DMODEL_DIR}/Nope.3dshapes/missing.wrl", loc) is None


@needs_models
def test_height_through_knowledge_and_missing_model(tmp_path: Path) -> None:
    ck = ComponentKnowledge(ModelLocations(root=ROOT), BoxCache(tmp_path / "c.json"))
    h = ck.height_nm("${KICAD10_3DMODEL_DIR}/Capacitor_SMD.3dshapes/C_0402_1005Metric.wrl")
    assert h is not None and abs(h - 500_000) < 100_000
    assert ck.height_nm("${KICAD10_3DMODEL_DIR}/None.3dshapes/missing.wrl") is None
    assert ck.height_nm(None) is None


def test_scan_board_models_transform() -> None:
    text = (
        '(kicad_pcb (footprint "L:R_0603" (property "Reference" "R1") (property "Value" "10k")\n'
        '(model "${KISYS3DMOD}/a.wrl" (offset (xyz 0 0 1.5)) (scale (xyz 1 1 1)) (rotate (xyz 90 0 180)))))'
    )
    (e,) = scan_board_models(text)
    assert (e.lib_id, e.ref, e.value, e.model_path) == ("L:R_0603", "R1", "10k", "${KISYS3DMOD}/a.wrl")
    assert e.transform == ModelTransform((0, 0, 1.5), (1, 1, 1), (90, 0, 180))
