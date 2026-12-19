"""Variant pictures: poses, ghost tracks, congestion tiles, ratsnest, open and diff marks."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "oracle"))

from oracle_support import MM, two_part_board  # noqa: E402  # pyright: ignore[reportMissingImports]

from copperlint.core.model import BoardStatic, Placement  # noqa: E402
from copperlint.oracle.rudy import rudy, rudy_grid  # noqa: E402
from copperlint.render import GhostRoute, HeatGrid, RenderOptions, VariantMarks, render_svg  # noqa: E402


def _full_options() -> tuple[tuple[BoardStatic, Placement], RenderOptions]:
    static, p = two_part_board(dx=10 * MM)
    grid = rudy_grid(static, p, plane_nets={"GND"}, tile_nm=1 * MM)
    opts = RenderOptions(
        poses=((static.footprints[1].key, 20 * MM, 10 * MM, 0),),
        ghost_tracks=GhostRoute(
            ("F.Cu", "B.Cu"),
            ((0, 5 * MM, 10 * MM, 15 * MM, 10 * MM, 200_000), (1, 5 * MM, 12 * MM, 9 * MM, 12 * MM, 200_000)),
            ((9 * MM, 12 * MM, 600_000),),
        ),
        heat=HeatGrid.from_rudy(
            {
                **grid,
                "util_permille": [
                    max(v, 1200) if i % 7 == 0 else v for i, v in enumerate(grid["util_permille"])
                ],
            }
        ),
        ratsnest=True,
        marks=VariantMarks(opens=((5 * MM, 10 * MM, 15 * MM, 10 * MM),), moved=(static.footprints[1].key,)),
    )
    return (static, p), opts


def test_variant_picture_is_byte_identical_and_well_formed() -> None:
    (static, p), opts = _full_options()
    a = render_svg(static, p, None, options=opts)
    b = render_svg(static, p, None, options=opts)
    assert a == b
    ET.fromstring(a.split("\n", 1)[1])
    for cls in ("heat", "gt top", "gt bottom", "gv", "rat", "vmarks", "mvl", "op"):
        assert f'class="{cls}"' in a
    assert 'class="h4"' in a


def test_plain_picture_is_unchanged_by_the_new_options() -> None:
    static, p = two_part_board()
    plain = render_svg(static, p)
    assert plain == render_svg(static, p, options=RenderOptions())
    assert "heat" not in plain and ".gt{" not in plain


def test_poses_move_the_part_and_the_ratsnest_follows() -> None:
    static, p = two_part_board(dx=10 * MM)
    key = static.footprints[1].key
    near = render_svg(static, p, options=RenderOptions(ratsnest=True))
    far = render_svg(static, p, options=RenderOptions(ratsnest=True, poses=((key, 30 * MM, 10 * MM, 0),)))
    assert near != far
    moved = render_svg(
        static,
        p,
        options=RenderOptions(
            ratsnest=True, poses=((static.footprints[1].key, p.x[1].item(), p.y[1].item(), 0),)
        ),
    )
    assert moved == near  # an unchanged pose is the placement itself


def test_unknown_pose_key_is_refused() -> None:
    static, p = two_part_board()
    try:
        render_svg(static, p, options=RenderOptions(poses=(("nope", 0, 0, 0),)))
    except ValueError as e:
        assert "nope" in str(e)
    else:
        raise AssertionError("expected ValueError")


def test_rudy_grid_matches_rudy_and_is_capped() -> None:
    static, p = two_part_board(dx=10 * MM)
    g = rudy_grid(static, p, plane_nets={"GND"})
    r = rudy(static, p, plane_nets={"GND"})
    nx, ny = g["grid"]
    assert g["tile_mm"] == r.tile_nm / MM and (nx, ny) == (r.nx, r.ny)
    assert len(g["util_permille"]) == nx * ny
    assert max(g["util_permille"]) / 1000 <= g["peak_utilisation"] + 0.001
    assert g == rudy_grid(static, p, plane_nets={"GND"})
    small = rudy_grid(static, p, tile_nm=100_000, max_tiles=50)
    assert small["grid"][0] * small["grid"][1] <= 50
    assert len(small["util_permille"]) == small["grid"][0] * small["grid"][1]
