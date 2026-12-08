"""Datasheet fetching policy. Fetching ships disabled: this module holds the gates and the refusal message,
and contains no network code, so nothing can leave the machine through it.

The user setting ``documents.fetch`` (``config.toml``, section ``[documents]``) defaults to ``never``. The
only way to get a document into the store in this build is ``copperlint documents add`` (a local file).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from copperlint.core.model import BoardStatic
from copperlint.intent.entries import as_map
from copperlint.intent.evidence import field_ci

CONFIG_KEY: Final = "documents.fetch"
ADD_HINT: Final = "register a local file with `copperlint documents add FILE --mpn PART`"


class FetchRefused(Exception):
    """A fetch that was not attempted. ``code`` is stable; no request was made."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def datasheet_urls(static: BoardStatic) -> dict[str, list[str]]:
    """``http(s)`` Datasheet-field URLs of the board's parts, mapped to the references that carry them."""
    out: dict[str, list[str]] = {}
    for fp in static.footprints:
        v = (field_ci(fp, "Datasheet") or "").strip()
        if v.lower().startswith(("http://", "https://")):
            out.setdefault(v, []).append(fp.ref)
    return {u: sorted(r) for u, r in sorted(out.items())}


def check_fetch(config_value: str, intent: Mapping[str, Any], static: BoardStatic | None, url: str) -> None:
    """Raise ``FetchRefused`` unless ``url`` may be fetched. In this build it always raises: the gates are
    evaluated in order so the message names the first one that is closed, and the last one is the missing
    network path itself."""
    if config_value != "per_project":
        raise FetchRefused(
            "documents_not_allowed",
            f"fetching is disabled: config key {CONFIG_KEY} is {config_value!r} (default 'never'); "
            + ADD_HINT,
        )
    docs = as_map(as_map(intent.get("project")).get("documents"))
    if docs.get("fetch") != "allow":
        raise FetchRefused(
            "documents_not_allowed",
            f"this project has not opted in (intent project.documents.fetch is not 'allow'); {ADD_HINT}",
        )
    if static is None or url not in datasheet_urls(static):
        raise FetchRefused("url_not_on_board", f"{url} is not the Datasheet field of any part on the board")
    raise FetchRefused(
        "not_available",
        f"this build has no network fetch path even with {CONFIG_KEY} = 'per_project'; {ADD_HINT}",
    )
