"""KiCad selection helpers: the echo of copperlint's own select, cluster parts and sheet narrowing."""

from __future__ import annotations

import pytest

from copperlint.daemon import kicad_link
from copperlint.daemon.errors import ServiceError

from .boards import build, cap


def test_the_own_selection_and_a_part_of_it_are_echoes() -> None:
    echo = (("a", "b", "c"), 10.0)
    assert kicad_link.is_echo(("c", "b", "a"), echo, 10.5)
    assert kicad_link.is_echo(("b",), echo, 10.5)
    assert not kicad_link.is_echo(("b", "d"), echo, 10.5)
    assert not kicad_link.is_echo((), echo, 10.5)
    assert not kicad_link.is_echo(("b",), echo, 11.5)
    assert not kicad_link.is_echo(("b",), None, 0.0)
    assert kicad_link.is_echo((), ((), 10.0), 10.5)


def test_a_reused_sheet_is_two_instances() -> None:
    static, _, _ = build(
        [cap("C1", "V1", sheet="R1/X"), cap("C2", "V2", sheet="R2/X"), cap("C3", "V3", sheet="R2/X")]
    )
    uuids = ["u-C1", "u-C2", "u-C3"]
    counts = kicad_link.sheet_counts(static, uuids)
    assert [c["n"] for c in counts] == [1, 2]
    first, second = (c["sheet"] for c in counts)
    assert first != second
    assert kicad_link.on_sheet(static, uuids, second) == ["u-C2", "u-C3"]
    assert kicad_link.on_sheet(static, ["u-C1"], second) == []
    with pytest.raises(ServiceError) as exc:
        kicad_link.on_sheet(static, uuids, "nope")
    assert exc.value.code == "invalid_arguments"


def test_cluster_parts_need_a_plan() -> None:
    static, _, _ = build([cap("C1", "V1")])
    with pytest.raises(ServiceError) as exc:
        kicad_link.cluster_ids(None, static, "a")
    assert exc.value.code == "no_plan"
