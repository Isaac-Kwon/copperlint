"""Local document store: datasheets and application notes kept by the hash of their bytes.

Layout under the store root (``<data dir>/documents``): ``<hex>.pdf`` or ``<hex>.html`` (the bytes),
``<hex>.text.json`` (the extracted page text, a cache), ``index.jsonl`` (one record per document). A document
id is ``sha256:<hex>`` of the bytes, so the same bytes are stored once however they arrive.

Text extraction runs in a child process with a time limit (the files are untrusted input). This module only
registers local files; it makes no network request.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Final, Literal, cast

from copperlint.core.model import BoardStatic
from copperlint.intent.entries import as_list, as_map
from copperlint.intent.evidence import (
    CitationCheck,
    DocText,
    Stricter,
    citations_of,
    cited_numeric_limit,
    constraint_fields,
    field_ci,
    is_constraint,
    verify_citation,
)
from copperlint.io.doc_extract import sniff

TEXT_SCHEMA: Final = "copperlint/doc-text@0"
MAX_BYTES: Final = 25 * 1024 * 1024
DEFAULT_TIMEOUT_S: Final = 120.0
PDF_NOT_INSTALLED: Final = "pdf support not installed (pip install copperlint[documents])"
DEFAULT_EXTRACTOR: Final = (sys.executable, "-I", "-m", "copperlint.io.doc_extract")


class DocumentError(ValueError):
    """A file the store refuses (too large, not a PDF or HTML document, unreadable)."""


def pdf_support_installed() -> bool:
    return find_spec("pypdf") is not None


@dataclass(frozen=True, slots=True)
class DocInfo:
    doc: str
    kind: Literal["pdf", "html"]
    bytes: int
    origin: Literal["fetch", "register"] = "register"
    url: str | None = None
    final_url: str | None = None
    mpn: str | None = None
    title: str | None = None
    retrieved: str = ""
    content_type: str = ""

    def as_record(self) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "doc": self.doc,
            "origin": self.origin,
            "retrieved": self.retrieved,
            "content_type": self.content_type,
            "bytes": self.bytes,
        }
        for k in ("url", "final_url", "mpn", "title"):
            v = getattr(self, k)
            if v is not None:
                rec[k] = v
        return rec


def _kind_of(content_type: str) -> Literal["pdf", "html"]:
    return "pdf" if content_type == "application/pdf" else "html"


class DocStore:
    def __init__(
        self,
        root: Path,
        *,
        extractor: Sequence[str] = DEFAULT_EXTRACTOR,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self.root = root
        self.extractor = tuple(extractor)
        self.timeout_s = timeout_s

    @staticmethod
    def from_env(env: dict[str, str] | None = None, **kw: Any) -> DocStore:
        from copperlint.daemon.runtime import Paths

        return DocStore(Paths.from_env(env).data_dir / "documents", **kw)

    # ---- paths
    @staticmethod
    def _hex(doc: str) -> str | None:
        h = doc.removeprefix("sha256:")
        return (
            h
            if doc.startswith("sha256:") and len(h) == 64 and all(c in "0123456789abcdef" for c in h)
            else None
        )

    def _file(self, doc: str) -> Path | None:
        h = self._hex(doc)
        if h is None:
            return None
        for ext in ("pdf", "html"):
            p = self.root / f"{h}.{ext}"
            if p.is_file():
                return p
        return None

    @property
    def _index(self) -> Path:
        return self.root / "index.jsonl"

    # ---- index
    def records(self) -> list[DocInfo]:
        if not self._index.is_file():
            return []
        out: list[DocInfo] = []
        for line in self._index.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(r, dict) and isinstance(cast("dict[str, Any]", r).get("doc"), str):
                d = cast("dict[str, Any]", r)
                ct = str(d.get("content_type", ""))
                out.append(
                    DocInfo(
                        doc=d["doc"],
                        kind=_kind_of(ct),
                        bytes=int(d.get("bytes", 0)),
                        origin="fetch" if d.get("origin") == "fetch" else "register",
                        url=d.get("url"),
                        final_url=d.get("final_url"),
                        mpn=d.get("mpn"),
                        title=d.get("title"),
                        retrieved=str(d.get("retrieved", "")),
                        content_type=ct,
                    )
                )
        return out

    def info(self, doc: str) -> DocInfo | None:
        found = [r for r in self.records() if r.doc == doc]
        return found[0] if found else None

    def by_url(self, url: str) -> DocInfo | None:
        for r in self.records():
            if url in (r.url, r.final_url):
                return r
        return None

    # ---- registering
    def register_file(
        self,
        path: Path,
        *,
        url: str | None = None,
        mpn: str | None = None,
        title: str | None = None,
        now: datetime | None = None,
    ) -> DocInfo:
        """Copy a local PDF or HTML file into the store (once per distinct content) and extract its text."""
        if path.stat().st_size > MAX_BYTES:
            raise DocumentError(f"{path.name}: larger than {MAX_BYTES // (1024 * 1024)} MB")
        return self.register_bytes(path.read_bytes(), path.name, url=url, mpn=mpn, title=title, now=now)

    def register_bytes(
        self,
        data: bytes,
        name: str,
        *,
        url: str | None = None,
        mpn: str | None = None,
        title: str | None = None,
        now: datetime | None = None,
    ) -> DocInfo:
        """``register_file`` for bytes already read (a file picked in the copperlint window); ``name`` is
        only used in messages."""
        if len(data) > MAX_BYTES:
            raise DocumentError(f"{name}: larger than {MAX_BYTES // (1024 * 1024)} MB")
        kind = sniff(data)
        if kind is None:
            raise DocumentError(f"{name}: not a PDF or HTML document")
        doc = "sha256:" + hashlib.sha256(data).hexdigest()
        existing = self.info(doc)
        h = cast("str", self._hex(doc))
        self.root.mkdir(parents=True, exist_ok=True)
        target = self.root / f"{h}.{kind}"
        if not target.is_file():
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        if existing is None:
            stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
            existing = DocInfo(
                doc,
                cast("Literal['pdf', 'html']", kind),
                len(data),
                "register",
                url,
                None,
                mpn,
                title,
                stamp,
                "application/pdf" if kind == "pdf" else "text/html",
            )
            with self._index.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(existing.as_record(), sort_keys=True, separators=(",", ":")) + "\n")
        self.text(doc)
        return existing

    # ---- text
    def text(self, doc: str) -> DocText | None:
        """The page text of ``doc``; ``None`` when the store does not hold it; a ``DocText`` with ``error``
        set (``extractor_unavailable``, ``unreadable``, ``timeout``, ...) when it cannot be read."""
        file = self._file(doc)
        if file is None:
            return None
        cache = file.with_name(f"{file.stem}.text.json")
        if cache.is_file():
            try:
                c = json.loads(cache.read_text(encoding="utf-8"))
                if c.get("schema") == TEXT_SCHEMA and c.get("doc") == doc:
                    return DocText(
                        doc,
                        tuple(str(p) for p in c["pages"]),
                        paged=file.suffix == ".pdf",
                        extractor=str(c.get("extractor", "")),
                    )
            except (OSError, ValueError, KeyError, TypeError):
                pass  # a damaged cache is rebuilt
        out = self._run_extractor(file)
        if "error" in out:
            return DocText(doc, error=str(out["error"]), extractor=str(out.get("message", "")))
        pages = [str(p) for p in out["pages"]]
        body = {"schema": TEXT_SCHEMA, "doc": doc, "extractor": out["extractor"], "pages": pages}
        tmp = cache.with_name(cache.name + ".tmp")
        tmp.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, cache)
        return DocText(doc, tuple(pages), paged=file.suffix == ".pdf", extractor=str(out["extractor"]))

    def _run_extractor(self, file: Path) -> dict[str, Any]:
        try:
            proc = subprocess.run(
                [*self.extractor, str(file)],
                capture_output=True,
                timeout=self.timeout_s,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            return {"error": "timeout", "message": f"text extraction took longer than {self.timeout_s:g} s"}
        except OSError as exc:
            return {"error": "unreadable", "message": f"cannot start the extractor: {exc}"}
        try:
            out = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        except ValueError:
            out = None
        if proc.returncode == 0 and isinstance(out, dict) and isinstance(out.get("pages"), list):
            return cast("dict[str, Any]", out)
        if isinstance(out, dict) and isinstance(out.get("error"), str):
            res = cast("dict[str, Any]", out)
            if res["error"] == "extractor_unavailable":
                res["message"] = PDF_NOT_INSTALLED
            return res
        return {"error": "unreadable", "message": f"the extractor exited with status {proc.returncode}"}


# --------------------------------------------------------------------------- checking an entry's citations

ParamInfo = tuple[str | None, Stricter | None]
"""``(unit, stricter)`` of a rule parameter."""


def registry_param_info(rule: str, param: str) -> ParamInfo | None:
    """Unit (and, once rules declare it, the stricter direction) from the rule registry."""
    import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)
    from copperlint.rules.registry import REGISTRY

    if rule not in REGISTRY:
        return None
    p = REGISTRY.get(rule).params.get(param)
    if p is None:
        return None
    s = getattr(p, "stricter", None)
    return p.unit, (s if s in ("lower", "higher") else None)


def _row_of(static: BoardStatic, token: str) -> int | None:
    if token.startswith(("/", "fp:")):
        return static.index.get(token)
    rows = [i for i, f in enumerate(static.footprints) if f.ref == token]
    return rows[0] if len(rows) == 1 else None


def entry_part_rows(entry: Mapping[str, Any], static: BoardStatic, intent: Mapping[str, Any]) -> list[int]:
    """Footprint rows a ``limits`` entry names through its ``on`` selector (net: parts with a pad on it)."""
    from copperlint.rules.tokens import resolve_token

    on = as_map(entry.get("on"))
    tokens: list[str] = []
    nets: list[str] = []
    if is_constraint(entry):
        from copperlint.intent.entries import entry_tokens

        tokens += [comp for _, comp, _ in entry_tokens("constraints", entry)]
        if isinstance(entry.get("net"), str):
            nets.append(str(entry["net"]))
    for key in ("part", "pin"):
        if isinstance(on.get(key), str):
            tokens.append(str(on[key]).partition(".")[0] if key == "pin" else str(on[key]))
    for item in as_list(on.get("pair")):
        if isinstance(item, str):
            tokens.append(item.partition(".")[0])
    rows: list[int] = []
    for t in tokens:
        r = _row_of(static, t) if t.startswith(("/", "fp:")) else resolve_token(static, intent, t)
        if r is not None:
            rows.append(r)
    net = on.get("net")
    if isinstance(net, str):
        nets.append(net)
    for n in nets:
        rows += [i for i, f in enumerate(static.footprints) if any(p.net == n for p in f.pads)]
    return sorted(set(rows))


def check_entry_citations(
    entry: Mapping[str, Any],
    store: DocStore,
    static: BoardStatic | None,
    intent: Mapping[str, Any] | None = None,
    *,
    param_info: Callable[[str, str], ParamInfo | None] = registry_param_info,
) -> list[CitationCheck]:
    """One ``CitationCheck`` per citation of ``entry``, in order. Reads the store; the results are never
    written into the intent."""
    unit: str | None = None
    stricter: Stricter | None = None
    value: object = None
    lim = cited_numeric_limit(entry)
    rule = entry.get("rule")
    if lim is not None and isinstance(rule, str):
        value = lim[1]
        info = param_info(rule, lim[0])
        if info is not None:
            unit, stricter = info
    parts = [static.footprints[r] for r in entry_part_rows(entry, static, intent or {})] if static else []
    out: list[CitationCheck] = []
    for cit in citations_of(entry):
        doc_id = cit.get("doc")
        text = store.text(doc_id) if isinstance(doc_id, str) else None
        rec = store.info(doc_id) if isinstance(doc_id, str) else None
        from_datasheet = bool(
            rec is not None
            and rec.origin == "fetch"
            and rec.url is not None
            and any(field_ci(p, "Datasheet") == rec.url for p in parts)
        )
        out.append(
            verify_citation(
                cit,
                text,
                unit=unit,
                value=value,
                stricter=stricter,
                parts=parts,
                doc_is_parts_datasheet=from_datasheet,
                fields=constraint_fields(entry) if is_constraint(entry) else (),
            )
        )
    return out
