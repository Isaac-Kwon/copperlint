"""The assembler's text: system text, summary, step card, menu, answer parsing (pure, byte-identical)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from copperlint.chat import asm_prompt as ap
from copperlint.solver.assemble import policy

from .asm_cards import SUMMARY, card_set, eval_cards, fill_card, floor_card, stage_card

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "chat" / "asm_steps.txt"
GOLDEN_SYSTEM = Path(__file__).resolve().parents[2] / "golden" / "chat" / "asm_system.txt"


def _text(card: dict[str, Any], **kw: Any) -> str:
    return ap.render_step(card, SUMMARY, ap.build_menu(card), **kw)


def test_texts_are_byte_identical_and_within_limits() -> None:
    for card in card_set():
        menu = ap.build_menu(card)
        a = ap.render_step(card, SUMMARY, menu, note="n" * 500, person_note="p" * 500)
        b = ap.render_step(card, SUMMARY, menu, note="n" * 500, person_note="p" * 500)
        assert a == b
        body = ap.render_step(card, {}, menu)
        assert len(body) - len(ap._ANSWER_LINE_V2) - 1 <= ap.STEP_MAX  # pyright: ignore[reportPrivateUsage]
        assert len(ap.render_summary(SUMMARY)) <= ap.SUMMARY_MAX
        assert len(a) <= ap.SUMMARY_MAX + ap.STEP_MAX + 2 * ap.NOTE_MAX + 200
        assert ap.fit(ap.system_text(), a, 8192, ap.ASM_REPLY_TOKENS)[1]
    assert len(ap.system_text("x" * 5000)) <= ap.SYSTEM_MAX
    assert ap.system_text() == ap.system_text("")
    assert "[cut]" in ap.system_text("x" * 5000)


def test_golden_cards() -> None:
    cards = [stage_card(hard=0), floor_card(n_cands=3), fill_card()]
    got = "\n=====\n".join(_text(c, note="Last step: accepted; HARD 512 -> 509.") for c in cards) + "\n"
    if not GOLDEN.exists():  # first run writes it; review the diff before committing
        GOLDEN.write_text(got, encoding="utf-8", newline="\n")
    assert got == GOLDEN.read_text(encoding="utf-8").replace("\r\n", "\n")


def test_summary_line() -> None:
    line = ap.render_summary(SUMMARY)
    assert line.startswith("Plan: 11 placed, 1 staged, 0 skipped, 75 to do, 23 loose. Review: none. Last: ")
    many = {**SUMMARY, "warnings": ["a", "b", "c", "d", "e", "f", "g"], "last": SUMMARY["last"] * 6}
    assert line.count("committed") == 1
    assert ap.render_summary(many).count("committed") == 3
    assert ap.render_summary(many).count(",") < 30


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ('{"choose": [2]}', 2),
        ("2", 2),
        ("[2]", 2),
        ('{"answer": "skip"}', 3),
        ("skip", 3),
        ('{"answer": "choose", "index": 0}', None),  # no choose option in a stage menu: error below
        ("stop", None),
        ('{"choose": "stop"}', None),
        ('```json\n{"choose": [1]}\n```', 1),
    ],
)
def test_parse_step_answer_stage(text: str, want: int | None) -> None:
    menu = ap.build_menu(stage_card())
    if text.startswith('{"answer": "choose"'):
        with pytest.raises(ap.ChoiceError):
            ap.parse_step_answer(text, menu)
    else:
        assert ap.parse_step_answer(text, menu) == want


def test_parse_step_answer_errors_and_floor() -> None:
    menu = ap.build_menu(stage_card())
    for bad, needle in [
        ("9", "does not exist"),
        ("1, 2", "at most 1"),
        ("I would accept it", "reply with one JSON"),
    ]:
        with pytest.raises(ap.ChoiceError, match=needle):
            ap.parse_step_answer(bad, menu)
    floor = ap.build_menu(floor_card(n_cands=3))
    assert ap.parse_step_answer('{"answer": "choose", "index": 2}', floor) == 2
    with pytest.raises(ap.ChoiceError):  # "choose" without an index names several items
        ap.parse_step_answer('{"answer": "choose"}', floor)
    assert ap.parse_step_answer("retry", floor) == 3


def test_build_menu_order_and_exclusions() -> None:
    stage = ap.build_menu(stage_card())
    assert [m.answer for m in stage] == ["accept", "retry", "split", "skip"]
    assert [m.i for m in stage] == [0, 1, 2, 3]
    floor = ap.build_menu(floor_card(n_cands=3))
    assert [(m.answer, m.index) for m in floor] == [
        ("choose", 0),
        ("choose", 1),
        ("choose", 2),
        ("retry", None),
        ("split", None),
        ("skip", None),
    ]
    assert [m.answer for m in ap.build_menu(fill_card())] == ["accept", "retry", "skip"]
    for card in card_set():
        answers = {m.answer for m in ap.build_menu(card)}
        assert not answers & {"merge_into", "auto"}
    # a card's attempt counts the step asked: three failed answers are used up at attempt 4
    assert "retry" not in [m.answer for m in ap.build_menu(stage_card(hard=1, attempt=4))]
    assert "retry" in [m.answer for m in ap.build_menu(stage_card(hard=1, attempt=3))]


def test_default_marker_on_and_off() -> None:
    card = stage_card(hard=2)
    on = ap.build_menu(card)
    off = ap.build_menu(card, show_default=False)
    assert [m.text for m in on if m.text.endswith("(default)")] == [on[1].text]
    assert not any("(default)" in m.text for m in off)
    assert "[1] retry: stage it again with a new seed; the run was cut short" in _text(card)
    assert _text(card).count("(default)") == 1
    assert "(default)" not in ap.render_step(card, SUMMARY, off)


def test_default_index_agrees_with_policy() -> None:
    table = [
        (stage_card(hard=0), "accept"),
        (stage_card(hard=1, attempt=1), "retry"),
        (stage_card(hard=1, attempt=1, parts=5, capped=False), "split"),
        (stage_card(hard=1, attempt=1, parts=2, capped=False), "skip"),
        (stage_card(hard=1, attempt=3, parts=5), "retry"),
        (stage_card(hard=1, attempt=3, parts=5, capped=False), "split"),
        (stage_card(hard=1, attempt=4, parts=5), "split"),
        (stage_card(hard=1, attempt=4, parts=2), "skip"),
        (stage_card(hard=0, attempt=4, parts=5), "split"),
        (stage_card(hard=2, attempt=1, kind="block"), "split"),
        (floor_card(first_ok=2), "choose"),
        (floor_card(first_ok=5, attempt=1), "retry"),
        (floor_card(first_ok=5, attempt=2), "split"),
        (floor_card(first_ok=5, attempt=3), "split"),
        (fill_card(), "accept"),
    ]
    for card, want in table:
        menu = ap.build_menu(card)
        i = ap.default_index(card, menu)
        assert menu[i].answer == want == policy.decide(ap.policy_card(card)).action
    first_ok = floor_card(first_ok=2)
    assert ap.build_menu(first_ok)[ap.default_index(first_ok, ap.build_menu(first_ok))].index == 2


def _engine_view(card: dict[str, Any]) -> dict[str, Any]:
    """What the runner's ``auto`` hands ``policy.decide``: the failed answers are ``card.attempt - 1``."""
    cl = card.get("cluster") or {}
    view: dict[str, Any] = {
        "phase": card["phase"],
        "blocked": card.get("blocked"),
        "attempts": card["attempt"] - 1,
        "time_capped": card.get("time_capped", False),
        "has_children": "split" in card["answers"],
    }
    if card["phase"] == "stage":
        view |= {"local_hard": card["local"]["hard"], "members": cl["parts"], "kind": cl["kind"]}
    if card["phase"] == "floor":
        view["evicted"] = card["attempt"] > 1
        view["candidates"] = [
            {"index": c["i"], "new_hard": c["new_hard"], "d_hard": c["d"]["hard"]} for c in card["candidates"]
        ]
    return view


def test_chat_default_equals_policy_for_every_eval_card(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="copperlint.chat.asm_prompt"):
        for card in eval_cards() + card_set():
            if card.get("blocked"):
                continue
            ans = policy.decide(_engine_view(card))
            for style in ap.STYLES:
                menu = ap.build_menu(card, style=style)
                got = menu[ap.default_index(card, menu)]
                assert (got.answer, got.index) == (ans.action, ans.candidate), (card["step_id"], style)
            assert card["default"] == ans.action, card["step_id"]
    assert "differs" not in caplog.text


def test_default_index_blocked_and_card_wins(caplog: pytest.LogCaptureFixture) -> None:
    blocked = {**stage_card(), "blocked": "held"}
    assert ap.default_index(blocked, ap.build_menu(blocked)) == -1
    card = {**stage_card(), "default": "skip"}
    menu = ap.build_menu(card)
    with caplog.at_level("WARNING"):
        assert menu[ap.default_index(card, menu)].answer == "skip"
    assert "differs" in caplog.text


def test_step_args_and_reask() -> None:
    card = floor_card(n_cands=3)
    menu = ap.build_menu(card)
    assert ap.step_args(card, menu[2]) == {"answer": "choose", "step_id": card["step_id"], "index": 2}
    assert ap.step_args(card, menu[3]) == {"answer": "retry", "step_id": card["step_id"]}
    assert ap.reask_note("bad").startswith("Your reply was not usable: bad. Reply with one JSON object")


def test_fit_shrinks_then_reports() -> None:
    card = stage_card()
    user = ap.render_step(card, SUMMARY, ap.build_menu(card), note="Last step: ok.", person_note="x" * 300)
    system = ap.system_text()
    assert ap.fit(system, user, 8192, 512) == (user, True)
    small, ok = ap.fit(system, user, 1800, 512)  # budget 1.5 * tokens must be <= 0.7 * 1800 - 512 = 748
    assert len(small) < len(user)
    assert "The person says" not in small
    assert isinstance(ok, bool)
    _, none_fit = ap.fit(system, user, 1000, 512)
    assert none_fit is False


def test_import_has_no_side_effects() -> None:
    code = (
        "import sys, copperlint.chat.asm_prompt\n"
        "bad = [m for m in sys.modules if m.startswith(('kipy', 'copperlint.bridge', 'copperlint.mcp', "
        "'copperlint.chat.manager', 'copperlint.daemon.service', 'copperlint.dashboard'))]\n"
        "print(bad)\n"
    )
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
    assert out.stderr == ""


def test_eval_cards_cover_the_hard_cases() -> None:
    cards = eval_cards()
    assert len(cards) >= 60
    seen: set[tuple[str, str]] = set()
    for card in cards:
        menu = ap.build_menu(card)
        d = ap.default_index(card, menu)
        if card.get("blocked"):
            assert d == -1
            seen.add((card["phase"], "blocked"))
            continue
        assert menu[d].answer == card["default"], card["step_id"]
        seen.add((card["phase"], menu[d].answer))
        assert ap.fit(ap.system_text(), ap.render_step(card, SUMMARY, menu), 8192, ap.ASM_REPLY_TOKENS)[1]
    for want in (
        ("stage", "accept"),
        ("stage", "retry"),
        ("stage", "split"),
        ("stage", "skip"),
        ("stage", "blocked"),
        ("floor", "choose"),
        ("floor", "retry"),
        ("floor", "split"),
        ("floor", "skip"),
        ("fill", "accept"),
    ):
        assert want in seen


def test_v2_text_states_the_rule_and_consequences() -> None:
    system = ap.system_text()
    assert len(system) <= ap.SYSTEM_MAX
    assert "local HARD is 0, choose accept" in system and "RAISES HARD" in system
    bad = floor_card(first_ok=2)
    text = _text(bad)
    assert text.count("RAISES HARD") == 2 and text.count("OK, adds no HARD") == 3
    assert "although local HARD is 2" in _text(stage_card(hard=2))
    assert "local HARD is 0, nothing to fix" in _text(stage_card())


def test_v1_style_is_kept_as_an_option() -> None:
    card = stage_card(hard=2)
    menu = ap.build_menu(card, style="v1")
    assert [m.text for m in menu][1] == "retry: stage it again with a new seed (default)"
    assert ap.system_text(style="v1") != ap.system_text()
    text = ap.render_step(card, SUMMARY, menu, style="v1")
    assert text.endswith(ap._ANSWER_LINE)  # pyright: ignore[reportPrivateUsage]
    assert "must-not rule" not in text


def test_review_state_reads_the_object_or_a_string() -> None:
    assert ap.review_state({"state": "reviewed", "by": "human:a", "at": "t"}) == "reviewed"
    assert ap.review_state("skipped") == "skipped"
    assert ap.review_state(None) == "none" and ap.review_state({"by": "x"}) == "none"
    line = ap.render_summary({**SUMMARY, "review": {"state": "reviewed", "by": "h", "at": "t"}})
    assert "Review: reviewed." in line and "{" not in line


def test_v3_text_states_the_current_rule() -> None:
    system = ap.system_text(style="v3")
    assert len(system) <= ap.SYSTEM_MAX
    assert "retry only when the run was cut short" in system
    assert "choose retry while retry is offered" not in system
    assert "choose retry while retry is offered" in ap.system_text(style="v2")
    assert ap.ASM_PROMPT_VERSION == 4 and "v3" in ap.STYLES


def test_v3_step_says_whether_the_run_was_cut_short() -> None:
    cut = stage_card(hard=2)
    own = stage_card(hard=2, capped=False)
    text_cut = ap.render_step(cut, SUMMARY, ap.build_menu(cut, style="v3"), style="v3")
    text_own = ap.render_step(own, SUMMARY, ap.build_menu(own, style="v3"), style="v3")
    assert "Run: cut short" in text_cut and "the run was cut short" in text_cut
    assert "Run: ended on its own." in text_own and "a new seed rarely helps" in text_own
    assert "Run:" not in ap.render_step(cut, SUMMARY, ap.build_menu(cut), style="v2")
    for card in eval_cards():
        menu = ap.build_menu(card, style="v3")
        if menu:
            assert ap.fit(
                ap.system_text(style="v3"), ap.render_step(card, SUMMARY, menu, style="v3"), 8192, 512
            )[1]


def test_a_card_names_the_parts_their_tracks_hold() -> None:
    """A part the run never moves because its copper holds it is named, as a held part is; a card without
    one reads as before."""
    card = {**stage_card(hard=0), "copper_held": [f"C{i}" for i in range(1, 15)]}
    text = _text(card)
    assert "Held by their tracks (cannot move): C1, C2" in text
    assert "Held by their tracks" not in _text(stage_card(hard=0))


@pytest.mark.parametrize(
    ("phase", "answers"),
    [
        ("anchor", ["accept", "skip"]),
        ("compact", ["accept", "skip"]),
        ("refine", ["accept", "retry", "skip"]),
    ],
)
@pytest.mark.parametrize("style", ["v1", "v2", "v3"])
def test_the_phases_between_floor_and_fill_have_a_menu(phase: str, answers: list[str], style: str) -> None:
    card = {**fill_card(), "step_id": f"{phase[:2]}:board:1", "phase": phase, "answers": answers}
    menu = ap.build_menu(card, style=style)
    assert [m.answer for m in menu] == answers
    assert menu[0].text.endswith("(default)")  # the policy accepts these
    assert ap.default_index(card, ap.build_menu(card, show_default=False, style=style)) == 0
    assert ap.fit(ap.system_text(style=style), ap.render_step(card, SUMMARY, menu, style=style), 8192, 512)[1]
    narrowed = ap.build_menu({**card, "answers": ["skip"]}, style=style)
    assert [m.answer for m in narrowed] == ["skip"]


@pytest.mark.parametrize("style", ["v1", "v2", "v3"])
def test_v4_text_names_the_late_phases(style: str) -> None:
    system = ap.system_text(style=style)
    if style == "v1":
        assert "- anchor (" not in system
    else:
        cut = system.index("Answer with one JSON object")
        for word in ("- anchor (", "compact (", "refine ("):
            assert system.count(word) == 1
            assert system.index(word) < cut
    assert len(ap.system_text("x" * 5000, style=style)) <= ap.SYSTEM_MAX
    assert "[cut]" in ap.system_text("x" * 5000, style=style)


def test_v4_decision_request_carries_the_refine_line() -> None:
    card = {**fill_card(), "step_id": "re:board:1", "phase": "refine", "answers": ["accept", "retry", "skip"]}
    menu = ap.build_menu(card)
    body = ap.render_step(card, SUMMARY, menu)
    instructions = ap.decision_request(ap.system_text(), body, menu)[0]
    assert "refine (" in instructions
    assert instructions.endswith(ap.DECIDE_QUESTION)
    assert "JSON" not in instructions


def test_golden_system() -> None:
    got = ap.system_text(style="v3") + "\n=====\n" + ap.system_text(style="v2") + "\n"
    if not GOLDEN_SYSTEM.exists():  # first run writes it; review the diff before committing
        GOLDEN_SYSTEM.write_text(got, encoding="utf-8", newline="\n")
    assert got == GOLDEN_SYSTEM.read_text(encoding="utf-8").replace("\r\n", "\n")
