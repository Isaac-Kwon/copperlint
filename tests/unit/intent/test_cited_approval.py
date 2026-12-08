"""``builtin:cited-limits``: auto-approval of verified, tightening limits; agent guards; stale entries."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from cited_support import (
    C1,
    QUOTE,
    U1,
    board_with_parts,
    intent_with,
    limit_entry,
    make_store,
    unit_info,
)
from intent_support import clone
from support.mkpdf import make_pdf

from copperlint.intent.approval import (
    BUILTIN_CITED_LIMITS,
    BUILTIN_NONE,
    ApprovalError,
    apply_agent_change,
    approve,
    approve_by_policy,
    builtin_policy,
    log_records,
    parse_policy,
    verify_agent_change,
    verify_log,
)
from copperlint.intent.citation_lint import citation_findings
from copperlint.intent.entries import entries_by_ref
from copperlint.intent.evidence import LimitFacts, cited_ok, stale_parts
from copperlint.io.documents import check_entry_citations

AT = "2026-12-08T10:00:00Z"
FACTS = LimitFacts("mm", "lower", baseline=3.0)
NOT_PYPDF = "needs the child-process extractor"


def run_policy(
    tmp_path: Path,
    mutate: Any = None,
    *,
    facts: LimitFacts | None = FACTS,
    stale: bool = False,
    clean: bool = True,
    policy: Any = BUILTIN_CITED_LIMITS,
    pages: Any = None,
) -> tuple[dict[str, Any], list[Any], list[Any]]:
    static = board_with_parts()
    store, doc_id = make_store(tmp_path) if pages is None else make_store(tmp_path, pages)
    e = limit_entry(static, doc_id)
    if mutate:
        mutate(e)
    d = intent_with(e)
    checks = check_entry_citations(e, store, static, d, param_info=unit_info)
    ok = cited_ok(
        {"limits/L1": e},
        {"limits/L1": checks},
        {"limits/L1": facts},
        stale=["limits/L1"] if stale else [],
        clean=["limits/L1"] if clean else [],
    )
    new, done = approve_by_policy(
        d,
        policy,
        at=AT,
        clean=["limits/L1"] if clean else [],
        cited_ok=ok,
        checks={"limits/L1": [c.as_log() for c in checks]},
    )
    return new, done, checks


def test_verified_tightening_entry_is_approved_by_policy(tmp_path: Path) -> None:
    new, done, _ = run_policy(tmp_path)
    e = new["limits"][0]
    assert e["status"] == "approved" and e["provenance"]["approved_by"] == "policy:cited-limits"
    assert [a.ref for a in done] == ["limits/L1"]
    recs = log_records("sha256:" + "0" * 64, 0, done, AT, checks_version="copperlint test; pypdf")
    assert recs[0]["checks"][0]["status"] == "found" and recs[0]["checks"][0]["value_check"] == "match"
    assert recs[0]["checks_version"] == "copperlint test; pypdf"
    assert verify_log(recs) == []


def test_log_without_checks_is_unchanged(tmp_path: Path) -> None:
    new, done = approve(
        intent_with(limit_entry(board_with_parts(), "sha256:" + "1" * 64)), ["limits/L1"], by="Ada", at=AT
    )
    assert "checks" not in log_records("sha256:" + "0" * 64, 0, done, AT)[0]


def test_default_policy_approves_nothing(tmp_path: Path) -> None:
    new, done, _ = run_policy(tmp_path, policy=BUILTIN_NONE)
    assert done == [] and new["limits"][0]["status"] == "proposed"


def set_quote(q: str):  # noqa: ANN201
    def f(e: dict[str, Any]) -> None:
        e["citations"][0]["quote"] = q

    return f


def set_(**kw: Any):  # noqa: ANN201
    def f(e: dict[str, Any]) -> None:
        e.update(kw)

    return f


def cit(**kw: Any):  # noqa: ANN201
    def f(e: dict[str, Any]) -> None:
        e["citations"][0].update(kw)

    return f


def direction_differs(e: dict[str, Any]) -> None:
    e["citations"][0].update(page=3, quote="Keep U2 at least 3 mm away from the inductor.")
    e["value"] = 3.0


FAILING = {
    "quote not found": (set_quote("Place C1 within 2.5 mm of pin VIN."), {}),
    "cited on another page": (cit(page=1), {}),
    "ref_text only": (set_(citations=[{"ref_text": "App note 3", "quote": QUOTE}]), {}),
    "number differs": (set_(value=2.5), {}),
    "direction differs": (direction_differs, {}),
    "other part's document": (cit(mpn="LM2596SX-5.0"), {}),
    "no part number": (lambda e: e["citations"][0].pop("mpn"), {}),
    "flag value": (set_(value=True), {}),
    "string value": (set_(value="soft"), {}),
    "loosening": (set_(value=2.0), {"facts": LimitFacts("mm", "lower", baseline=1.5)}),
    "no stricter direction": (None, {"facts": LimitFacts("mm", None, baseline=3.0)}),
    "unknown baseline": (None, {"facts": LimitFacts("mm", "lower", baseline=None)}),
    "unbound": (lambda e: e.pop("bound"), {}),
    "stale": (None, {"stale": True}),
    "linter finding": (None, {"clean": False}),
}


@pytest.mark.parametrize("case", sorted(FAILING))
def test_each_failed_condition_leaves_the_entry_proposed(tmp_path: Path, case: str) -> None:
    mutate, kw = FAILING[case]
    new, done, _ = run_policy(tmp_path, mutate, **kw)
    assert done == [] and new["limits"][0]["status"] == "proposed", case


def test_human_may_approve_the_loosening_entry(tmp_path: Path) -> None:
    static = board_with_parts()
    e = limit_entry(static, "sha256:" + "1" * 64, value=6.0)
    new, done = approve(intent_with(e), ["limits/L1"], by="Ada Lovelace", at=AT)
    assert new["limits"][0]["provenance"]["approved_by"] == "Ada Lovelace" and len(done) == 1


def test_only_ai_provenance_qualifies(tmp_path: Path) -> None:
    new, done, _ = run_policy(tmp_path, lambda e: e["provenance"].update(by="skill"))
    assert done == []


def test_policy_file_must_require_verified_citations_for_limits() -> None:
    base = {"schema": "copperlint/approval-policy@0"}
    with pytest.raises(ApprovalError):
        parse_policy("p", {**base, "auto_approve": [{"name": "x", "kinds": ["limits"], "by": ["ai"]}]})
    p = parse_policy(
        "p",
        {
            **base,
            "auto_approve": [
                {
                    "name": "x",
                    "kinds": ["limits"],
                    "by": ["ai"],
                    "require_verified_citation": True,
                    "require_evidence": False,
                }
            ],
        },
    )
    assert p.auto[0].require_verified_citation and p.auto[0].tighten_only
    assert (
        builtin_policy("builtin:none") is BUILTIN_NONE
        and builtin_policy("cited-limits") is BUILTIN_CITED_LIMITS
    )
    with pytest.raises(ApprovalError):
        builtin_policy("builtin:everything")


# ---- the agent guard (I-2)


def approved_doc() -> dict[str, Any]:
    d = intent_with(limit_entry(board_with_parts(), "sha256:" + "1" * 64))
    new, _ = approve(d, ["limits/L1"], by="Ada Lovelace", at=AT)
    return new


def test_agent_cannot_change_an_approved_limit() -> None:
    old = approved_doc()
    new = clone(old)
    new["limits"][0]["value"] = 9.0
    with pytest.raises(ApprovalError):
        apply_agent_change(old, new)
    assert old["limits"][0]["value"] == 2.0


def test_agent_cannot_remove_a_citation_from_an_approved_entry() -> None:
    old = approved_doc()
    new = clone(old)
    new["limits"][0]["citations"] = []
    assert any("approved and was changed" in r for r in verify_agent_change(old, new))


def test_agent_cannot_mark_an_entry_approved() -> None:
    old = intent_with(limit_entry(board_with_parts(), "sha256:" + "1" * 64))
    new = clone(old)
    new["limits"][0]["status"] = "approved"
    assert any("marked approved" in r for r in verify_agent_change(old, new))


def test_agent_cannot_opt_in_to_fetching() -> None:
    old = intent_with(limit_entry(board_with_parts(), "sha256:" + "1" * 64))
    new = clone(old)
    new["project"]["documents"] = {"fetch": "allow"}
    assert any("project" in r for r in verify_agent_change(old, new))
    fresh = {"schema": "copperlint/intent@0"}
    start = {"schema": "copperlint/intent@0", "project": {"name": "x", "documents": {"fetch": "allow"}}}
    assert any("documents" in r for r in verify_agent_change(fresh, start))
    assert verify_agent_change(fresh, {"schema": "copperlint/intent@0", "project": {"name": "x"}}) == []


# ---- stale entries


def test_bound_entry_goes_stale_when_the_part_changes() -> None:
    from dataclasses import replace

    static = board_with_parts()
    e = limit_entry(static, "sha256:" + "1" * 64)
    assert stale_parts(e, static) == []
    # a changed Value field
    changed = replace(
        static,
        footprints=tuple(
            replace(f, fields=(("MPN", f.field("MPN") or ""), ("Value", "TPS62131"))) if f.ref == "U1" else f
            for f in static.footprints
        ),
    )
    assert stale_parts(e, changed) == [U1]
    # a missing part
    gone = replace(static, footprints=tuple(f for f in static.footprints if f.ref != "U1"))
    assert stale_parts(e, gone) == [U1]
    # re-annotating (reference designator) keeps the binding; so does moving (placement is not hashed)
    renamed = replace(
        static, footprints=tuple(replace(f, ref="U99") if f.ref == "U1" else f for f in static.footprints)
    )
    assert stale_parts(e, renamed) == []
    assert stale_parts({**e, "bound": None}, changed) == []
    assert stale_parts({k: v for k, v in e.items() if k != "bound"}, changed) == []


def test_linter_reports_stale_missing_and_unverified_citations(tmp_path: Path) -> None:
    from dataclasses import replace

    from copperlint.intent.lint import CheckContext, check

    static = board_with_parts()
    store, doc_id = make_store(tmp_path)
    e = limit_entry(static, doc_id)
    e["citations"].append({"doc": "sha256:" + "9" * 64, "page": 1, "quote": "A quote that is long enough."})
    e["citations"].append({"doc": doc_id, "page": 1, "quote": QUOTE})
    d = intent_with(e)
    changed = replace(
        static,
        footprints=tuple(
            replace(f, fields=(("Value", "other"),)) if f.ref == "U1" else f for f in static.footprints
        ),
    )
    checks = {"limits/L1": check_entry_citations(e, store, changed, d, param_info=unit_info)}
    findings = check(d, CheckContext(static=changed, schema={"type": "object"}, cited_checks=checks))
    codes = [(f.code, f.severity) for f in findings if f.entry == "limits/L1"]
    assert ("entry-stale", "warning") in codes
    assert ("citation-doc-missing", "warning") in codes
    assert ("citation-unverified", "warning") in codes  # found on another page
    assert not any(c == "citation-missing" for c, _ in codes)
    # on the unchanged board and with only the good citation there is nothing to report
    e2 = limit_entry(static, doc_id)
    d2 = intent_with(e2)
    ok = {"limits/L1": check_entry_citations(e2, store, static, d2, param_info=unit_info)}
    clean = check(d2, CheckContext(static=static, schema={"type": "object"}, cited_checks=ok))
    assert [f.code for f in clean if f.entry == "limits/L1"] == []


def test_citation_missing_and_unbound_notes() -> None:
    static = board_with_parts()
    plain = limit_entry(static, "sha256:" + "1" * 64)
    plain["citations"] = []
    unbound = limit_entry(static, "sha256:" + "1" * 64, id="L2")
    unbound.pop("bound")
    d = intent_with(plain)
    d["limits"].append(unbound)
    rows = entries_by_ref(d)
    out = citation_findings([rows["limits/L1"], rows["limits/L2"]], static=static)
    assert [(f.code, f.severity, f.entry) for f in out] == [
        ("citation-missing", "info", "limits/L1"),
        ("entry-unbound", "info", "limits/L2"),
    ]
    human = limit_entry(static, "sha256:" + "1" * 64)
    human["citations"] = []
    human["provenance"]["by"] = "human"
    assert citation_findings([entries_by_ref(intent_with(human))["limits/L1"]], static=static) == []


def test_pdf_unused_import_guard() -> None:
    assert make_pdf([["x"]]).startswith(b"%PDF-") and C1


# --------------------------------------------------------------------------- constraints entries


def constraint_entry(static: Any, doc_id: str, **over: Any) -> dict[str, Any]:
    e = limit_entry(static, doc_id)
    for k in ("rule", "param", "value", "on"):
        e.pop(k)
    e.update(id="K1", kind="CON-DIST", a=U1, b=C1, max_mm=2.0, purpose="C1 close to U1")
    e["bound"] = e["bound"] | {}
    e.update(over)
    return e


def run_constraint(tmp_path: Path, mutate: Any = None, *, stale: bool = False, clean: bool = True) -> Any:
    static = board_with_parts()
    store, doc_id = make_store(tmp_path)
    e = constraint_entry(static, doc_id)
    if mutate:
        mutate(e)
    d = intent_with(limit_entry(static, doc_id))
    d.pop("limits")
    d["constraints"] = [e]
    checks = check_entry_citations(e, store, static, d)
    ref = "constraints/K1"
    ok = cited_ok(
        {ref: e},
        {ref: checks},
        {ref: None},
        stale=[ref] if stale else [],
        clean=[ref] if clean else [],
    )
    new, done = approve_by_policy(d, BUILTIN_CITED_LIMITS, at=AT, clean=[ref] if clean else [], cited_ok=ok)
    return new["constraints"][0], done


def test_verified_constraint_is_approved_by_policy(tmp_path: Path) -> None:
    e, done = run_constraint(tmp_path)
    assert e["status"] == "approved" and [a.ref for a in done] == ["constraints/K1"]


CON_FAILING = {
    "number differs": set_(max_mm=2.5),
    "direction differs": lambda e: e.update(max_mm=None, min_mm=2.0),
    "second number unsupported": set_(min_mm=0.5),
    "no number": lambda e: e.pop("max_mm"),
    "quote not found": set_quote("Place C1 within 2.5 mm of pin VIN."),
    "no part number": lambda e: e["citations"][0].pop("mpn"),
    "unbound": lambda e: e.pop("bound"),
}


@pytest.mark.parametrize("case", sorted(CON_FAILING))
def test_each_failed_constraint_condition_keeps_it_proposed(tmp_path: Path, case: str) -> None:
    e, done = run_constraint(tmp_path, CON_FAILING[case])
    assert done == [] and e["status"] == "proposed", case


@pytest.mark.parametrize("kw", [{"stale": True}, {"clean": False}])
def test_stale_or_unclean_constraint_keeps_it_proposed(tmp_path: Path, kw: dict[str, bool]) -> None:
    e, done = run_constraint(tmp_path, **kw)
    assert done == [] and e["status"] == "proposed"
