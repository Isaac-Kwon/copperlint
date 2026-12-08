"""Bridge write rules, retry queue and changed-only commits, against the in-memory fake."""

from __future__ import annotations

import pytest

from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.fake import FakeBackend, fake_bridge, pose
from copperlint.bridge.kicad_ipc.port import (
    ACTION_ALLOWLIST,
    BusyEvent,
    BusyTimeout,
    ConnectionState,
    CreatedItem,
    FootprintTransform,
    OverlayCircle,
    OverlayPolygon,
    OverlaySegment,
    Refused,
    RetryPolicy,
    RuleAreaSpec,
    Side,
    Step,
)

A, B, C, L = (f"00000000-0000-0000-0000-00000000000{i}" for i in "123L")
SEG = OverlaySegment((0, 0), (1_000_000, 0))
SQUARE = ((0, 0), (1_000_000, 0), (1_000_000, 1_000_000), (0, 1_000_000))


def board() -> tuple[Bridge, FakeBackend]:
    return fake_bridge([pose(A, 1, 2), pose(B, 10, 20, 90_000), pose(C), pose(L, 5, 5, locked=True)])


def assert_untouched(backend: FakeBackend, commits: int = 0) -> None:
    assert len(backend.commits) == commits
    assert not backend.commit_open
    assert backend.update_log == [] if commits == 0 else True


# ------------------------------------------------------------------ locked footprints (never moved)


def test_moving_a_locked_footprint_is_refused_and_nothing_is_sent() -> None:
    bridge, backend = board()
    with pytest.raises(Refused) as exc:
        bridge.apply_step(Step(transforms=(FootprintTransform(L, x=0),)))
    assert exc.value.reason == "locked" and exc.value.items == (L,)
    assert_untouched(backend)
    assert backend.pose(L) == pose(L, 5, 5, locked=True)


@pytest.mark.parametrize(
    "transform",
    [
        FootprintTransform(L, rot=90_000),
        FootprintTransform(L, side=Side.BOTTOM),
        FootprintTransform(L, lock=False),
        FootprintTransform(L, x=6, lock=True),
    ],
)
def test_every_change_to_a_locked_footprint_is_refused(transform: FootprintTransform) -> None:
    bridge, backend = board()
    with pytest.raises(Refused, match="locked"):
        bridge.apply_step(Step(transforms=(transform,)))
    assert_untouched(backend)


def test_one_locked_footprint_refuses_the_whole_step() -> None:
    bridge, backend = board()
    bridge.set_overlay_layer("User.1")
    step = Step(transforms=(FootprintTransform(A, x=100), FootprintTransform(L, x=0)), create=(SEG,))
    with pytest.raises(Refused, match="locked"):
        bridge.apply_step(step)
    assert backend.pose(A).x == 1
    assert_untouched(backend)


def test_a_no_op_on_a_locked_footprint_is_not_a_move() -> None:
    bridge, backend = board()
    result = bridge.apply_step(Step(transforms=(FootprintTransform(L, x=5, y=5, lock=True),)))
    assert not result.committed and result.unchanged == (L,)
    assert_untouched(backend)


def test_held_footprints_are_refused_like_locked_ones() -> None:
    bridge, backend = board()
    with pytest.raises(Refused) as exc:
        bridge.apply_step(Step(transforms=(FootprintTransform(A, x=0),)), held={A})
    assert exc.value.reason == "held"
    assert_untouched(backend)


def test_lock_taken_between_read_and_write_drops_the_commit() -> None:
    bridge, backend = board()
    backend.lock_on_write = {A}
    with pytest.raises(Refused, match="locked"):
        bridge.apply_step(Step(transforms=(FootprintTransform(A, x=0), FootprintTransform(B, x=0))))
    assert not backend.commit_open and backend.commits == []
    assert backend.pose(A).x == 1 and backend.pose(B).x == 10


def test_locking_an_unlocked_footprint_is_allowed() -> None:
    bridge, backend = board()
    result = bridge.apply_step(Step(transforms=(FootprintTransform(A, x=3, lock=True),)))
    assert result.committed and backend.pose(A).locked and backend.pose(A).x == 3


def test_unknown_footprint_and_duplicate_transforms_are_refused() -> None:
    bridge, backend = board()
    with pytest.raises(Refused, match="unknown_footprint"):
        bridge.apply_step(Step(transforms=(FootprintTransform("nope", x=0),)))
    with pytest.raises(Refused, match="bad_transform"):
        bridge.apply_step(Step(transforms=(FootprintTransform(A, x=0), FootprintTransform(A, y=0))))
    with pytest.raises(Refused, match="bad_transform"):
        bridge.apply_step(Step(transforms=(FootprintTransform(A, x=2**31),)))
    assert_untouched(backend)


# ------------------------------------------------------------------ write allowlist


@pytest.mark.parametrize(
    "layer", ["F.Cu", "B.Cu", "In1.Cu", "Edge.Cuts", "F.SilkS", "F.Fab", "Margin", "nope"]
)
def test_overlay_layer_must_be_a_user_drawing_layer(layer: str) -> None:
    bridge, _ = board()
    with pytest.raises(Refused) as exc:
        bridge.set_overlay_layer(layer)
    assert exc.value.reason == "layer_not_allowed"
    assert bridge.overlay_layer is None


def test_overlay_layer_must_be_enabled_and_is_never_enabled_by_copperlint() -> None:
    bridge, backend = board()
    with pytest.raises(Refused, match="layer_not_enabled"):
        bridge.set_overlay_layer("User.2")
    assert "User.2" not in backend.enabled


def test_overlays_need_a_chosen_layer() -> None:
    bridge, backend = board()
    with pytest.raises(Refused, match="overlay_layer_not_set"):
        bridge.apply_step(Step(create=(SEG,)))
    assert_untouched(backend)


def test_overlay_layer_disabled_after_choice_is_checked_before_each_step() -> None:
    bridge, backend = board()
    bridge.set_overlay_layer("User.1")
    backend.enabled.remove("User.1")
    with pytest.raises(Refused, match="layer_not_enabled"):
        bridge.apply_step(Step(create=(SEG,)))
    assert_untouched(backend)


def test_overlays_go_on_the_chosen_layer_and_ids_are_returned() -> None:
    bridge, backend = board()
    bridge.set_overlay_layer("Cmts.User")
    shapes = (SEG, OverlayPolygon(SQUARE, filled=True), OverlayCircle((0, 0), 500_000))
    result = bridge.apply_step(Step(create=shapes))
    assert result.committed and len(result.created) == 3
    live = backend.live_items()
    for item in result.created:
        assert item.kind == "overlay" and item.layers == ("Cmts.User",)
        assert live[item.uuid].layers == ("Cmts.User",)
    assert bridge.created_items() == result.created


@pytest.mark.parametrize(
    "shape",
    [
        OverlaySegment((0, 0), (1, 1), width=0),
        OverlayPolygon(((0, 0), (1, 1))),
        OverlayCircle((0, 0), 0),
        OverlaySegment((0, 0), (2**31, 0)),
    ],
)
def test_malformed_shapes_are_refused(shape: OverlaySegment | OverlayPolygon | OverlayCircle) -> None:
    bridge, backend = board()
    bridge.set_overlay_layer("User.1")
    with pytest.raises(Refused, match="bad_shape"):
        bridge.apply_step(Step(create=(shape,)))
    assert_untouched(backend)


@pytest.mark.parametrize(
    ("area", "reason"),
    [
        (RuleAreaSpec("keepout", ("F.Cu",), SQUARE), "rule_area_name"),
        (RuleAreaSpec("copperlint", ("F.Cu",), SQUARE), "rule_area_name"),
        (RuleAreaSpec("copperlint: spaced", ("F.Cu",), SQUARE), "rule_area_name"),
        (RuleAreaSpec("copperlint:k", ("User.1",), SQUARE), "rule_area_layer"),
        (RuleAreaSpec("copperlint:k", (), SQUARE), "rule_area_layer"),
        (RuleAreaSpec("copperlint:k", ("In2.Cu",), SQUARE), "layer_not_enabled"),
        (RuleAreaSpec("copperlint:k", ("F.Cu",), SQUARE[:2]), "bad_shape"),
    ],
)
def test_rule_areas_must_be_named_copperlint_and_on_enabled_copper(area: RuleAreaSpec, reason: str) -> None:
    bridge, backend = board()
    with pytest.raises(Refused) as exc:
        bridge.apply_step(Step(create=(area,)))
    assert exc.value.reason == reason
    assert_untouched(backend)


def test_valid_rule_area_is_created_and_recorded() -> None:
    bridge, backend = board()
    area = RuleAreaSpec("copperlint:HARD-KEEPOUT/U1", ("F.Cu", "B.Cu"), SQUARE, keepout_vias=True)
    result = bridge.apply_step(Step(create=(area,)))
    (item,) = result.created
    assert item.kind == "rule_area" and item.name == area.name
    assert backend.live_items()[item.uuid].kind == "rule_area"


def test_deleting_items_copperlint_did_not_create_is_refused() -> None:
    bridge, backend = board()
    foreign = backend.add_foreign_item("shape", ("User.1",))
    with pytest.raises(Refused) as exc:
        bridge.apply_step(Step(delete=(foreign,)))
    assert exc.value.reason == "not_created_by_copperlint"
    assert foreign in backend.live_items()


def test_adopting_a_non_copperlint_item_is_refused() -> None:
    bridge, _ = board()
    with pytest.raises(Refused):
        bridge.adopt_created([CreatedItem("x", "overlay", ("F.Cu",))])
    with pytest.raises(Refused):
        bridge.adopt_created([CreatedItem("x", "rule_area", ("F.Cu",), "user zone")])
    with pytest.raises(Refused):
        bridge.adopt_created([CreatedItem("x", "footprint", ())])


def test_adopted_id_pointing_at_a_different_item_is_refused() -> None:
    bridge, backend = board()
    copper = backend.add_foreign_item("zone", ("F.Cu",), "GND")
    bridge.adopt_created([CreatedItem(copper, "overlay", ("User.1",))])
    with pytest.raises(Refused, match="item_mismatch"):
        bridge.apply_step(Step(delete=(copper,)))
    assert copper in backend.live_items()


def test_clear_overlays_removes_exactly_the_created_items() -> None:
    bridge, backend = board()
    foreign = backend.add_foreign_item("shape", ("User.1",))
    bridge.set_overlay_layer("User.1")
    created = bridge.apply_step(Step(create=(SEG, SEG))).created
    area = bridge.apply_step(Step(create=(RuleAreaSpec("copperlint:a", ("F.Cu",), SQUARE),))).created
    result = bridge.clear_overlays()
    assert set(result.deleted) == {i.uuid for i in (*created, *area)}
    assert set(backend.live_items()) == {foreign}
    assert bridge.created_items() == ()
    assert len(backend.commits) == 3


def test_items_the_user_already_deleted_are_reported_missing() -> None:
    bridge, backend = board()
    bridge.set_overlay_layer("User.1")
    (item,) = bridge.apply_step(Step(create=(SEG,))).created
    backend.run_action("common.Interactive.undo")  # the user undid the overlay
    result = bridge.clear_overlays()
    assert not result.committed and result.missing == (item.uuid,)
    assert bridge.created_items() == ()


@pytest.mark.parametrize(
    "action",
    [
        "pcbnew.EditorControl.footprintProperties",
        "pcbnew.GlobalEdit.changeFootprints",
        "common.Control.quit",
        "",
    ],
)
def test_actions_outside_the_allowlist_are_refused(action: str) -> None:
    bridge, backend = board()
    with pytest.raises(Refused, match="action_not_allowed"):
        bridge.run_action(action)
    assert backend.actions == []


def test_allowlisted_actions_reach_kicad() -> None:
    bridge, backend = board()
    assert bridge.zoom_fit() and bridge.undo() and bridge.redo()
    assert backend.actions == [
        "common.Control.zoomFitObjects",
        "common.Interactive.undo",
        "common.Interactive.redo",
    ]
    assert all("." in a for a in ACTION_ALLOWLIST)


@pytest.mark.parametrize(
    "path",
    ["/fake/project/copy.kicad_pcb", "/fake/project/board.kicad_pcb", "relative/copy.kicad_pcb", "/x/c.pro"],
)
def test_save_copy_never_targets_the_project_folder(path: str) -> None:
    bridge, backend = board()
    with pytest.raises(Refused, match="unsafe_path"):
        bridge.save_copy(path)
    assert backend.saved_copies == []


def test_save_copy_to_another_folder(tmp_path: object) -> None:
    bridge, backend = board()
    import os

    target = os.path.join(str(tmp_path), "drc", "copy.kicad_pcb")
    bridge.save_copy(target)
    assert backend.saved_copies == [target]


# ------------------------------------------------------------------ one step = one commit, changed only


def test_moves_and_overlays_are_one_commit_and_one_undo() -> None:
    bridge, backend = board()
    bridge.set_overlay_layer("User.1")
    result = bridge.apply_step(
        Step(
            transforms=(FootprintTransform(A, x=100, rot=-90_000), FootprintTransform(B, y=-5, lock=True)),
            create=(SEG,),
            message="step 1",
        )  # fmt: skip
    )
    assert backend.commits == ["step 1"]
    assert backend.pose(A).rot == 270_000 and backend.pose(B).y == -5 and backend.pose(B).locked
    assert {p.uuid for p in result.before} == {A, B}
    bridge.undo()
    assert backend.pose(A) == pose(A, 1, 2) and backend.pose(B) == pose(B, 10, 20, 90_000)
    assert backend.live_items() == {}


def test_only_changed_footprints_are_sent() -> None:
    bridge, backend = board()
    step = Step(
        transforms=(
            FootprintTransform(A, x=1, y=2),
            FootprintTransform(B, x=11),
            FootprintTransform(C, rot=0),
        )
    )
    result = bridge.apply_step(step)
    assert backend.update_log == [(B,)]
    assert result.moved == (B,) and set(result.unchanged) == {A, C}


def test_a_step_with_nothing_to_change_opens_no_commit() -> None:
    bridge, backend = board()
    result = bridge.apply_step(Step(transforms=(FootprintTransform(A, x=1, rot=360_000),)))
    assert not result.committed
    assert_untouched(backend)


def test_changes_are_invisible_until_the_commit_is_pushed() -> None:
    bridge, backend = board()
    seen: list[int] = []
    original = backend.push_commit

    def spy(handle: object, message: str) -> None:
        seen.append(backend.pose(A).x)
        original(handle, message)

    backend.push_commit = spy  # type: ignore[method-assign]
    bridge.apply_step(Step(transforms=(FootprintTransform(A, x=500),)))
    assert seen == [1] and backend.pose(A).x == 500


# ------------------------------------------------------------------ busy KiCad: retry queue and pause


def test_busy_kicad_is_retried_with_bounded_backoff() -> None:
    sleeps: list[float] = []
    events: list[BusyEvent] = []
    bridge, backend = fake_bridge(
        [pose(A)],
        retry=RetryPolicy(initial_delay=0.05, factor=2, max_delay=0.2, max_total=5),
        sleep=sleeps.append,
        on_busy=events.append,
    )
    backend.busy_calls = 4
    result = bridge.apply_step(Step(transforms=(FootprintTransform(A, x=9),)))
    assert result.committed and backend.pose(A).x == 9
    assert sleeps == [0.05, 0.1, 0.2, 0.2]
    assert [e.busy for e in events] == [True, False]
    assert bridge.connection_state() is ConnectionState.CONNECTED


def test_busy_for_too_long_gives_up_and_leaves_nothing_applied() -> None:
    sleeps: list[float] = []
    events: list[BusyEvent] = []
    bridge, backend = fake_bridge(
        [pose(A)], retry=RetryPolicy(0.1, 2, 1.0, 3.0), sleep=sleeps.append, on_busy=events.append
    )
    backend.modal_open = True
    with pytest.raises(BusyTimeout):
        bridge.apply_step(Step(transforms=(FootprintTransform(A, x=9),)))
    assert sum(sleeps) <= 3.0 + 1e-9 and max(sleeps) <= 1.0
    assert bridge.connection_state() is ConnectionState.BUSY
    assert events and events[0].busy
    backend.modal_open = False
    assert backend.pose(A).x == 0 and not backend.commit_open


def test_modal_opening_inside_a_commit_drops_it() -> None:
    bridge, backend = fake_bridge([pose(A), pose(B)])
    bridge.set_overlay_layer("User.1")
    original = backend.create_shapes

    def open_modal(shapes):  # type: ignore[no-untyped-def]
        backend.modal_open = True
        return original(shapes)

    backend.create_shapes = open_modal  # type: ignore[method-assign]
    with pytest.raises(BusyTimeout):
        bridge.apply_step(Step(transforms=(FootprintTransform(A, x=9),), create=(SEG,)))
    assert not backend.commit_open and backend.commits == []
    assert backend.pose(A).x == 0 and backend.live_items() == {}


def test_reads_that_kicad_answers_while_busy_still_work() -> None:
    bridge, backend = board()
    backend.modal_open = True
    assert bridge.board_text().startswith("(kicad_pcb")
    assert bridge.selection() == ()


def test_pause_blocks_writes_until_resume() -> None:
    bridge, backend = board()
    bridge.pause()
    with pytest.raises(Refused, match="paused"):
        bridge.apply_step(Step(transforms=(FootprintTransform(A, x=0),)))
    with pytest.raises(Refused, match="paused"):
        bridge.undo()
    bridge.resume()
    assert bridge.apply_step(Step(transforms=(FootprintTransform(A, x=0),))).committed


def test_connection_states() -> None:
    bridge, backend = board()
    assert bridge.connection_state() is ConnectionState.CONNECTED
    backend.board_open = False
    assert bridge.connection_state() is ConnectionState.NO_BOARD
    backend.connected = False
    assert bridge.connection_state() is ConnectionState.DISCONNECTED


def test_placements_are_sorted_and_selection_round_trips() -> None:
    bridge, _ = board()
    assert [p.uuid for p in bridge.placements()] == sorted([A, B, C, L])
    bridge.select([A, B])
    assert bridge.selection() == (A, B)
    bridge.clear_selection()
    assert bridge.selection() == ()


def test_retry_policy_delays_are_bounded() -> None:
    delays = RetryPolicy(0.05, 2.0, 1.0, 30.0).delays()
    assert delays[:5] == [0.05, 0.1, 0.2, 0.4, 0.8] and max(delays) == 1.0
    assert sum(delays) <= 30.0


def test_side_changes_are_refused_because_kicad_cannot_undo_them_in_a_commit() -> None:
    bridge, backend = board()
    with pytest.raises(Refused) as exc:
        bridge.apply_step(
            Step(transforms=(FootprintTransform(A, x=5), FootprintTransform(B, side=Side.BOTTOM)))
        )
    assert exc.value.reason == "flip_unsupported" and exc.value.items == (B,)
    assert_untouched(backend)
    assert not bridge.apply_step(Step(transforms=(FootprintTransform(C, side=Side.TOP),))).committed


def test_reads_that_work_during_a_modal_do_not_end_the_busy_state() -> None:
    events: list[BusyEvent] = []
    bridge, backend = fake_bridge([pose(A)], on_busy=events.append)
    backend.modal_open = True
    with pytest.raises(BusyTimeout):
        bridge.placements()
    bridge.board_text()
    bridge.selection()
    assert [e.busy for e in events] == [True]
    assert bridge.connection_state() is ConnectionState.BUSY
    backend.modal_open = False
    bridge.placements()
    assert [e.busy for e in events] == [True, False]


def test_zoom_to_selection_actions_are_allowed_and_the_list_stays_closed() -> None:
    bridge, backend = board()
    assert bridge.zoom_selection() and bridge.run_action("common.Control.centerSelection")
    assert backend.actions == ["common.Control.zoomFitSelection", "common.Control.centerSelection"]
    assert {a for a in ACTION_ALLOWLIST if "Selection" in a} == set(backend.actions)
    assert len(ACTION_ALLOWLIST) == 10
