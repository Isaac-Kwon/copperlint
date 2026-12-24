"""Routing preview of a placement variant (I/O side; the pure parts live in ``solver`` and ``oracle``).

Two levels, both preview only: nothing here is applied to a board.

* ``coarse_preview``: the coarse route score (0.5 mm pitch, 500k expansions) and the RUDY tile grid of the
  base board with the variant's moves. Pure computation on the model; no files.
* ``full_preview``: the base board text with the moves is written to a scratch copy under
  ``<tmp_dir>/variants/<vid>/`` and routed with ``route_file`` into a second copy there; the routed copy is
  linted. The project files beside the board (``.kicad_pro`` with the net classes and via rules, and
  ``.kicad_dru``) are copied beside the scratch copy under its name, so the preview routes with the same
  widths and clearances as ``copperlint route`` on the board itself. The user's board file is never written;
  ``route_file`` (``check_output_path``) refuses a target inside a private folder of this repository, and
  the scratch folder is refused when it is the input's folder.

``route_doc`` shapes the ``kind: route`` document of ``copperlint/variants@0`` (lengths in mm, I-8 at I/O
only). Moves are ``{key: (x nm, y nm, rot mdeg)}`` in the model frame (board-local), the same poses
``move_to`` takes; a move naming a locked footprint or an unknown key is refused.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

import numpy as np

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import nm_to_mm
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import patch_board
from copperlint.oracle.rudy import rudy_grid
from copperlint.pipeline import (
    PipelineError,
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
    default_ruleset,
    load_fab,
    load_intent,
)
from copperlint.placing import check_output_path
from copperlint.routing import route_file, sim_rows_nm
from copperlint.rules.engine import lint
from copperlint.rules.report import score_key
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.route_score import route_score
from copperlint.solver.route import RouteOptions
from copperlint.solver.variants.ids import canonical

SCHEMA: Final = "copperlint/variants@0"
MAX_TRACKS: Final = 20_000
"""Tracks kept in a route document; the rest is counted in ``more``."""
MAX_OPEN: Final = 2_000
MAX_FORCED: Final = 50
"""Force-closed entries kept in a route document; the rest is counted in ``force_closed_more``."""
MAX_SIM: Final = 50
"""Needs-simulation entries kept in a route document; the rest is counted in ``needs_sim_more``."""
PROJECT_SUFFIXES: Final = (".kicad_pro", ".kicad_dru")
"""Project files of the board copied beside the scratch copy (the router reads the net classes there)."""

__all__ = [
    "CoarsePreview",
    "FullRoute",
    "PreviewError",
    "apply_moves",
    "coarse_preview",
    "full_preview",
    "route_doc",
]

Moves = Mapping[str, tuple[int, int, int]]


class PreviewError(PipelineError):
    """A preview cannot be made (bad move, unsafe scratch folder, router failure)."""


@dataclass(frozen=True, slots=True)
class CoarsePreview:
    open: int
    connections: int
    expansions: int
    pitch_nm: int
    budget: int
    rudy: dict[str, Any]


def apply_moves(static: BoardStatic, placement: Placement, moves: Moves) -> Placement:
    """``placement`` with the moved rows at their new poses; never a locked row, never a side change."""
    x, y, rot = placement.x.copy(), placement.y.copy(), placement.rot.copy()
    for key in sorted(moves):
        row = static.index.get(key)
        if row is None:
            raise PreviewError(f"move names unknown footprint {key!r}")
        if bool(placement.locked[row]):
            raise PreviewError(f"{key}: locked footprints are never moved")
        px, py, pr = moves[key]
        x[row], y[row], rot[row] = int(px), int(py), int(pr) % 360_000
    return replace(placement, x=np.asarray(x), y=np.asarray(y), rot=np.asarray(rot))


def coarse_preview(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    moves: Moves,
    *,
    config: PlaceConfig | None = None,
) -> CoarsePreview:
    """Coarse route score and RUDY grid of ``placement`` with ``moves``. Deterministic, no files."""
    cfg = config or PlaceConfig()
    moved = apply_moves(static, placement, moves)
    score = route_score(static, moved, routing, intent, fab, facts, cfg)
    return CoarsePreview(
        open=score.unrouted,
        connections=score.connections,
        expansions=score.expansions,
        pitch_nm=cfg.route_score_pitch_nm,
        budget=cfg.route_score_budget,
        rudy=rudy_grid(static, moved),
    )


def _scratch_folder(board: Path, tmp_dir: Path, vid: str) -> Path:
    root = (Path(tmp_dir) / "variants").resolve()
    folder = (root / vid).resolve()
    if folder.parent != root:  # the write allowlist: only a folder directly inside the session's scratch
        raise PreviewError(f"{vid!r} is not a variant id")
    if folder == board.resolve().parent:
        raise PreviewError("the scratch folder must not be the board's own folder")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _pin_xy(static: BoardStatic, placement: Placement, pin: str) -> tuple[int, int] | None:
    """Pad centre of ``REF.NUMBER`` in the model frame, None when the pin is not on the board."""
    from copperlint.core.geometry import pad_center_on_board

    ref, _, number = pin.rpartition(".")
    for i, fp in enumerate(static.footprints):
        if fp.ref != ref:
            continue
        for pad in fp.pads:
            if pad.number == number:
                c = pad_center_on_board(
                    pad,
                    int(placement.x[i]),
                    int(placement.y[i]),
                    int(placement.rot[i]),
                    int(placement.side[i]),
                )
                return int(c[0]), int(c[1])
    return None


@dataclass(frozen=True, slots=True)
class FullRoute:
    doc: dict[str, Any]
    """The ``full`` object of a route document."""
    metrics: dict[str, Any]
    """The ``metrics.route`` object of a variant row."""


def full_preview(
    board: Path,
    moves: Moves,
    tmp_dir: Path,
    vid: str,
    *,
    fab: str | Path | None = None,
    intent: Path | Mapping[str, Any] | None = None,
    seed: int = 0,
    refill: bool = True,
    source_text: str | None = None,
) -> FullRoute:
    """Route a scratch copy of ``board`` with ``moves``.

    ``source_text`` is the board as the session holds it (poses and copper, from the session copy writer);
    with it the file at ``board`` is neither read nor compared: it names the folder the scratch copy must stay
    out of and the project files (``PROJECT_SUFFIXES``) copied beside the scratch copy. Without it the file's
    own text is the base.

    The result holds the document's ``full`` object and the row's ``metrics.route``.

    Files are written only under ``tmp_dir/variants/<vid>/``; ``board`` is read, never written. Raises
    ``PreviewError`` / ``PipelineError`` when the copy cannot be written or routed."""
    if source_text is None:
        _text, read = _load_text_and_board(board)
        raw = board.read_bytes().decode("utf-8")
    else:
        raw = source_text
        try:
            read = parse_board(raw)
        except ValueError as exc:
            raise PreviewError(f"cannot read the session copy of the board: {exc}") from exc
    static, placement = read.static, read.placement
    moved = apply_moves(static, placement, moves)
    folder = _scratch_folder(board, tmp_dir, vid)
    copy = folder / f"{vid}.kicad_pcb"
    routed = folder / f"{vid}.routed.kicad_pcb"
    check_output_path(board, copy, True)
    check_output_path(board, routed, True)
    copy_text = patch_board(raw, static, placement, moved)
    copy.write_bytes(copy_text.encode("utf-8"))
    for suffix in PROJECT_SUFFIXES:  # route_file reads the net classes and via rules beside its input
        src, dst = board.with_suffix(suffix), copy.with_suffix(suffix)
        if src.is_file():
            dst.write_bytes(src.read_bytes())
        elif dst.exists():
            dst.unlink()  # an earlier preview's copy of a project file the board no longer has
    outcome = route_file(
        copy,
        routed,
        options=RouteOptions(seed=seed),
        fab=fab,
        intent=intent,
        refill=refill,
        lint_after=True,
        result_path=folder / f"{vid}.route-result.json",
        overwrite_copy=True,
    )
    body = outcome.result["body"]
    after = parse_board(outcome.text)
    before = parse_board(copy_text).routing
    before_tracks = {(t.start, t.end, t.width, t.layer, t.net) for t in before.tracks}
    layers = list(after.static.stackup.copper_layers)
    new_tracks = [
        t for t in after.routing.tracks if (t.start, t.end, t.width, t.layer, t.net) not in before_tracks
    ]
    new_tracks.sort(key=lambda t: (t.layer, t.net or "", t.start, t.end))
    tracks = [
        [layers.index(t.layer) if t.layer in layers else -1, *_mm4(t.start, t.end), nm_to_mm(t.width)]
        for t in new_tracks[:MAX_TRACKS]
    ]
    base_vias = {(v.at, v.size) for v in before.vias}
    vias = [
        [nm_to_mm(v.at[0]), nm_to_mm(v.at[1]), nm_to_mm(v.size)]
        for v in after.routing.vias
        if (v.at, v.size) not in base_vias
    ]
    opens: list[list[Any]] = []
    for n in body["nets"]:
        for u in n["unrouted"]:
            a, b = (
                _pin_xy(after.static, after.placement, u["from"]),
                _pin_xy(after.static, after.placement, u["to"]),
            )
            if a is not None and b is not None:
                opens.append([n["net"], *_mm4(a, b)])
    opens = opens[:MAX_OPEN]

    fab_doc, intent_doc = load_fab(fab), load_intent(intent)
    facts = _board_provider(outcome.text, after, None)(
        after.static, after.placement, after.routing, intent_doc
    )
    rep = lint(
        after.static, after.placement, after.routing, intent_doc, fab_doc, default_ruleset(), facts=facts
    )
    summary = rep["body"]["summary"]
    hard, mag, soft = score_key(summary)
    rules = summary["by_rule"]
    c = body["counts"]
    total = max(int(c["connections"]), 1)
    completion = round(int(c["routed"]) / total, 4)
    length_mm = round(sum(float(n["length_mm"]) for n in body["nets"]), 6)
    route_open = int(rules.get("ROUTE-OPEN", {}).get("count", 0))
    doc: dict[str, Any] = {
        "completion": completion,
        "vias": vias,
        "open": opens,
        "length_mm": length_mm,
        "route_hash": _digest(layers, tracks, vias, opens),
        "layers": layers,
        "tracks": tracks,
    }
    if len(new_tracks) > MAX_TRACKS:
        doc["more"] = len(new_tracks) - MAX_TRACKS
    forced = list(body.get("force_closed", []))
    doc["force_closed"] = forced[:MAX_FORCED]
    if len(forced) > MAX_FORCED:
        doc["force_closed_more"] = len(forced) - MAX_FORCED
    sims = sim_rows_nm(rep["body"])
    doc["needs_sim"] = sims[:MAX_SIM]
    if len(sims) > MAX_SIM:
        doc["needs_sim_more"] = len(sims) - MAX_SIM
    metrics: dict[str, Any] = {
        "force_closed": len(forced),  # entries, as route@0 counts.force_closed
        "completion": completion,
        "vias": len(vias),
        "open": int(c["unrouted"]),
        "length_mm": length_mm,
        "route_open": route_open,
        "routed_key": [hard, mag, soft],
    }
    return FullRoute(doc, metrics)


def _mm4(a: tuple[int, int], b: tuple[int, int]) -> list[float]:
    return [nm_to_mm(a[0]), nm_to_mm(a[1]), nm_to_mm(b[0]), nm_to_mm(b[1])]


def _digest(*parts: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(list(parts)).encode("utf-8")).hexdigest()


def route_doc(
    set_id: str,
    vid: str,
    base: Mapping[str, Any],
    coarse: CoarsePreview,
    full: Mapping[str, Any] | None,
    full_note: str | None = None,
) -> dict[str, Any]:
    """The ``kind: route`` document: coarse numbers, the RUDY grid and ``full`` (``FullRoute.doc``, or None
    when no full route was made; ``full_note`` then says why)."""
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "kind": "route",
        "set": set_id,
        "id": vid,
        "base": dict(base),
        "coarse": {
            "open": coarse.open,
            "connections": coarse.connections,
            "expansions": coarse.expansions,
            "pitch_mm": nm_to_mm(coarse.pitch_nm),
            "budget": coarse.budget,
        },
        "rudy": coarse.rudy,
        "full": dict(full) if full is not None else None,
    }
    if full is None and full_note:
        doc["full_note"] = full_note[:300]
    return doc
