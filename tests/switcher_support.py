"""Synthetic switching-regulator boards and intent for the PWR-* rule tests."""

from __future__ import annotations

from typing import Any

from routed_path_support import BoardSpec, PadSpec, PartSpec, trk


def regulator(**extra: Any) -> dict[str, Any]:
    e = {
        "id": "R1",
        "ic": "U1",
        "switch_nets": ["SW"],
        "status": "approved",
        "provenance": {"source": "test"},
        **extra,
    }
    return e


def intent(reg: dict[str, Any] | None = None, sensitive: list[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"regulators": [reg or regulator()]}
    if sensitive:
        out["net_classes"] = [
            {
                "id": "NC",
                "nets": sensitive,
                "kind": "sensitive",
                "status": "approved",
                "provenance": {"source": "test"},
            }
        ]
    return out


def stage(victim_y: float | None = 0.8, victim_layer: str = "F.Cu", **kw: Any) -> BoardSpec:
    """U1 (SW pad at 0,0; FB pad), L1 (SW at 10,0) joined by a SW track; a victim track of net AN."""
    parts = [
        PartSpec(
            "U1",
            [
                PadSpec("1", (0, 0), "SW", size=(0.4, 0.4)),
                PadSpec("2", (0, 5), "FB", size=(0.4, 0.4)),
            ],
            at=(0, 0),
        ),
        PartSpec(
            "L1",
            [PadSpec("1", (0, 0), "SW", size=(0.4, 0.4)), PadSpec("2", (3, 0), "VOUT", size=(0.4, 0.4))],
            at=(10, 0),
        ),
        PartSpec(
            "R1",
            [PadSpec("1", (0, 0), "FB", size=(0.4, 0.4)), PadSpec("2", (0, 2), "VOUT", size=(0.4, 0.4))],
            at=(0, 12),
        ),
        PartSpec("C1", [PadSpec("1", (0, 0), "VOUT", size=(0.4, 0.4))], at=(13, 12)),
        PartSpec("K1", [PadSpec("1", (0, 0), "AN", size=(0.4, 0.4))], at=(0, 40)),
        PartSpec("K2", [PadSpec("1", (0, 0), "AN", size=(0.4, 0.4))], at=(30, 40)),
    ]
    tracks = [trk(0, 0, 10, 0, net="SW")]
    if victim_y is not None:
        tracks.append(trk(1, victim_y, 9, victim_y, net="AN", layer=victim_layer))
    return BoardSpec(parts=parts, tracks=tracks, **kw)
