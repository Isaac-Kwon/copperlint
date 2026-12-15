"""The assembler chat at a hand card: no menu, no model call, one item naming the groups (HP-AC2)."""

from __future__ import annotations

from .asm_cards import stage_card
from .test_assembler_run import Sim, card_n


def hand_card(n: int = 3) -> dict[str, object]:
    c = stage_card()
    c.update(
        step_id="ha:cl-grp:1", n=n, plan_hash="ph1", phase="hand", needs_person=True, default=None,
        answers=["let_ai", "skip"],
        hand={
            "placement": "person", "state": "open", "open": ["cl-grp", "cl-two"],
            "local": {"hard": 0, "soft": 0.0},
        },
    )  # fmt: skip
    c["cluster"] = {**c["cluster"], "id": "cl-grp", "label": "Reference leaf"}
    c.pop("candidates", None)
    return c


def test_a_hand_card_waits_for_the_person_without_asking_the_model() -> None:
    sim = Sim([card_n(1), hand_card(), card_n(4)])
    run = sim.run()
    run.start("go")
    assert run.state == "waiting_person"
    assert sim.asked and len(sim.asked) == 1  # only the card before it was put to the model
    assert [a["answer"] for a in sim.answers()] != [] and len(sim.answers()) == 1
    item = sim.notices("needs_person")
    assert len(item) == 1 and item[0]["reason"] == "hand" and item[0]["step_id"] == "ha:cl-grp:1"
    assert item[0]["hand"] == ["cl-grp", "cl-two"] and "menu" not in item[0]
    assert "Hand placement tab" in item[0]["text"] and "Resume" in item[0]["text"]
    asked, answered = len(sim.asked), len(sim.answers())
    run.resume()  # still the same step: nothing is asked or answered, no second item
    assert run.state == "waiting_person" and len(sim.asked) == asked and len(sim.answers()) == answered
    assert len(sim.notices("needs_person")) == 1
    sim.i += 1  # the person pressed Done: the next card is another step
    run.resume()
    assert run.state == "done" and len(sim.asked) == asked + 1
