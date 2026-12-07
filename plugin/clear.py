"""KiCad action: Remove copperlint's marker shapes from the board."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher  # noqa: E402

raise SystemExit(launcher.run("clear"))
