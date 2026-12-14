"""The window's translations agree with the code: keys, English texts, placeholders, where Hangul may be."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

import pytest

from copperlint.dashboard.viewer import STATIC_DIR

KEY = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")
STR = r'"((?:[^"\\\n]|\\.)*)"'
CALL = re.compile(r"(?<![\w.$])t\(\s*" + STR + r"\s*,\s*" + STR + r"\s*[,)]")
ANY_CALL = re.compile(r"(?<![\w.$])t\(")
DICT_LINE = re.compile(r'  "([^"]+)": ' + STR + ",")
PLACEHOLDER = re.compile(r"\{([a-z0-9_]+)\}", re.I)
HANGUL = re.compile(r"[ᄀ-ᇿ㄰-㆏가-힯]")
LANGS = ("ko",)
CODE = sorted(p for p in STATIC_DIR.glob("*.js") if p.name != "i18n.js" and not p.name.startswith("i18n-"))
PAGE_ATTRS = {
    "data-i18n-title": "title",
    "data-i18n-placeholder": "placeholder",
    "data-i18n-aria-label": "aria-label",
}


def _literal(text: str) -> str:
    return json.loads(f'"{text}"')


def _code_keys() -> dict[str, set[str]]:
    """key -> the English texts written for it in the scripts."""
    out: dict[str, set[str]] = {}
    for path in CODE:
        for key, english in CALL.findall(path.read_text(encoding="utf-8")):
            out.setdefault(key, set()).add(_literal(english))
    return out


class _PageText(HTMLParser):
    """key -> English, from data-i18n (element text) and data-i18n-<attr> (attribute) in the page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []
        self.errors: list[str] = []
        self._open: tuple[str, str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if self._open:
            self.errors.append(f"<{tag}> inside the data-i18n element {self._open[1]!r}")
        for data, attr in PAGE_ATTRS.items():
            key = a.get(data)
            if key is not None:
                english = a.get(attr)
                if not english:
                    self.errors.append(f"{data}={key!r} on an element without {attr}")
                self.found.append((key, english or ""))
        key = a.get("data-i18n")
        if key is not None:
            self._open = (tag, key, [])

    def handle_data(self, data: str) -> None:
        if self._open:
            self._open[2].append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._open and self._open[0] == tag:
            text = "".join(self._open[2])
            if text != text.strip() or not text:
                self.errors.append(
                    f"data-i18n={self._open[1]!r}: text must be non-empty with no outer spaces"
                )
            self.found.append((self._open[1], text))
            self._open = None


def _page_keys() -> tuple[dict[str, set[str]], list[str]]:
    parser = _PageText()
    parser.feed((STATIC_DIR / "index.html").read_text(encoding="utf-8"))
    parser.close()
    out: dict[str, set[str]] = {}
    for key, english in parser.found:
        out.setdefault(key, set()).add(english)
    return out, parser.errors


def _used() -> dict[str, set[str]]:
    used = _code_keys()
    for key, texts in _page_keys()[0].items():
        used.setdefault(key, set()).update(texts)
    return used


def _dictionary(lang: str) -> list[tuple[str, str]]:
    lines = (STATIC_DIR / f"i18n-{lang}.js").read_text(encoding="utf-8").splitlines()
    start = lines.index("export default {")
    end = lines.index("};")
    entries: list[tuple[str, str]] = []
    for line in lines[start + 1 : end]:
        m = DICT_LINE.fullmatch(line)
        assert m, f'i18n-{lang}.js: not one \'  "key": "text",\' entry: {line!r}'
        entries.append((m.group(1), _literal(m.group(2))))
    assert all(not ln.strip() or ln.startswith("//") for ln in lines[:start]), f"i18n-{lang}.js: header"
    return entries


def test_every_t_call_has_a_literal_key_and_english_text() -> None:
    for path in CODE:
        text = path.read_text(encoding="utf-8")
        assert len(ANY_CALL.findall(text)) == len(CALL.findall(text)), (
            f"{path.name}: a t() call whose key or English text is not a string literal"
        )


def test_keys_are_dotted_and_one_key_has_one_english_text() -> None:
    _, errors = _page_keys()
    assert not errors, errors
    for key, texts in _used().items():
        assert KEY.fullmatch(key), f"key {key!r}: lower case words joined by dots, at least two parts"
        assert len(texts) == 1, f"key {key!r} has more than one English text: {sorted(texts)}"
        assert next(iter(texts)).strip(), f"key {key!r} has an empty English text"


@pytest.mark.parametrize("lang", LANGS)
def test_dictionary_has_exactly_the_used_keys_sorted_with_the_same_placeholders(lang: str) -> None:
    entries = _dictionary(lang)
    keys = [k for k, _ in entries]
    assert keys == sorted(set(keys)), f"i18n-{lang}.js: keys must be unique and sorted"
    used = _used()
    assert sorted(set(used) - set(keys)) == [], f"i18n-{lang}.js lacks these keys"
    assert sorted(set(keys) - set(used)) == [], f"i18n-{lang}.js has keys the window no longer uses"
    for key, text in entries:
        english = next(iter(used[key]))
        assert text.strip(), f"{lang} {key}: empty"
        assert sorted(set(PLACEHOLDER.findall(text))) == sorted(set(PLACEHOLDER.findall(english))), (
            f"{lang} {key}: placeholders differ from the English {english!r}"
        )


def test_hangul_only_in_the_korean_dictionary_and_the_language_names() -> None:
    for path in sorted(STATIC_DIR.iterdir()):
        if path.suffix not in {".js", ".html", ".css"} or path.name == "i18n-ko.js":
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if HANGUL.search(line):
                assert path.name == "i18n.js" and "LANGUAGES" in line, (
                    f"{path.name}:{n}: Hangul outside i18n-ko.js"
                )


def test_every_language_has_a_dictionary_module_and_a_name() -> None:
    i18n = (STATIC_DIR / "i18n.js").read_text(encoding="utf-8")
    for lang in LANGS:
        assert f'from "./i18n-{lang}.js"' in i18n
        assert re.search(rf"\b{lang}: \"", i18n), lang
    assert sorted(p.name for p in STATIC_DIR.glob("i18n-*.js")) == sorted(f"i18n-{lang}.js" for lang in LANGS)
