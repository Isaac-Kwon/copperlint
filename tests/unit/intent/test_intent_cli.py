"""``copperlint intent ...`` end to end on a committed fixture board and its mined draft."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from copperlint.cli import main
from copperlint.intent.lint import dumps_intent, loads_intent
from copperlint.tools.label_miner import mine_board

ROOT = Path(__file__).resolve().parents[3]
BOARD_SRC = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    shutil.copy(BOARD_SRC, tmp_path / "board.kicad_pcb")
    return tmp_path


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_draft(project: Path) -> Path:
    res = mine_board("board", (project / "board.kicad_pcb").read_text(encoding="utf-8"))
    p = project / "draft.yaml"
    p.write_text(dumps_intent(res.doc), encoding="utf-8")
    return p


def run(*args: Any) -> int:
    return main([str(a) for a in args])


def test_merge_check_approve_flow_with_default_path(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    board = project / "board.kicad_pcb"
    before = sha(board)
    draft = write_draft(project)
    target = project / "copperlint" / "design_intent.yaml"
    assert run("intent", "propose-merge", "--board", board, "--from", draft) == 0
    assert not target.exists()  # dry run by default
    assert run("intent", "propose-merge", "--board", board, "--from", draft, "--write") == 0
    assert target.is_file()
    first = target.read_text(encoding="utf-8")
    assert run("intent", "propose-merge", "--board", board, "--from", draft, "--write") == 0
    assert target.read_text(encoding="utf-8") == first  # idempotent on disk
    capsys.readouterr()
    assert run("intent", "check", "--board", board) == 0
    doc = loads_intent(first)
    assert all(e["status"] == "proposed" for k in ("anchors", "net_classes") for e in doc.get(k, []))

    ref = f"anchors/{doc['anchors'][0]['id']}"
    assert run("intent", "approve", "--board", board, ref) == 2  # needs --by
    assert run("intent", "approve", "--board", board, ref, "--by", "ai") == 2  # not a person
    assert target.read_text(encoding="utf-8") == first
    assert (
        run(
            "intent", "approve", "--board", board, ref, "--by", "Ada Lovelace", "--at", "2026-12-07T10:00:00Z"
        )
        == 0
    )
    new = loads_intent(target.read_text(encoding="utf-8"))
    assert new["anchors"][0]["status"] == "approved"
    assert new["anchors"][0]["provenance"]["approved_by"] == "Ada Lovelace"
    log = (project / "copperlint" / "design_intent.approvals.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(log) == 1 and json.loads(log[0])["entry"] == ref
    assert run("intent", "check", "--board", board) == 0

    # an edit of the approved entry behind the tool's back is reported
    new["anchors"][0]["overhang_mm"] = 9
    target.write_text(dumps_intent(new), encoding="utf-8")
    capsys.readouterr()
    assert run("intent", "check", "--board", board, "--json") == 1
    out = json.loads(capsys.readouterr().out)
    assert any(f["code"] == "approved-entry-modified" for f in out["findings"])
    assert sha(board) == before  # the board file is never written


def test_approve_refuses_in_an_agent_session(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = write_draft(project)
    target = project / "design_intent.yaml"
    assert run("intent", "propose-merge", "--intent", target, "--from", draft, "--write") == 0
    monkeypatch.setenv("COPPERLINT_AGENT", "1")
    capsys.readouterr()
    assert run("intent", "approve", "--intent", target, "--all-proposed", "--by", "Ada") == 2
    assert "agent session" in capsys.readouterr().err


def test_all_proposed_and_auto_policy(project: Path) -> None:
    board = project / "board.kicad_pcb"
    draft = write_draft(project)
    target = project / "copperlint" / "design_intent.yaml"
    assert run("intent", "propose-merge", "--board", board, "--from", draft, "--write") == 0
    # the builtin policy approves nothing
    assert run("intent", "approve", "--board", board, "--auto") == 0
    assert all(
        e["status"] == "proposed" for e in loads_intent(target.read_text(encoding="utf-8"))["net_classes"]
    )
    # an owner-written policy approves matching, clean, evidenced entries
    policy = project / "copperlint" / "policy.yaml"
    policy.write_text(
        "schema: copperlint/approval-policy@0\nauto_approve:\n"
        "  - {name: nets, kinds: [net_classes], by: [auto], require_evidence: false}\n",
        encoding="utf-8",
    )
    doc = loads_intent(target.read_text(encoding="utf-8"))
    doc["approval_policy"] = {"ref": "policy.yaml"}
    target.write_text(dumps_intent(doc), encoding="utf-8")
    assert run("intent", "approve", "--board", board, "--auto", "--at", "2026-12-07T10:00:00Z") == 0
    after = loads_intent(target.read_text(encoding="utf-8"))
    stamped = [e for e in after["net_classes"] if e["status"] == "approved"]
    assert stamped and all(e["provenance"]["approved_by"] == "policy:nets" for e in stamped)
    assert all(e["status"] == "proposed" for e in after.get("anchors", []))
    assert run("intent", "approve", "--intent", target, "--auto") == 2  # --auto needs the board


def test_policy_hash_mismatch_is_refused(project: Path) -> None:
    board = project / "board.kicad_pcb"
    target = project / "copperlint" / "design_intent.yaml"
    assert run("intent", "propose-merge", "--board", board, "--from", write_draft(project), "--write") == 0
    (project / "copperlint" / "policy.yaml").write_text(
        "schema: copperlint/approval-policy@0\n", encoding="utf-8"
    )
    doc = loads_intent(target.read_text(encoding="utf-8"))
    doc["approval_policy"] = {"ref": "policy.yaml", "hash": "sha256:" + "0" * 64}
    target.write_text(dumps_intent(doc), encoding="utf-8")
    assert run("intent", "approve", "--board", board, "--auto") == 2


def test_damaged_log_blocks_further_approvals(project: Path) -> None:
    board = project / "board.kicad_pcb"
    target = project / "copperlint" / "design_intent.yaml"
    assert run("intent", "propose-merge", "--board", board, "--from", write_draft(project), "--write") == 0
    doc = loads_intent(target.read_text(encoding="utf-8"))
    refs = [f"net_classes/{e['id']}" for e in doc["net_classes"][:2]]
    assert run("intent", "approve", "--intent", target, refs[0], "--by", "Ada") == 0
    log = target.with_suffix(".approvals.jsonl")
    rec = json.loads(log.read_text(encoding="utf-8"))
    rec["approved_by"] = "Mallory"
    log.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    assert run("intent", "approve", "--intent", target, refs[1], "--by", "Ada") == 2


def test_the_board_and_kicad_files_are_never_a_write_target(project: Path) -> None:
    board = project / "board.kicad_pcb"
    before = sha(board)
    draft = write_draft(project)
    assert run("intent", "propose-merge", "--intent", board, "--from", draft, "--write") == 2
    assert (
        run("intent", "propose-merge", "--intent", project / "x.kicad_pro", "--from", draft, "--write") == 2
    )
    assert sha(board) == before


def test_a_draft_that_does_not_validate_is_refused(project: Path) -> None:
    bad = project / "bad.yaml"
    bad.write_text("schema: copperlint/intent@0\nproject: {name: x}\ngroups: [{id: A}]\n", encoding="utf-8")
    assert run("intent", "propose-merge", "--intent", project / "i.yaml", "--from", bad, "--write") == 2
    assert not (project / "i.yaml").exists()


def test_check_exit_codes_and_json_are_deterministic(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = project / "i.yaml"
    f.write_text(
        "schema: copperlint/intent@0\nproject: {name: x}\n"
        "groups:\n  - {id: G, components: [C99], provenance: {by: ai}, status: proposed}\n",
        encoding="utf-8",
    )
    board = project / "board.kicad_pcb"
    assert run("intent", "check", "--intent", f, "--board", board, "--strict") == 1  # unknown-name warning
    assert run("intent", "check", "--intent", f, "--board", board) == 0
    outs = []
    for _ in range(2):
        capsys.readouterr()
        run("intent", "check", "--intent", f, "--board", board, "--json")
        outs.append(capsys.readouterr().out)
    assert outs[0] == outs[1] and "unknown-name" in outs[0]
    assert run("intent", "check", "--intent", project / "missing.yaml") == 2
    assert run("intent", "check") == 2


def test_diff_command(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    a, b = project / "a.yaml", project / "b.yaml"
    doc = {"schema": "copperlint/intent@0", "project": {"name": "x"}}
    a.write_text(dumps_intent(doc), encoding="utf-8")
    b.write_text(
        dumps_intent(
            {
                **doc,
                "groups": [
                    {"id": "G", "components": ["C1"], "provenance": {"by": "ai"}, "status": "proposed"}
                ],
            }
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert run("intent", "diff", a, b) == 0
    assert capsys.readouterr().out.startswith("+ groups/G")


def test_policy_file_that_fails_the_schema_is_refused(project: Path) -> None:
    board = project / "board.kicad_pcb"
    target = project / "copperlint" / "design_intent.yaml"
    assert run("intent", "propose-merge", "--board", board, "--from", write_draft(project), "--write") == 0
    (project / "copperlint" / "policy.yaml").write_text(
        "schema: copperlint/approval-policy@0\n"
        "auto_approve:\n  - {name: a, kinds: [groups], by: [auto], bogus: 1}\n",
        encoding="utf-8",
    )
    doc = loads_intent(target.read_text(encoding="utf-8"))
    doc["approval_policy"] = {"ref": "policy.yaml"}
    target.write_text(dumps_intent(doc), encoding="utf-8")
    assert run("intent", "approve", "--board", board, "--auto") == 2


def test_check_with_a_board_judges_full_board_attestations_by_the_state_hash(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from copperlint.pipeline import lint_board

    board = project / "board.kicad_pcb"
    target = project / "intent.yaml"
    target.write_text(
        dumps_intent({"schema": "copperlint/intent@0", "project": {"name": "t"}}), encoding="utf-8"
    )
    state = lint_board(board, intent=target).report["body"]["state_hash"]

    def codes(sh: str) -> set[str]:
        doc = {
            "schema": "copperlint/intent@0",
            "project": {"name": "t"},
            "attestations": [
                {
                    "item": "MANUAL-TIDY",
                    "by": "Ada",
                    "at": "2026-12-07T10:00:00Z",
                    "state_hash": sh,
                    "verdict": "pass",
                }
            ],
        }
        target.write_text(dumps_intent(doc), encoding="utf-8")
        capsys.readouterr()
        run("intent", "check", "--intent", target, "--board", board, "--json")
        return {f["code"] for f in json.loads(capsys.readouterr().out)["findings"]}

    assert "attestation-stale" not in codes(state)
    assert "attestation-stale" in codes("sha256:" + "0" * 64)


def test_expand_turns_an_approved_interface_into_a_proposed_draft(project: Path) -> None:
    board = project / "board.kicad_pcb"
    before = sha(board)
    intent = project / "copperlint" / "design_intent.yaml"
    intent.parent.mkdir()
    doc = {
        "schema": "copperlint/intent@1",
        "project": {"name": "t"},
        "interfaces": [
            {
                "id": "can",
                "profile": "builtin:ethernet_mdi@1",
                "status": "approved",
                "provenance": {"by": "human"},
                "bind": {"pairs": [{"p": "/CANH", "n": "/CANL"}]},
                "params": {"max_skew_mm": 2},
            }
        ],
    }
    intent.write_text(dumps_intent(doc), encoding="utf-8")
    out = project / "draft.yaml"
    assert run("intent", "expand", "--board", board, "--intent", intent, "--out", out) == 0
    draft = loads_intent(out.read_text(encoding="utf-8"))
    entries = [e for k in ("net_classes", "diff_pairs", "limits") for e in draft.get(k, [])]
    assert entries
    assert all(e["status"] == "proposed" for e in entries)
    assert sha(board) == before
