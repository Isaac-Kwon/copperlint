"""Evidence checks for cited intent entries: does the quoted text exist on the cited page, does the number in
it equal the entry's value, does its wording point the same way as the limit, and does the document belong
to the part.

Pure: the caller supplies the extracted page text (``DocText``). Nothing here reads files, so the same
inputs always give the same answer. The result of a check is never stored in the intent (it would change an
approved entry); the caller recomputes it and the approval log records it.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from copperlint.core.model import BoardStatic, Footprint, canonical_json
from copperlint.intent.entries import as_list, as_map

MIN_QUOTE_CHARS: Final = 12
MIN_QUOTE_WORDS: Final = 3

CitationStatus = Literal[
    "found", "found_other_page", "not_found", "too_short", "doc_missing", "unreadable", "no_document"
]
Check3 = Literal["match", "mismatch", "n/a"]
DirectionCheck = Literal["match", "mismatch", "ambiguous", "n/a"]
Stricter = Literal["lower", "higher"]

# --------------------------------------------------------------------------- text normalisation

_HYPHENS: Final = frozenset("-‐‑‒–—―−")
_QUOTE_MAP: Final = {
    "‘": "'",
    "’": "'",
    "‚": "'",
    "‛": "'",
    "“": '"',
    "”": '"',
    "„": '"',
    "‟": '"',
}
_DROP_CATEGORIES: Final = frozenset({"Zs", "Zl", "Zp", "Cc", "Cf"})


def canonical(text: str) -> str:
    """Text reduced to a form in which extraction differences vanish: compatibility-normalised and
    case-folded, hyphens and all whitespace removed (so a line-break hyphen and a real one compare equal),
    typographic quotes straightened, soft hyphens and control or format characters dropped."""
    out: list[str] = []
    for ch in unicodedata.normalize("NFKC", text).casefold():
        if ch in _HYPHENS:
            continue
        ch = _QUOTE_MAP.get(ch, ch)
        if unicodedata.category(ch) in _DROP_CATEGORIES:
            continue
        out.append(ch)
    return "".join(out)


@dataclass(frozen=True)
class DocText:
    """The text of one document: ``pages`` (one entry for an HTML document), or ``error`` when it could not be
    read (``unreadable``). ``paged`` is false for HTML, whose citations carry no page."""

    doc: str
    pages: tuple[str, ...] = ()
    paged: bool = True
    error: str | None = None
    extractor: str = ""
    canon: tuple[str, ...] = field(init=False, default=(), compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "canon", tuple(canonical(p) for p in self.pages))


def _find_canonical(canon_pages: Sequence[str], needle: str) -> tuple[int, ...]:
    if not needle:
        return ()
    hits: list[int] = []
    for i, page in enumerate(canon_pages):
        if needle in page:
            hits.append(i + 1)
        elif i + 1 < len(canon_pages):
            nxt = canon_pages[i + 1]
            if needle in page + nxt and needle not in nxt:  # starts on this page, ends on the next
                hits.append(i + 1)
    return tuple(hits)


def find_quote(pages: Sequence[str], quote: str) -> tuple[int, ...]:
    """1-based pages whose text contains ``quote`` after normalisation. A quote that starts on page ``i`` and
    ends on page ``i + 1`` (neither page alone holds it) is reported for page ``i``."""
    return _find_canonical([canonical(p) for p in pages], canonical(quote))


def quote_long_enough(quote: str) -> bool:
    return len(canonical(quote)) >= MIN_QUOTE_CHARS and len(quote.split()) >= MIN_QUOTE_WORDS


# --------------------------------------------------------------------------- quantities

Dimension = Literal["length", "area", "angle", "ratio", "count"]


@dataclass(frozen=True, slots=True)
class Quantity:
    value: float  # in the dimension's base unit (mm, mm2, deg, ratio)
    dimension: Dimension


_LENGTH: Final = {
    "mm": 1.0,
    "cm": 10.0,
    "um": 0.001,
    "μm": 0.001,
    "mil": 0.0254,
    "mils": 0.0254,
    "thou": 0.0254,
    "in": 25.4,
    "inch": 25.4,
    "inches": 25.4,
    '"': 25.4,
}
_UNIT_RE: Final = re.compile(
    r"(?P<area>mm2|sq\.?\s?mm)(?![a-z0-9])"
    r"|(?P<word>mm|cm|μm|um|mils?|thou|inches|inch|in)(?![a-z0-9])"
    r'|(?P<inq>")'
    r"|(?P<angle>°|degrees|degree|deg)(?![a-z])"
    r"|(?P<pct>%)"
)
_NUMBER_RE: Final = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?")
_WORD_NUMBERS: Final = {
    w: i
    for i, w in enumerate(
        ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
    )
}
_WORD_COUNT_RE: Final = re.compile(
    r"(?<![a-z])(no|one|two|three|four|five|six|seven|eight|nine|ten)\s+vias?(?![a-z])"
)
_COUNT_RE: Final = re.compile(r"vias?(?![a-z])")


def _to_float(token: str) -> float:
    if "," in token:
        head, _, tail = token.partition(",")
        if "." not in head and 1 <= len(tail) <= 3:
            return float(f"{head}.{tail}")
    return float(token.replace(",", ""))


def quoted_values(quote: str) -> list[Quantity]:
    """Numbers followed by a known unit in ``quote``, converted to mm, mm2, degrees, a ratio or
    a via count (``2 vias``, ``no vias``)."""
    text = unicodedata.normalize("NFKC", quote).casefold()
    out: list[Quantity] = []
    for m in _NUMBER_RE.finditer(text):
        um = _UNIT_RE.match(text, _skip_space(text, m.end()))
        if um is None:
            continue
        v = _to_float(m.group(0))
        if um.group("area"):
            out.append(Quantity(v, "area"))
        elif um.group("word"):
            out.append(Quantity(v * _LENGTH[um.group("word")], "length"))
        elif um.group("inq"):
            out.append(Quantity(v * _LENGTH['"'], "length"))
        elif um.group("angle"):
            out.append(Quantity(v, "angle"))
        else:
            out.append(Quantity(v * 0.01, "ratio"))
    for m in _NUMBER_RE.finditer(text):  # a count: "2 vias"
        if _COUNT_RE.match(text, _skip_space(text, m.end())):
            out.append(Quantity(_to_float(m.group(0)), "count"))
    for wm in _WORD_COUNT_RE.finditer(text):  # "no vias", "two vias"
        out.append(Quantity(float(_WORD_NUMBERS[wm.group(1)]), "count"))
    return out


def _skip_space(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t\n ":
        i += 1
    return i


_UNIT_DIMENSION: Final[dict[str, Dimension]] = {
    "mm": "length",
    "mm2": "area",
    "deg": "angle",
    "ratio": "ratio",
    "count": "count",
}


def value_check(param_unit: str | None, value: object, quote: str) -> Check3:
    """``match`` when a quantity of the parameter's dimension in ``quote`` equals ``value`` (0.1 % relative
    or 1e-6 absolute); ``mismatch`` when there is none; ``n/a`` for flags, strings and other units."""
    dim = _UNIT_DIMENSION.get(param_unit or "")
    if dim is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return "n/a"
    for q in quoted_values(quote):
        if q.dimension == dim and abs(q.value - float(value)) <= max(1e-6, 1e-3 * abs(float(value))):
            return "match"
    return "mismatch"


# --------------------------------------------------------------------------- direction words

_UPPER: Final = (
    "within",
    "less than",
    "no more than",
    "not exceed",
    "maximum",
    "max.",
    "up to",
    "as close as",
    "shorter than",
    "no longer than",
    "at most",
    "not more than",
    "fewer than",
    "≤",
    "<",
)
_LOWER: Final = (
    "at least",
    "minimum",
    "min.",
    "no less than",
    "more than",
    "greater than",
    "away",
    "keep out",
    "clearance of",
    "≥",
    ">",
)


def _words_regex() -> re.Pattern[str]:
    alts: list[tuple[str, str]] = [(w, "u") for w in _UPPER] + [(w, "l") for w in _LOWER]
    alts.sort(key=lambda p: -len(p[0]))
    parts: list[str] = []
    for w, kind in alts:
        body = re.escape(w)
        if w[0].isalpha():
            body = r"(?<![a-z])" + body
        if w[-1].isalpha():
            body += r"(?![a-z])"
        parts.append(f"(?P<{kind}{len(parts)}>{body})")
    return re.compile("|".join(parts))


_WORDS_RE: Final = _words_regex()


def direction_check(stricter: Stricter | None, quote: str) -> DirectionCheck:
    """Heuristic: do the bound words of ``quote`` agree with which direction is stricter? A smaller value is
    stricter for an upper bound (``stricter == "lower"``), a larger one for a lower bound. Mixed or no bound
    words give ``ambiguous``."""
    if stricter is None:
        return "n/a"
    text = " ".join(unicodedata.normalize("NFKC", quote).casefold().split())
    upper = lower = False
    for m in _WORDS_RE.finditer(text):
        kind = (m.lastgroup or "")[:1]
        upper |= kind == "u"
        lower |= kind == "l"
    if upper == lower:
        return "ambiguous"
    if upper:
        return "match" if stricter == "lower" else "mismatch"
    return "match" if stricter == "higher" else "mismatch"


# --------------------------------------------------------------------------- parts

MPN_FIELDS: Final = (
    "MPN",
    "Manufacturer_Part_Number",
    "Manufacturer Part Number",
    "MFR_PN",
    "Mfr. Part #",
    "PartNumber",
    "Part Number",
)


def field_ci(fp: Footprint, name: str) -> str | None:
    low = name.casefold()
    for k, v in fp.fields:
        if k.casefold() == low:
            return v
    return None


def mpn_of(fp: Footprint) -> str | None:
    for name in MPN_FIELDS:
        v = field_ci(fp, name)
        if v and v.strip():
            return v.strip()
    return None


def _alnum(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", s).casefold() if c.isalnum())


def _same_part_number(a: str, b: str) -> bool:
    x, y = _alnum(a), _alnum(b)
    if not x or not y:
        return False
    if x == y:
        return True
    short, long = (x, y) if len(x) <= len(y) else (y, x)
    return len(short) >= 6 and long.startswith(short)  # ordering suffixes: package, reel, grade


def mpn_match(cit_mpn: str | None, fp: Footprint) -> bool:
    """The citation's part number equals the part's MPN or ``Value`` (case and punctuation ignored), or one is
    a prefix of the other with at least 6 characters (ordering suffixes)."""
    if not cit_mpn:
        return False
    cands = [c for c in (mpn_of(fp), field_ci(fp, "Value")) if c]
    return any(_same_part_number(cit_mpn, c) for c in cands)


def part_fingerprint(fp: Footprint) -> str:
    """Identity of a part for ``bound``: library id, value, MPN, datasheet field and pad numbers. The
    reference designator and the placement are left out, so re-annotating or moving keeps the binding."""
    body = {
        "lib_id": fp.lib_id,
        "value": field_ci(fp, "Value"),
        "mpn": mpn_of(fp),
        "datasheet": field_ci(fp, "Datasheet"),
        "pads": sorted({p.number for p in fp.pads}),
    }
    return "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()


# --------------------------------------------------------------------------- verification


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """A numeric field of a ``constraints`` entry that a quote has to support."""

    name: str
    unit: str
    value: float
    stricter: Stricter


@dataclass(frozen=True, slots=True)
class FieldCheck:
    name: str
    value_check: Check3
    direction_check: DirectionCheck


@dataclass(frozen=True, slots=True)
class CitationCheck:
    doc: str | None
    page: int | None
    status: CitationStatus
    found_pages: tuple[int, ...] = ()
    value_check: Check3 = "n/a"
    direction_check: DirectionCheck = "n/a"
    mpn_check: Check3 = "n/a"
    field_checks: tuple[FieldCheck, ...] = ()
    """For a ``constraints`` entry: the value and direction check of each numeric field it sets."""

    def as_log(self) -> dict[str, Any]:
        """The record the approval log keeps."""
        return {
            "doc": self.doc,
            "page": self.page,
            "status": self.status,
            "value_check": self.value_check,
            "direction_check": self.direction_check,
            "mpn_check": self.mpn_check,
        }


def verify_citation(
    cit: Mapping[str, Any],
    doc: DocText | None,
    *,
    unit: str | None = None,
    value: object = None,
    stricter: Stricter | None = None,
    parts: Sequence[Footprint] = (),
    doc_is_parts_datasheet: bool = False,
    fields: Sequence[FieldSpec] = (),
) -> CitationCheck:
    """Check one citation of an entry against the text of the document it names.

    ``parts`` are the footprints the entry names; ``doc_is_parts_datasheet`` says the document was fetched
    from one of their ``Datasheet`` fields (which stands in for a part number on the citation). ``fields`` are
    the numeric fields of a ``constraints`` entry, each checked against the quote on its own.
    """
    doc_id = cit.get("doc")
    doc_id = doc_id if isinstance(doc_id, str) else None
    raw_page = cit.get("page")
    page = raw_page if isinstance(raw_page, int) and not isinstance(raw_page, bool) else None
    quote = str(cit.get("quote", ""))

    def result(status: CitationStatus, pages: tuple[int, ...] = ()) -> CitationCheck:
        found = status in ("found", "found_other_page")
        mpn: Check3 = "n/a"
        cm = cit.get("mpn")
        if found and (doc_is_parts_datasheet or (isinstance(cm, str) and cm)):
            ok = doc_is_parts_datasheet or any(mpn_match(str(cm), p) for p in parts)
            mpn = "match" if ok else "mismatch"
        return CitationCheck(
            doc_id,
            page,
            status,
            pages,
            value_check(unit, value, quote) if found else "n/a",
            direction_check(stricter, quote) if found else "n/a",
            mpn,
            tuple(
                FieldCheck(f.name, value_check(f.unit, f.value, quote), direction_check(f.stricter, quote))
                for f in fields
            )
            if found
            else (),
        )

    if doc_id is None:
        return result("no_document")
    if doc is None:
        return result("doc_missing")
    if doc.error is not None or not doc.pages:
        return result("unreadable")
    if not quote_long_enough(quote):
        return result("too_short")
    hits = _find_canonical(doc.canon, canonical(quote))
    if not hits:
        return result("not_found")
    if page is None or not doc.paged or page in hits:
        return result("found", hits)
    return result("found_other_page", hits)


# --------------------------------------------------------------------------- what the entry names


def cited_numeric_limit(entry: Mapping[str, Any]) -> tuple[str, object] | None:
    """``(param, value)`` of a ``limits`` entry, else ``None``."""
    param = entry.get("param")
    if isinstance(param, str) and "value" in entry:
        return param, entry["value"]
    return None


CONSTRAINT_NUMBERS: Final[dict[str, tuple[str, Stricter]]] = {
    "max_mm": ("mm", "lower"),
    "min_mm": ("mm", "higher"),
    "max_extent_mm": ("mm", "lower"),
    "max_length_mm": ("mm", "lower"),
    "max_vias": ("count", "lower"),
}
"""The numeric fields of a ``constraints`` entry a citation has to support, with their unit and which way is
stricter. Tolerances (``tol_mm``, ``tol_deg``) are not limits and are left out."""


def is_constraint(entry: Mapping[str, Any]) -> bool:
    """A ``constraints`` entry (it has a ``kind`` of a ``CON-`` rule and no ``rule`` / ``param``)."""
    kind = entry.get("kind")
    return isinstance(kind, str) and kind.startswith("CON-") and "rule" not in entry


def constraint_fields(entry: Mapping[str, Any]) -> list[FieldSpec]:
    """The numeric fields of a ``constraints`` entry that are set to a number, in field-name order."""
    out: list[FieldSpec] = []
    for name in sorted(CONSTRAINT_NUMBERS):
        raw = entry.get(name)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            unit, stricter = CONSTRAINT_NUMBERS[name]
            out.append(FieldSpec(name, unit, float(raw), stricter))
    return out


def citations_of(entry: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    out = [as_map(c) for c in as_list(entry.get("citations"))]
    params = as_map(entry.get("params"))  # a rule parameter block may carry its own citations
    if not out:
        out = [as_map(c) for c in as_list(params.get("citations"))]
    return [c for c in out if c]


def _row_of(static: BoardStatic, token: str) -> int | None:
    if token.startswith(("/", "fp:")):
        return static.index.get(token)
    rows = [i for i, f in enumerate(static.footprints) if f.ref == token]
    return rows[0] if len(rows) == 1 else None


def bound_parts(entry: Mapping[str, Any]) -> dict[str, str]:
    parts = as_map(as_map(entry.get("bound")).get("parts"))
    return {str(k): str(v) for k, v in parts.items()}


def stale_parts(entry: Mapping[str, Any], static: BoardStatic) -> list[str]:
    """Component ids in ``entry['bound']`` whose part is gone or whose fingerprint changed, sorted. An entry
    without ``bound`` never goes stale."""
    out: list[str] = []
    for cid, want in sorted(bound_parts(entry).items()):
        row = _row_of(static, cid)
        if row is None or part_fingerprint(static.footprints[row]) != want:
            out.append(cid)
    return out


def bind_parts(static: BoardStatic, ids: Iterable[str]) -> dict[str, Any]:
    """The ``bound`` block for the parts ``ids`` (component ids ``/…`` or ``fp:…``); ids not on the board are
    left out."""
    parts: dict[str, str] = {}
    for cid in sorted(set(ids)):
        row = _row_of(static, cid)
        if row is not None:
            parts[cid] = part_fingerprint(static.footprints[row])
    return {"parts": parts}


# --------------------------------------------------------------------------- auto-approval conditions


@dataclass(frozen=True, slots=True)
class LimitFacts:
    """What the caller knows about the parameter a ``limits`` entry sets: its unit, which direction is
    stricter (``None`` when undeclared) and the value the instance gets without this entry."""

    unit: str | None
    stricter: Stricter | None
    baseline: float | None


def unmet_conditions(
    entry: Mapping[str, Any],
    checks: Sequence[CitationCheck],
    facts: LimitFacts | None,
    *,
    stale: bool,
    clean: bool,
    tighten_only: bool = True,
) -> list[str]:
    """Why a cited entry may not be approved by a policy rule that requires verified citations; empty when all
    seven conditions hold. ``checks`` are the results of ``verify_citation`` for the entry's citations.

    A ``constraints`` entry has no parameter to compare with: every number it sets (``max_mm``, ``min_mm``,
    ``max_extent_mm``, ``max_length_mm``, ``max_vias``) has to equal a number in a found quote, with a
    direction word that agrees (``max_*`` an upper bound, ``min_*`` a lower bound). It only adds a demand, so
    it cannot loosen anything, and ``facts`` is not needed. A constraint with none of those numbers (a side,
    a region, an orientation) has nothing a quote could be checked against and is never approved this way.
    """
    why: list[str] = []
    docs = [(c, ck) for c, ck in zip(citations_of(entry), checks, strict=False) if c.get("doc")]
    if not docs:
        why.append("no citation with a document")
    elif any(ck.status != "found" for _, ck in docs):
        why.append("a cited quote is not found on its cited page")
    good = [ck for _, ck in docs if ck.status == "found"]
    if is_constraint(entry):
        fields = constraint_fields(entry)
        if not fields:
            why.append("no number in the constraint that a quote could support")
        for f in fields:
            seen = [fc for ck in good for fc in ck.field_checks if fc.name == f.name]
            if good and not any(fc.value_check == "match" for fc in seen):
                why.append(f"the number in the quote does not equal {f.name}")
            if good and not any(fc.direction_check == "match" for fc in seen):
                why.append(f"the quote's direction word does not agree with {f.name}")
    else:
        lim = cited_numeric_limit(entry)
        value = lim[1] if lim else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            why.append("not a numeric limit (flags and strings are never auto-approved)")
        if facts is None:
            why.append("the parameter is unknown")
        elif facts.stricter is None and tighten_only:
            why.append("the parameter declares no stricter direction")
        if good and not any(ck.value_check == "match" for ck in good):
            why.append("the number in the quote does not equal the value")
        check_direction = facts is not None and (facts.stricter is not None or tighten_only)
        if good and check_direction and not any(ck.direction_check == "match" for ck in good):
            why.append("the quote's direction word does not agree with the limit")
    if good and not any(ck.mpn_check == "match" for ck in good):
        why.append("the document is not shown to belong to the part")
    if not is_constraint(entry) and tighten_only and facts is not None and facts.stricter is not None:
        lim = cited_numeric_limit(entry)
        value = lim[1] if lim else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if facts.baseline is None:
                why.append("the value the instance gets without this entry is unknown")
            else:
                tighter = value <= facts.baseline if facts.stricter == "lower" else value >= facts.baseline
                if not tighter:
                    why.append("the value loosens the limit")
    if not bound_parts(entry):
        why.append("the entry is not bound to its parts")
    elif stale:
        why.append("the entry is stale")
    if not clean:
        why.append("the entry has linter findings")
    return why


def cited_ok(
    entries: Mapping[str, Mapping[str, Any]],
    checks: Mapping[str, Sequence[CitationCheck]],
    facts: Mapping[str, LimitFacts | None],
    *,
    stale: Collection[str] = (),
    clean: Collection[str] = (),
    tighten_only: bool = True,
) -> set[str]:
    """Refs of the entries for which ``unmet_conditions`` is empty."""
    return {
        ref
        for ref, e in entries.items()
        if not unmet_conditions(
            e,
            checks.get(ref, ()),
            facts.get(ref),
            stale=ref in stale,
            clean=ref in clean,
            tighten_only=tighten_only,
        )
    }


__all__ = [
    "CONSTRAINT_NUMBERS",
    "CitationCheck",
    "DocText",
    "FieldCheck",
    "FieldSpec",
    "LimitFacts",
    "MPN_FIELDS",
    "Quantity",
    "bind_parts",
    "bound_parts",
    "canonical",
    "cited_ok",
    "citations_of",
    "constraint_fields",
    "direction_check",
    "find_quote",
    "is_constraint",
    "mpn_match",
    "mpn_of",
    "part_fingerprint",
    "quote_long_enough",
    "quoted_values",
    "stale_parts",
    "unmet_conditions",
    "value_check",
    "verify_citation",
]
