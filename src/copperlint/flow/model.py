"""From schematic to placed board: the stages, and where a board stands in them.

A stage's status comes from what is there (the board, the intent file, the document store, the last lint
and DRC), never from a record of what ran, so work can start at any stage: a plan written by another planner
and imported into the intent file counts the same as one made here. The only state of its own is the list of
stages a person chose to skip (``copperlint/flow.yaml``, see ``copperlint.flow.state``).

Statuses:

* ``done``: the stage's result is there;
* ``todo``: work to do now;
* ``optional``: worth doing, but nothing waits for it;
* ``waiting``: an earlier stage it needs is not done (``needs`` says which);
* ``skipped``: a person chose to go on without it.

``current`` is the first stage, in order, that is ``todo`` or ``waiting``; ``None`` when the board is placed
and checked. Every stage carries the ways to do it: in KiCad, in the copperlint window, on the command line
or through a coding agent. Pure: no file access; ``copperlint.flow.inputs`` gathers ``FlowInputs``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from copperlint.flow.signoff import Signoff, stale_reason

FLOW_SCHEMA: Final = "copperlint/flow@0"

Status = Literal["done", "todo", "optional", "waiting", "skipped"]
Mode = Literal["live", "offline", "file"]

STAGES: Final = (
    "parts",
    "outline",
    "fab",
    "datasheets",
    "plan",
    "approve",
    "assemble",
    "place",
    "refine",
    "edges",
    "check",
    "signoff",
)
TITLES: Final[Mapping[str, str]] = {
    "parts": "Parts from the schematic",
    "outline": "Board outline",
    "fab": "Fab profile",
    "datasheets": "Datasheets of the key parts",
    "plan": "Plan (design intent)",
    "approve": "Approve the plan",
    "assemble": "Assemble large boards in steps",
    "place": "First placement",
    "refine": "Clear the HARD findings",
    "edges": "Edge connectors",
    "check": "DRC check",
    "signoff": "Sign-off",
}
SKIPPABLE: Final = frozenset({"fab", "datasheets", "plan", "approve", "assemble", "edges", "check"})
"""Stages a person may skip. Parts, outline and placement are the job itself."""

MAX_LISTED = 12
DEFAULT_ASSEMBLE_MIN_PARTS: Final = 80
"""(heuristic) movable parts from which the assemble stage applies; refitted on the bench."""


@dataclass(frozen=True, slots=True)
class EdgeTab:
    ref: str
    joined: bool
    """The board outline already runs around the tab (the edge is cut at its ends)."""
    on_edge: bool
    """HARD-EDGE-TAB is satisfied (the part sits on the edge, turned the right way)."""
    ends_mm: tuple[tuple[float, float], tuple[float, float]]
    """Tab ends in KiCad board coordinates."""


@dataclass(frozen=True, slots=True)
class Skip:
    by: str
    at: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class AssemblyInputs:
    """The assembly plan file as the flow sees it (``copperlint.intent.assembly.model.summary``)."""

    path: str | None
    exists: bool
    counts: Mapping[str, int] = field(default_factory=lambda: {})
    """Clusters by status: ``todo``, ``staged``, ``placed``, ``skipped``."""
    review_effective: str = "none"
    """``none``, ``reviewed`` or ``skipped``; the run never waits on it."""
    warnings: tuple[str, ...] = ()
    placement: str = "trusted"
    """The plan's own ``params.placement`` (the switch overrides it while it is on)."""


@dataclass(frozen=True, slots=True)
class FlowInputs:
    """What the stages are judged on. Counts and names only; ``copperlint.flow.inputs`` builds it."""

    mode: Mode
    board_path: str | None
    intent_path: str | None
    footprints: int
    unlinked: tuple[str, ...]
    """References of footprints without a symbol path (not from the schematic)."""
    nets: int
    outline: bool
    """The board has its own closed Edge.Cuts outline (not the stand-in box)."""
    off_board: tuple[str, ...]
    """Movable parts whose origin lies outside the outline region."""
    fab_profile: str | None
    key_parts: int
    """Part groups with an IC (what the planner needs datasheets for)."""
    missing_docs: tuple[str, ...]
    """Those of them without a stored datasheet (part names)."""
    intent_exists: bool
    proposed: int
    approved: int
    intent_errors: int
    hard: int
    hard_rules: Mapping[str, int]
    soft_cost: float
    edge_tabs: tuple[EdgeTab, ...] = ()
    drc_hard: int | None = None
    """KiCad DRC errors on the current state; ``None`` when DRC has not run on it."""
    skipped: Mapping[str, Skip] = field(default_factory=lambda: {})
    movable: int = 0
    """Parts the placer may move (not locked, not an edge connector tab)."""
    assembly: AssemblyInputs | None = None
    assemble_min_parts: int = DEFAULT_ASSEMBLE_MIN_PARTS
    """Boards with fewer movable parts are placed directly (the plan's ``params.assemble_min_parts``)."""
    found_placement: str = "keep"
    """The person's switch (intent ``project.found_placement``): ``ignore`` treats the positions found on the
    board as carrying no intent."""
    unlocked: int = 0
    """Parts the placer may move wherever they are (not locked, not an edge connector tab): what a fresh start
    places (``found_placement: ignore``)."""
    drc_excluded: int = 0
    """DRC errors a person set aside; ``drc_hard`` does not count them."""
    signoff: Signoff | None = None
    state_hash: str = ""
    """Of the last lint report, as is ``attestations_hash``: what a sign-off is compared with."""
    attestations_hash: str = ""


@dataclass(frozen=True, slots=True)
class Action:
    """One way to do a stage.

    ``kind``: ``kicad`` (a step in KiCad, ``text``), ``ui`` (a button of the copperlint window, ``op``),
    ``cli`` (``command``), ``agent`` (an MCP prompt or tool, ``prompt`` / ``tool``) or ``file`` (``text``)."""

    kind: Literal["kicad", "ui", "cli", "agent", "file"]
    label: str
    text: str = ""
    op: str = ""
    args: Mapping[str, Any] = field(default_factory=lambda: {})
    command: str = ""
    prompt: str = ""
    tool: str = ""

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind, "label": self.label}
        for k in ("text", "op", "command", "prompt", "tool"):
            v = getattr(self, k)
            if v:
                d[k] = v
        if self.args:
            d["args"] = dict(self.args)
        return d


def _q(path: str | None, fallback: str) -> str:
    if not path:
        return fallback
    return f'"{path}"' if any(c in path for c in " \"'") else path


def _n(count: int, word: str, plural: str | None = None) -> str:
    return f"{count} {word if count == 1 else (plural or word + 's')}"


def _listed(names: Sequence[str]) -> str:
    shown = ", ".join(names[:MAX_LISTED])
    return shown + (f" and {len(names) - MAX_LISTED} more" if len(names) > MAX_LISTED else "")


@dataclass(frozen=True, slots=True)
class _Stage:
    id: str
    status: Status
    summary: str
    actions: tuple[Action, ...] = ()
    needs: tuple[str, ...] = ()
    details: Mapping[str, Any] = field(default_factory=lambda: {})


def evaluate(fi: FlowInputs) -> dict[str, Any]:
    """The flow document (``schema: copperlint/flow@0``) for ``fi``."""
    board = _q(fi.board_path, "BOARD.kicad_pcb")
    intent = _q(fi.intent_path, "copperlint/design_intent.yaml")
    live = fi.mode == "live"
    window = fi.mode in ("live", "offline")
    stages: dict[str, _Stage] = {}

    # parts -------------------------------------------------------------------------------------------
    update = Action(
        "kicad",
        "Update the board from the schematic",
        text="In the PCB editor: Tools > Update PCB from Schematic (F8), then place the new parts anywhere "
        "(outside the outline is fine).",
    )
    if fi.footprints == 0 or fi.nets == 0:
        why = "the board has no parts" if fi.footprints == 0 else "the parts have no nets"
        stages["parts"] = _Stage("parts", "todo", f"Not yet: {why}.", (update,))
    else:
        s = f"{_n(fi.footprints, 'part')}, {_n(fi.nets, 'net')}."
        if fi.unlinked:
            s += (
                f" {_n(len(fi.unlinked), 'part')} with nets but no schematic symbol "
                f"({_listed(fi.unlinked)}): update the board from the schematic if they should be there."
            )
        stages["parts"] = _Stage(
            "parts", "done", s, (update,), details={"unlinked": list(fi.unlinked)} if fi.unlinked else {}
        )

    # outline -----------------------------------------------------------------------------------------
    draw = Action(
        "kicad",
        "Draw the board outline",
        text="Draw one closed shape on the Edge.Cuts layer (Place > Rectangle, or File > Import > Graphics "
        "for a DXF). Edge connector tabs do not need to touch it yet.",
    )
    if fi.outline:
        stages["outline"] = _Stage("outline", "done", "The board has a closed Edge.Cuts outline.", (draw,))
    else:
        stages["outline"] = _Stage(
            "outline", "todo", "No Edge.Cuts outline: the placer has no board to place on.", (draw,)
        )

    # fab ---------------------------------------------------------------------------------------------
    fab_edit = Action(
        "file",
        "Name a fab profile",
        text=f"In {intent}, set project.fab_profile to a profile name (for example jlcpcb_4l_standard).",
    )
    fab_ui = Action("ui", "Choose a fab profile", op="fab")
    fab_actions = ((fab_ui,) if window else ()) + (fab_edit,)
    if fi.fab_profile:
        stages["fab"] = _Stage("fab", "done", f"Fab profile {fi.fab_profile}.", fab_actions)
    else:
        stages["fab"] = _Stage(
            "fab", "optional", "No fab profile: the rule defaults are used for clearances.", fab_actions
        )

    # datasheets --------------------------------------------------------------------------------------
    add_doc = Action(
        "cli",
        "Add a datasheet",
        command="copperlint documents add DATASHEET.pdf --mpn MPN",
    )
    missing = Action(
        "cli", "List the parts without one", command=f"copperlint documents missing --board {board}"
    )
    docs_ui = (Action("ui", "Add datasheets", op="documents"),) if window else ()
    if fi.footprints == 0:
        stages["datasheets"] = _Stage(
            "datasheets", "waiting", "Datasheets are matched to the parts on the board.", needs=("parts",)
        )
    elif fi.key_parts == 0:
        stages["datasheets"] = _Stage("datasheets", "done", "No ICs that need a datasheet.")
    elif not fi.missing_docs:
        stages["datasheets"] = _Stage(
            "datasheets",
            "done",
            f"Every key part has a stored datasheet ({_n(fi.key_parts, 'part group')}).",
            (*docs_ui, add_doc),
        )
    else:
        stages["datasheets"] = _Stage(
            "datasheets",
            "optional",
            f"{len(fi.missing_docs)} of {_n(fi.key_parts, 'key part')} without a stored datasheet "
            f"({_listed(fi.missing_docs)}). The planner cites limits only from stored datasheets.",
            (*docs_ui, add_doc, missing),
            details={"missing": list(fi.missing_docs)},
        )

    # plan --------------------------------------------------------------------------------------------
    plan_here = Action(
        "agent",
        "Plan with a coding agent",
        prompt="plan_board",
        text="In Claude Code: /mcp__copperlint__plan_board (the copperlint-planner skill). It writes "
        "proposed entries only.",
    )
    plan_import = Action(
        "cli",
        "Import a plan made elsewhere",
        command=f"copperlint intent propose-merge --intent {intent} --board {board} --from PLAN.yaml --write",
        text="A plan from another planner (any tool that writes copperlint/intent@0) comes in as proposed "
        "entries; entries that arrive approved are refused. Without --write it only shows the changes.",
    )
    import_ui = (Action("ui", "Import a plan file", op="import_plan"),) if window else ()
    entries = fi.proposed + fi.approved
    if entries:
        stages["plan"] = _Stage(
            "plan",
            "done",
            f"{_n(entries, 'intent entry', 'intent entries')} "
            f"({fi.approved} approved, {fi.proposed} proposed).",
            (plan_here, *import_ui, plan_import),
        )
    else:
        stages["plan"] = _Stage(
            "plan",
            "todo",
            "No design intent yet: the placer would follow the rule defaults only.",
            (plan_here, *import_ui, plan_import),
        )

    # approve -----------------------------------------------------------------------------------------
    review = Action(
        "cli", "Check the plan", command=f"copperlint intent check --intent {intent} --board {board}"
    )
    cited = Action(
        "cli", "Read the cited pages", command=f"copperlint documents cited --intent {intent} --board {board}"
    )
    approve = Action(
        "cli",
        "Approve (a person's action)",
        command=f'copperlint intent approve --intent {intent} --board {board} --by "YOUR NAME" ENTRY ...',
        text="Approve the entries you agree with; edit or delete the rest in the file. --all-proposed "
        "approves every proposed entry without errors.",
    )
    review_ui = (Action("ui", "Review and approve the plan", op="approve"),) if window else ()
    if entries == 0 and "plan" in fi.skipped:
        stages["approve"] = _Stage("approve", "skipped", "Nothing to approve: the plan stage was skipped.")
    elif entries == 0:
        stages["approve"] = _Stage(
            "approve", "waiting", "Nothing to approve yet.", (review,), needs=("plan",)
        )
    elif fi.intent_errors:
        stages["approve"] = _Stage(
            "approve",
            "todo",
            f"The intent file has {_n(fi.intent_errors, 'error')}; fix them first (the plan review in the "
            "window and intent check list them).",
            (*review_ui, review, approve),
        )
    elif fi.proposed:
        stages["approve"] = _Stage(
            "approve",
            "todo",
            f"{_n(fi.proposed, 'proposed entry', 'proposed entries')} "
            f"{'waits' if fi.proposed == 1 else 'wait'} for a person; only approved "
            "entries change the result.",
            (*review_ui, review, cited, approve),
        )
    else:
        stages["approve"] = _Stage(
            "approve", "done", f"{_n(fi.approved, 'entry', 'entries')} approved.", (*review_ui, review)
        )

    # assemble ----------------------------------------------------------------------------------------
    asm_agent = Action(
        "agent",
        "Plan and run it with a coding agent",
        prompt="assemble_board",
        tool="propose_assembly",
        text="In Claude Code: /mcp__copperlint__assemble_board. The copperlint-planner skill makes the plan "
        "(get_assembly kind proposal, then propose_assembly start proposal); assembly_step runs it one "
        "undoable step at a time.",
    )
    asm_plan = Action(
        "agent",
        "Write the proposed assembly plan",
        tool="propose_assembly",
        text="propose_assembly with start proposal writes the proposer's draft to copperlint/assembly.yaml "
        "(never the board). The review is optional; the run never waits on it.",
    )
    asm_review = Action(
        "file",
        "Review the plan",
        text="Optional: read copperlint/assembly.yaml (the clusters, their order and regions) and mark it "
        "reviewed in the copperlint window. Telling the agent to go on records the review as skipped.",
    )
    asm_actions = (asm_agent, asm_plan)
    asm = fi.assembly
    fresh = fi.found_placement == "ignore"
    movable = fi.unlocked if fresh else fi.movable
    counts = dict(asm.counts) if asm is not None and asm.exists else {}
    total = sum(counts.values())
    open_n = counts.get("todo", 0) + counts.get("staged", 0)
    if not fi.outline:
        stages["assemble"] = _Stage(
            "assemble", "waiting", "Assembly needs the board outline.", asm_actions, needs=("outline",)
        )
    elif total and not open_n:
        stages["assemble"] = _Stage(
            "assemble",
            "done",
            f"Every cluster is placed or skipped ({counts.get('placed', 0)} placed, "
            f"{counts.get('skipped', 0)} skipped).",
            asm_actions,
            details={"counts": counts},
        )
    elif movable < fi.assemble_min_parts and not total:
        stages["assemble"] = _Stage(
            "assemble",
            "optional",
            f"Small board ({_n(movable, 'unplaced movable part')}, the stage starts at "
            f"{fi.assemble_min_parts}): place it directly.",
            asm_actions,
        )
    elif total:
        done_n = counts.get("placed", 0) + counts.get("skipped", 0)
        extra = (asm_review,) if asm is not None and asm.review_effective == "none" else ()
        over = (
            " Starting fresh overrides the plan's placement (trusted): every unlocked part is staged anew."
            if fresh and asm is not None and asm.placement == "trusted"
            else ""
        )
        stages["assemble"] = _Stage(
            "assemble",
            "todo",
            f"{done_n} of {_n(total, 'cluster')} placed or skipped.{over}",
            (*asm_actions, *extra),
            needs=("outline",),
            details={"counts": counts},
        )
    elif asm is not None and asm.exists:
        stages["assemble"] = _Stage(
            "assemble", "todo", "The assembly plan has no clusters.", asm_actions, needs=("outline",)
        )
    else:
        stages["assemble"] = _Stage(
            "assemble",
            "todo",
            f"{_n(movable, 'movable part')}: too many to place in one run. Make an assembly plan, "
            "then place it cluster by cluster."
            + (" The plan is made for a fresh start: placement untrusted." if fresh else ""),
            asm_actions,
            needs=("outline",),
        )

    # place -------------------------------------------------------------------------------------------
    place_ui = Action("ui", "Run the placer from scratch", op="place", args={"mode": "scratch"})
    place_agent = Action(
        "agent",
        "Ask the agent to run the placer",
        tool="run_placer",
        text="run_placer with mode scratch: one undoable step.",
    )
    place_cli = Action(
        "cli",
        "Place into a copy",
        command=f"copperlint place {board} -o placed.kicad_pcb --mode scratch --split-edge-tabs",
    )
    place_actions = ((place_ui,) if window else ()) + (place_agent, place_cli)
    keep_ui = (
        (Action("ui", "Use the current placement again", op="found_placement", args={"mode": "keep"}),)
        if window
        else ()
    )
    tabs_off = [t.ref for t in fi.edge_tabs if not t.on_edge]
    unplaced = sorted({*fi.off_board, *tabs_off})
    if not fi.outline:
        stages["place"] = _Stage(
            "place", "waiting", "The placer needs the board outline.", place_actions, needs=("outline",)
        )
    elif fi.footprints == 0:
        stages["place"] = _Stage("place", "waiting", "No parts to place.", place_actions, needs=("parts",))
    elif fresh:
        if fi.unlocked:
            stages["place"] = _Stage(
                "place",
                "todo",
                f"Starting fresh: {_n(fi.unlocked, 'unlocked part')} to place (current positions ignored). "
                "Turn the switch off in the window when the new placement should count.",
                (*place_actions, *keep_ui),
                details={"found_placement": "ignore", "unlocked": fi.unlocked},
            )
        else:
            stages["place"] = _Stage(
                "place",
                "done",
                "Starting fresh, but no part is unlocked: nothing to place.",
                (*place_actions, *keep_ui),
            )
    elif unplaced:
        stages["place"] = _Stage(
            "place",
            "todo",
            f"{_n(len(unplaced), 'part')} not on the board yet ({_listed(unplaced)}).",
            place_actions,
            details={"off_board": unplaced},
        )
    else:
        stages["place"] = _Stage("place", "done", "Every part is on the board.", place_actions)

    # refine ------------------------------------------------------------------------------------------
    improve_ui = Action("ui", "Run the placer to improve", op="place", args={"mode": "improve"})
    loop = Action(
        "agent",
        "Let a coding agent fix the findings",
        prompt="place_board",
        text="In Claude Code: /mcp__copperlint__place_board (the copperlint-placer skill), or "
        "copperlint agent-place for a local model.",
    )
    drag = Action(
        "kicad",
        "Move parts yourself",
        text="Drag parts in KiCad; the score updates when you drop them. Parts you move are held: no agent "
        "moves them afterwards.",
    )
    refine_actions = ((improve_ui,) if window else ()) + (loop, drag)
    top = ", ".join(f"{r} {n}" for r, n in sorted(fi.hard_rules.items(), key=lambda kv: (-kv[1], kv[0]))[:4])
    if stages["place"].status != "done":
        stages["refine"] = _Stage(
            "refine", "waiting", "After the first placement.", refine_actions, needs=("place",)
        )
    elif fi.hard:
        stages["refine"] = _Stage(
            "refine",
            "todo",
            f"{_n(fi.hard, 'HARD finding')} ({top}). SOFT cost {fi.soft_cost:g}.",
            refine_actions,
            details={"hard_rules": dict(fi.hard_rules)},
        )
    else:
        stages["refine"] = _Stage(
            "refine",
            "done",
            f"No HARD findings. SOFT cost {fi.soft_cost:g}: lower it with the same tools if you like.",
            refine_actions,
        )

    # edges -------------------------------------------------------------------------------------------
    if fi.edge_tabs:
        open_tabs = [t for t in fi.edge_tabs if not t.joined]
        cut = [
            f"{t.ref}: cut the edge between ({t.ends_mm[0][0]:g}, {t.ends_mm[0][1]:g}) and "
            f"({t.ends_mm[1][0]:g}, {t.ends_mm[1][1]:g}) mm"
            for t in open_tabs
        ]
        edge_kicad = Action(
            "kicad",
            "Cut the board edge at each tab",
            text="Split the Edge.Cuts line under each tab at its two ends and delete the piece between them, "
            "so the tab closes the outline. " + "; ".join(cut),
        )
        edge_cli = Action(
            "cli",
            "Cut it in a placed copy",
            command=f"copperlint place {board} -o placed.kicad_pcb --split-edge-tabs",
        )
        edge_actions = (edge_kicad,) + (() if live else (edge_cli,))
        if not open_tabs:
            stages["edges"] = _Stage("edges", "done", "Every edge tab closes the outline.", edge_actions)
        elif any(not t.on_edge for t in open_tabs):
            stages["edges"] = _Stage(
                "edges", "waiting", "Place the edge connectors first.", edge_actions, needs=("place",)
            )
        else:
            stages["edges"] = _Stage(
                "edges",
                "todo",
                f"{_n(len(open_tabs), 'edge tab')} on the edge, but the outline still runs across; KiCad "
                "needs the edge cut at the tab ends.",
                edge_actions,
                details={
                    "tabs": [{"ref": t.ref, "ends_mm": [list(p) for p in t.ends_mm]} for t in open_tabs]
                },
            )
    elif fi.footprints == 0:
        stages["edges"] = _Stage("edges", "waiting", "No parts yet.", needs=("parts",))
    else:
        stages["edges"] = _Stage("edges", "done", "No edge connector tabs on this board.")

    # check -------------------------------------------------------------------------------------------
    drc_ui = Action("ui", "Run DRC", op="drc")
    drc_cli = Action("cli", "Lint with KiCad's DRC", command=f"copperlint lint {board} --drc")
    check_actions = ((drc_ui,) if window else ()) + (drc_cli,)
    if stages["refine"].status != "done":
        stages["check"] = _Stage(
            "check", "waiting", "After the HARD findings are cleared.", check_actions, needs=("refine",)
        )
    elif fi.drc_hard is None:
        stages["check"] = _Stage("check", "todo", "DRC has not run on this placement.", check_actions)
    elif fi.drc_hard:
        stages["check"] = _Stage(
            "check", "todo", f"KiCad DRC reports {_n(fi.drc_hard, 'error')} on this placement.", check_actions
        )
    else:
        passes = "KiCad DRC passes on this placement"
        if fi.drc_excluded:
            passes += f" ({_n(fi.drc_excluded, 'error')} excluded by a person)"
        stages["check"] = _Stage("check", "done", passes + ".", check_actions)

    # signoff -----------------------------------------------------------------------------------------
    sign_actions = (Action("ui", "Open the sign-off page", op="signoff"),) if window else ()
    signed = fi.signoff
    stale = None if signed is None else stale_reason(signed, fi.state_hash, fi.attestations_hash)
    if signed is None:
        stages["signoff"] = _Stage(
            "signoff", "optional", "A person can sign off the checked board.", sign_actions
        )
    elif stale is None:
        stages["signoff"] = _Stage("signoff", "done", f"Signed off by {signed.by}.", sign_actions)
    else:
        why = (
            "the board or the intent changed"
            if stale == "board_or_intent_changed"
            else "the attestations changed"
        )
        stages["signoff"] = _Stage(
            "signoff", "optional", f"Signed off by {signed.by}; stale: {why}.", sign_actions
        )

    # skips and order ---------------------------------------------------------------------------------
    out: list[dict[str, Any]] = []
    current: str | None = None
    for sid in STAGES:
        st = stages[sid]
        status: Status = st.status
        skip = fi.skipped.get(sid)
        if skip is not None and sid in SKIPPABLE and status != "done":
            status = "skipped"
        needs = [n for n in st.needs if _status_after_skip(stages[n], fi) not in ("done", "skipped")]
        if status == "waiting" and not needs:
            status = "todo"
        if current is None and status in ("todo", "waiting"):
            current = sid
        row: dict[str, Any] = {
            "id": sid,
            "title": TITLES[sid],
            "status": status,
            "summary": st.summary,
            "skippable": sid in SKIPPABLE,
            "actions": [a.as_dict() for a in st.actions],
        }
        if needs:
            row["needs"] = needs
        if skip is not None and status == "skipped":
            row["skipped"] = {"by": skip.by, "at": skip.at, "note": skip.note}
        if st.details:
            row["details"] = dict(st.details)
        out.append(row)
    nxt = (
        TITLES[current]
        if current is not None
        else "The board is placed and checked: route it in KiCad (copperlint wire joins pad pairs inside "
        "approved groups)."
    )
    doc: dict[str, Any] = {
        "schema": FLOW_SCHEMA,
        "mode": fi.mode,
        "board": fi.board_path,
        "intent": fi.intent_path,
        "current": current,
        "next": nxt,
        "stages": out,
    }
    if fresh:
        doc["found_placement"] = "ignore"
    if signed is not None:
        doc["signoff"] = {
            "by": signed.by,
            "at": signed.at,
            "current": stale is None,
            **({"stale_reason": stale} if stale else {}),
        }
    return doc


def _status_after_skip(st: _Stage, fi: FlowInputs) -> Status:
    if st.status != "done" and st.id in SKIPPABLE and st.id in fi.skipped:
        return "skipped"
    return st.status
