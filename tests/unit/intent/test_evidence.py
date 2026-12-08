"""Pure evidence checks: text, quote search, numbers and units, direction words, part numbers."""

from __future__ import annotations

import pytest

from copperlint.core.model import Footprint
from copperlint.intent.evidence import (
    DocText,
    canonical,
    direction_check,
    find_quote,
    mpn_match,
    mpn_of,
    part_fingerprint,
    quote_long_enough,
    quoted_values,
    value_check,
    verify_citation,
)

DOC = "sha256:" + "a" * 64
PAGES = (
    "Feature overview for the synthetic regulator.",
    "Layout guidelines.\nPlace C1 within 2 mm of pin VIN.\nKeep the loop small and the traces short\nso the",
    "switching noise stays low.\nKeep U2 at least 3 mm away from the inductor.",
)


def text(pages: tuple[str, ...] = PAGES, *, paged: bool = True) -> DocText:
    return DocText(DOC, pages, paged=paged)


def part(**fields: str) -> Footprint:
    return Footprint(ref="U1", fp_uuid="u1", lib_id="L:X", pads=(), fields=tuple(sorted(fields.items())))


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("ﬁlter", "filter"),  # ligature
        ("2 µm", "2 μm"),  # micro sign vs greek mu
        ("2 mm", "2 mm"),  # no-break space
        ("decou­pling", "decoupling"),  # soft hyphen
        ("“place” it’s", '"place" it\'s'),  # curly quotes
        ("decou-\npling", "decoupling"),  # line-break hyphenation
        ("a  b\t\nc", "a b c"),  # whitespace
        ("Within", "within"),
        ("2–10 mm", "2-10 mm"),  # en dash
    ],
)
def test_canonical_forms_are_equal(a: str, b: str) -> None:
    assert canonical(a) == canonical(b)


def test_canonical_keeps_numbers_apart() -> None:
    assert canonical("2 mm") != canonical("2.5 mm")


def test_found_on_the_cited_page() -> None:
    c = verify_citation(
        {"doc": DOC, "page": 2, "quote": "Place C1 within 2 mm of pin VIN."},
        text(),
        unit="mm",
        value=2.0,
        stricter="lower",
    )
    assert c.status == "found" and c.found_pages == (2,)
    assert c.value_check == "match" and c.direction_check == "match"


def test_html_document_has_no_page() -> None:
    doc = text(("Place C1 within 2 mm of pin VIN.",), paged=False)
    c = verify_citation({"doc": DOC, "quote": "Place C1 within 2 mm of pin VIN."}, doc)
    assert c.status == "found"
    c2 = verify_citation({"doc": DOC, "page": 4, "quote": "Place C1 within 2 mm of pin VIN."}, doc)
    assert c2.status == "found"  # a page on an HTML citation is ignored


def test_quote_spanning_two_pages_reports_the_first() -> None:
    assert find_quote(PAGES, "traces short so the switching noise") == (2,)
    c = verify_citation({"doc": DOC, "page": 2, "quote": "the traces short so the switching noise"}, text())
    assert c.status == "found" and c.found_pages == (2,)


def test_changed_number_is_not_found() -> None:
    c = verify_citation({"doc": DOC, "page": 2, "quote": "Place C1 within 2.5 mm of pin VIN."}, text())
    assert c.status == "not_found"


def test_right_quote_wrong_page() -> None:
    c = verify_citation({"doc": DOC, "page": 1, "quote": "Place C1 within 2 mm of pin VIN."}, text())
    assert c.status == "found_other_page" and c.found_pages == (2,)


def test_quote_from_another_document() -> None:
    c = verify_citation({"doc": DOC, "page": 2, "quote": "Route the clock on the inner layer only."}, text())
    assert c.status == "not_found"


def test_short_quote_missing_and_unreadable_documents() -> None:
    assert verify_citation({"doc": DOC, "page": 2, "quote": "within 2 mm"}, text()).status == "too_short"
    assert (
        verify_citation({"doc": DOC, "quote": "Place C1 within 2 mm of pin VIN."}, None).status
        == "doc_missing"
    )
    bad = DocText(DOC, error="unreadable")
    assert (
        verify_citation({"doc": DOC, "quote": "Place C1 within 2 mm of pin VIN."}, bad).status == "unreadable"
    )
    ref = {"ref_text": "App note 12, section 3", "quote": "Place C1 within 2 mm of pin VIN."}
    assert verify_citation(ref, text()).status == "no_document"


def test_quote_quality() -> None:
    assert not quote_long_enough("two mm")
    assert not quote_long_enough("aaaaaaaaaaaa bb")
    assert quote_long_enough("Place C1 within 2 mm")


@pytest.mark.parametrize(
    ("quote", "unit", "value", "expected"),
    [
        ("0.1 inch from the pin", "mm", 2.54, "match"),
        ("0.1 inch from the pin", "mm", 2.5, "mismatch"),
        ("within 100 mil", "mm", 2.54, "match"),
        ("within 2,5 mm", "mm", 2.5, "match"),
        ("within 500 µm", "mm", 0.5, "match"),
        ("within 0.5cm", "mm", 5, "match"),
        ("at most 45°", "deg", 45, "match"),
        ("at most 20 %", "ratio", 0.2, "match"),
        ("within 4 mm²", "mm2", 4.0, "match"),
        ("within 2 mm", "mm2", 2.0, "mismatch"),
        ("within 2 mm", "kg", 2, "n/a"),
        ("at most 2 vias on the net", "count", 2, "match"),
        ("no vias are allowed", "count", 0, "match"),
        ("at most 3 vias", "count", 2, "mismatch"),
        ("within 2 mm", "mm", True, "n/a"),
        ("within 2 mm", "mm", "hard", "n/a"),
        ("within 2 mm", None, 2.0, "n/a"),
        ("no number here", "mm", 2.0, "mismatch"),
    ],
)
def test_value_check(quote: str, unit: str | None, value: object, expected: str) -> None:
    assert value_check(unit, value, quote) == expected


def test_quoted_values_ignore_unknown_units() -> None:
    assert quoted_values("2 V and 3 A") == []
    assert [q.value for q in quoted_values("1 in and 2 mm")] == [25.4, 2.0]
    assert quoted_values("version 12 mmc") == []


@pytest.mark.parametrize(
    ("stricter", "quote", "expected"),
    [
        ("lower", "Place C1 within 2 mm of pin VIN.", "match"),
        ("lower", "no more than 2 mm", "match"),
        ("lower", "at least 2 mm", "mismatch"),
        ("higher", "at least 2 mm", "match"),
        ("higher", "keep out of 2 mm", "match"),
        ("higher", "within 2 mm", "mismatch"),
        ("lower", "keep 2 mm away from the part, but within 5 mm of the pad", "ambiguous"),
        ("lower", "the value is 2 mm", "ambiguous"),
        ("higher", "no less than 2 mm", "match"),
        (None, "within 2 mm", "n/a"),
    ],
)
def test_direction_check(stricter: str | None, quote: str, expected: str) -> None:
    assert direction_check(stricter, quote) == expected  # type: ignore[arg-type]


def test_part_numbers() -> None:
    fp = part(MPN="TPS62130RGTR", Value="10uF")
    assert mpn_of(fp) == "TPS62130RGTR"
    assert mpn_match("TPS62130RGTR", fp)
    assert mpn_match("tps-62130 rgtr", fp)
    assert mpn_match("TPS62130", fp)  # ordering suffix
    assert not mpn_match("TPS62", fp)  # prefix under 6 characters does not count
    assert not mpn_match("LM2596", fp)
    assert not mpn_match(None, fp)
    assert mpn_match("10uF", fp)  # the value stands in


def test_mpn_field_names_and_fingerprint_ignores_reference() -> None:
    a = part(**{"Manufacturer Part Number": "ABC123456"})
    assert mpn_of(a) == "ABC123456"
    b = Footprint(ref="U9", fp_uuid="other", lib_id="L:X", pads=(), fields=a.fields)
    assert part_fingerprint(a) == part_fingerprint(b)
    c = part(**{"Manufacturer Part Number": "ABC123457"})
    assert part_fingerprint(a) != part_fingerprint(c)


def test_part_number_check_in_verify() -> None:
    fp = part(MPN="TPS62130RGTR")
    quote = "Place C1 within 2 mm of pin VIN."
    ok = verify_citation({"doc": DOC, "page": 2, "quote": quote, "mpn": "TPS62130"}, text(), parts=[fp])
    bad = verify_citation({"doc": DOC, "page": 2, "quote": quote, "mpn": "LM2596S"}, text(), parts=[fp])
    none = verify_citation({"doc": DOC, "page": 2, "quote": quote}, text(), parts=[fp])
    assert (ok.mpn_check, bad.mpn_check, none.mpn_check) == ("match", "mismatch", "n/a")
    fetched = verify_citation({"doc": DOC, "page": 2, "quote": quote}, text(), doc_is_parts_datasheet=True)
    assert fetched.mpn_check == "match"
