"""Link and asset check for a built site, served under its real sub-path.

Copies the built folder to ``<tmp>/<base path>``, serves ``<tmp>`` with a local HTTP server (so the site sits
at ``http://127.0.0.1:PORT/copperlint/``, as on GitHub Pages) and requests every internal link, image, script,
stylesheet and CSS ``url()`` found in every HTML page. Fails on a missing target, a missing ``#fragment``, and
on any root-absolute URL that escapes the base path (it would break under a sub-path). Links to the site's own
origin (canonical URLs, the sitemap) are mapped to the local server; other hosts are not contacted.
The report viewer's ``?report=`` parameter is checked like a link.

Usage: python scripts/check_links.py SITE_DIR [--site-url https://example.invalid/copperlint/]
Exit codes: 0 all resolve, 1 broken links, 2 usage error.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import re
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urldefrag, urljoin, urlsplit

DEFAULT_SITE_URL = "https://example.invalid/copperlint/"
URL_ATTRS = {"href", "src", "poster", "data-src"}
CSS_URL = re.compile(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)")
SKIP_SCHEMES = ("mailto:", "tel:", "javascript:", "data:", "blob:")


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.urls: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v for k, v in attrs if v is not None}
        for k in URL_ATTRS & a.keys():
            if tag == "link" and a.get("rel") in ("preconnect", "dns-prefetch"):
                continue
            self.urls.append(a[k])
        if "id" in a:
            self.ids.add(a["id"])
        if tag == "a" and "name" in a:
            self.ids.add(a["name"])


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


def _fetch(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310 (loopback only)
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except urllib.error.URLError:
        return 0, b""


def check(site: Path, site_url: str = DEFAULT_SITE_URL) -> list[str]:
    """Problems found (empty when every internal link and asset resolves under the sub-path)."""
    split = urlsplit(site_url)
    base = split.path if split.path.endswith("/") else split.path + "/"
    origin = f"{split.scheme}://{split.netloc}"
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(site, root / base.strip("/"))
        handler = functools.partial(_Quiet, directory=str(root))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        local = f"http://127.0.0.1:{port}"
        try:
            cache: dict[str, tuple[int, bytes]] = {}
            ids_of: dict[str, set[str]] = {}

            def get(url: str) -> tuple[int, bytes]:
                if url not in cache:
                    cache[url] = _fetch(url)
                return cache[url]

            def check_url(raw: str, page_url: str, page: str) -> None:
                if not raw.strip() or raw.startswith(SKIP_SCHEMES):
                    return
                full = urljoin(page_url, raw.strip())
                parts = urlsplit(full)
                if parts.scheme in ("http", "https") and f"{parts.scheme}://{parts.netloc}" == origin:
                    full = local + full[len(origin) :]
                    parts = urlsplit(full)
                if parts.netloc != f"127.0.0.1:{port}":
                    if parts.scheme not in ("http", "https"):
                        return
                    return  # another host: not contacted
                if (
                    raw.strip().startswith("/")
                    and not raw.strip().startswith("//")
                    and not parts.path.startswith(base)
                ):
                    problems.append(f"{page}: root-absolute URL outside {base}: {raw}")
                    return
                if not parts.path.startswith(base):
                    problems.append(f"{page}: link leaves the base path {base}: {raw}")
                    return
                target, frag = urldefrag(full)
                target = target.split("?", 1)[0] if "?" in target else target
                status, body = get(target)
                if status != 200:
                    problems.append(f"{page}: {raw} -> HTTP {status or 'no answer'}")
                    return
                if frag and target.endswith(("/", ".html")):
                    if target not in ids_of:
                        c = _Collector()
                        c.feed(body.decode("utf-8", errors="replace"))
                        ids_of[target] = c.ids
                    if frag not in ids_of[target]:
                        problems.append(f"{page}: {raw} -> no #{frag} on the target page")
                for rep in parse_qs(parts.query).get("report", []):
                    check_url(rep, full, f"{page} (report parameter)")

            for html in sorted(site.rglob("*.html")):
                rel = html.relative_to(site).as_posix()
                page_url = f"{local}{base}{rel}"
                if rel.endswith("index.html"):
                    page_url = f"{local}{base}{rel[: -len('index.html')]}"
                c = _Collector()
                c.feed(html.read_text(encoding="utf-8", errors="replace"))
                for u in c.urls:
                    check_url(u, page_url, rel)
            for css in sorted(site.rglob("*.css")):
                rel = css.relative_to(site).as_posix()
                page_url = f"{local}{base}{rel}"
                for u in CSS_URL.findall(css.read_text(encoding="utf-8", errors="replace")):
                    check_url(u, page_url, rel)
        finally:
            server.shutdown()
            server.server_close()
    return sorted(set(problems))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check links and assets of a built site under its sub-path.")
    ap.add_argument("site", type=Path)
    ap.add_argument("--site-url", default=DEFAULT_SITE_URL)
    ns = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if not ns.site.is_dir():
        print(f"not a folder: {ns.site}", file=sys.stderr)
        return 2
    problems = check(ns.site, ns.site_url)
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        print(f"check_links: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print("check_links: every internal link and asset resolves")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
