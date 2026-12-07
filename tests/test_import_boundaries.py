"""Core purity: pure packages must not import KiCad, network, subprocess or file-writing modules.

The check is a static AST scan. It does not see dynamic imports (importlib, __import__); those are
out of scope and should be caught in review.
"""

import ast
from collections.abc import Iterable
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "copperlint"
PURE_DIRS = ("core", "rules", "intent", "solver", "copper")

BANNED_PREFIXES = (
    "kipy",
    "socket",
    "http",
    "urllib",
    "requests",
    "httpx",
    "subprocess",
    "copperlint.io",
    "copperlint.bridge",
    "copperlint.mcp",
    "copperlint.dashboard",
)


def _is_banned(module: str) -> bool:
    return any(module == prefix or module.startswith(prefix + ".") for prefix in BANNED_PREFIXES)


def _imported_names(tree: ast.AST, package: tuple[str, ...]) -> list[tuple[int, str]]:
    """Absolute dotted names imported by ``tree``, with line numbers.

    ``package`` is the dotted package path of the module being scanned, used to resolve relative imports.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                up = node.level - 1
                anchor = package[: len(package) - up] if up else package
                parts = [*anchor, *([node.module] if node.module else [])]
                base = ".".join(parts)
            if base:
                found.append((node.lineno, base))
            # "from copperlint import io" imports copperlint.io, so check the alias names too.
            found.extend((node.lineno, f"{base}.{alias.name}") for alias in node.names if base)
    return found


def scan_tree(src_root: Path, dirs: Iterable[str]) -> list[str]:
    """Return one message per banned import found under ``src_root/<dir>`` for each dir that exists.

    ``src_root`` is the package directory (``.../src/copperlint``).
    """
    violations: list[str] = []
    for name in dirs:
        pkg_dir = src_root / name
        if not pkg_dir.is_dir():
            continue
        for path in sorted(pkg_dir.rglob("*.py")):
            rel_parts = path.relative_to(src_root).parts[:-1]
            package = (src_root.name, *rel_parts)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            reported_lines: set[int] = set()
            for lineno, module in _imported_names(tree, package):
                if lineno in reported_lines or not _is_banned(module):
                    continue
                reported_lines.add(lineno)
                rel = path.relative_to(src_root.parent.parent)
                violations.append(f"{rel.as_posix()}:{lineno}: imports {module}")
    return violations


def test_pure_packages_have_no_banned_imports() -> None:
    violations = scan_tree(SRC_ROOT, PURE_DIRS)
    assert not violations, "banned imports in pure packages:\n" + "\n".join(violations)


def test_checker_catches_bad_imports(tmp_path: Path) -> None:
    src_root = tmp_path / "src" / "copperlint"
    rules_dir = src_root / "rules"
    rules_dir.mkdir(parents=True)
    (src_root / "__init__.py").write_text("", encoding="utf-8")
    (rules_dir / "__init__.py").write_text("", encoding="utf-8")
    (rules_dir / "bad.py").write_text(
        "import subprocess\n"
        "from copperlint.io import reader\n"
        "from ..bridge import live\n"
        "import urllib.request\n"
        "import json\n",
        encoding="utf-8",
    )

    violations = scan_tree(src_root, PURE_DIRS)

    joined = "\n".join(violations)
    assert "bad.py:1: imports subprocess" in joined
    assert "bad.py:2: imports copperlint.io" in joined
    assert "bad.py:3: imports copperlint.bridge" in joined
    assert "bad.py:4: imports urllib.request" in joined
    assert "json" not in joined
    assert len(violations) == 4


@pytest.mark.parametrize("dirname", PURE_DIRS)
def test_missing_pure_dir_is_skipped(tmp_path: Path, dirname: str) -> None:
    src_root = tmp_path / "src" / "copperlint"
    src_root.mkdir(parents=True)
    assert scan_tree(src_root, [dirname]) == []
