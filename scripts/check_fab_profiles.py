"""Re-fetch the source pages of every fab profile and check the quoted text is still there.

Every `source` block in fab_profiles/*.yaml has a `url` and a `note`. The note holds one or more
verbatim quotes from the page, separated by " || "; a part starting with "Note: " is a comment and is not
checked. A quote that no longer appears on the page means the
fab changed that text and the value needs a human look. No board data is involved; only the public
capability pages are fetched.

Usage: python scripts/check_fab_profiles.py [profile_dir]
Exit status: 0 all quotes found, 1 a quote is missing or a page could not be fetched.
"""

from __future__ import annotations

import html
import re
import sys
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import yaml

QUOTE_SEPARATOR = " || "
COMMENT_PREFIX = "Note: "  # a note part with this prefix is our comment, not a quote
USER_AGENT = "Mozilla/5.0 (compatible; copperlint-fab-check)"
DEFAULT_DIR = Path(__file__).resolve().parent.parent / "fab_profiles"


def normalize(page: str) -> str:
    """Page HTML to plain text with collapsed whitespace, so quotes survive layout changes."""
    page = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", page, flags=re.IGNORECASE)
    page = html.unescape(re.sub(r"<[^>]+>", " ", page))
    return re.sub(r"\s+", " ", page).strip()


def fetch_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return normalize(response.read().decode("utf-8", errors="replace"))


def iter_sources(node: Any, path: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield (location, source) for every dict under `source` keys anywhere in a profile."""
    if isinstance(node, dict):
        for key, child in node.items():
            where = f"{path}/{key}"
            if key == "source" and isinstance(child, dict):
                yield where, child
            else:
                yield from iter_sources(child, where)
    elif isinstance(node, list):
        for index, child in enumerate(node):
            yield from iter_sources(child, f"{path}[{index}]")


def check(profile_dir: Path, fetch: Callable[[str], str] = fetch_text) -> tuple[list[str], list[str]]:
    """Return (problems, ok_lines). Each URL is fetched once."""
    pages: dict[str, str | Exception] = {}
    problems: list[str] = []
    checked = 0
    for profile in sorted(profile_dir.glob("*.yaml")):
        data = yaml.safe_load(profile.read_text(encoding="utf-8"))
        for where, source in iter_sources(data):
            url, note = source.get("url"), source.get("note")
            if not url or not note:
                continue
            if url not in pages:
                try:
                    pages[url] = fetch(url)
                except Exception as error:  # network, HTTP, decoding: all mean "cannot verify"
                    pages[url] = error
            page = pages[url]
            if isinstance(page, Exception):
                problems.append(f"{profile.name}{where}: cannot fetch {url}: {page}")
                continue
            for quote in note.split(QUOTE_SEPARATOR):
                if quote.startswith(COMMENT_PREFIX):
                    continue
                quote = normalize(quote)
                checked += 1
                if quote not in page:
                    problems.append(f"{profile.name}{where}: quote missing or changed: {quote!r}")
    return problems, [f"{checked} quotes checked across {len(pages)} pages"]


def main(argv: list[str]) -> int:
    profile_dir = Path(argv[1]) if len(argv) > 1 else DEFAULT_DIR
    problems, info = check(profile_dir)
    for line in problems + info:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
