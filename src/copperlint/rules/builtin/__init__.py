"""Built-in rules: one module per rule, each registering itself in the default registry on import.

Add a rule by adding a module here; nothing else needs editing apart from its catalog row.
"""

import importlib
import pkgutil

for _info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
    if not _info.name.startswith("_"):
        importlib.import_module(f"{__name__}.{_info.name}")
