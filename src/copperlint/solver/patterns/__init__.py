"""Layout pattern generators: one module per pattern kind, each registering itself with ``base.register``
on import. Add a kind by adding a module here (an underscore name is a helper, not imported)."""

import importlib
import pkgutil

for _info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
    if not _info.name.startswith("_") and _info.name != "base":
        importlib.import_module(f"{__name__}.{_info.name}")
