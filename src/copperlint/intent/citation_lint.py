"""Intent linter findings about citations and bound parts.

* ``citation-missing`` (info): a ``limits`` or ``constraints`` entry written by an AI carries no citation,
  so a person has to approve it.
* ``citation-unverified`` (warning): a citation is not found on its cited page (needs the checks).
* ``citation-doc-missing`` (warning): the cited document is not in the local store (needs the checks).
* ``entry-unbound`` (info): a cited entry has no ``bound`` block, so it cannot go stale.
* ``entry-stale`` (warning): a part named in ``bound`` is gone or has changed (needs the board).

Pure. ``cited_checks`` maps an entry ref to the ``CitationCheck`` results the caller computed from the
document store (``copperlint.io.documents.check_entry_citations``); without them the two check-dependent
findings are skipped.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from copperlint.core.model import BoardStatic
from copperlint.intent.entries import EntryRef, Finding, provenance_by
from copperlint.intent.evidence import CitationCheck, bound_parts, citations_of, stale_parts

CITED_KINDS: Final = ("limits", "constraints")


def citation_findings(
    entries: Iterable[EntryRef],
    *,
    static: BoardStatic | None = None,
    cited_checks: Mapping[str, Sequence[CitationCheck]] | None = None,
) -> list[Finding]:
    out: list[Finding] = []
    for e in entries:
        cits = citations_of(e.entry)
        if e.kind in CITED_KINDS and not cits and provenance_by(e.entry) == "ai":
            out.append(
                Finding(
                    "info",
                    "citation-missing",
                    e.path,
                    f"{e.ref} was proposed without a citation; a person has to approve it",
                    e.ref,
                )
            )
        if cits and not bound_parts(e.entry):
            out.append(
                Finding(
                    "info",
                    "entry-unbound",
                    e.path,
                    f"{e.ref} is cited but not bound to its parts, so it cannot go stale",
                    e.ref,
                )
            )
        if static is not None and bound_parts(e.entry):
            stale = stale_parts(e.entry, static)
            if stale:
                out.append(
                    Finding(
                        "warning",
                        "entry-stale",
                        f"{e.path}.bound",
                        f"{e.ref} is stale: {', '.join(stale)} changed or is no longer on the board",
                        e.ref,
                    )
                )
        checks = (cited_checks or {}).get(e.ref)
        if checks is None:
            continue
        for i, ck in enumerate(checks):
            where = f"{e.path}.citations[{i}]"
            if ck.status == "doc_missing":
                out.append(
                    Finding(
                        "warning",
                        "citation-doc-missing",
                        where,
                        f"{e.ref}: the cited document {ck.doc} is not in the local store",
                        e.ref,
                    )
                )
            elif ck.status != "found":
                out.append(
                    Finding(
                        "warning",
                        "citation-unverified",
                        where,
                        f"{e.ref}: the citation is not verified ({ck.status})",
                        e.ref,
                    )
                )
    return out
