"""KiCad action: Show what copperlint's background program is doing and who runs it."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher  # noqa: E402

raise SystemExit(launcher.run("status"))
