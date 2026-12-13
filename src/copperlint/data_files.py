"""Where the repository's data folders (``schemas/``, ``fab_profiles/``) are for this copy of copperlint.

An installed wheel carries them inside the package as ``<name>_files`` (see ``pyproject.toml``). A source
checkout has them at the repository root, and the PyInstaller program beside its executable: both are two
levels above this package's folder. Read only, so the pure packages may import it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

_PACKAGE: Final = Path(__file__).resolve().parent


def data_dir(name: str) -> Path:
    """The folder ``name`` (``"schemas"`` or ``"fab_profiles"``)."""
    packaged = _PACKAGE / f"{name}_files"
    return packaged if packaged.is_dir() else _PACKAGE.parents[1] / name
