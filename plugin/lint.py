"""KiCad action: Ask copperlint to re-read the board and lint it."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher  # noqa: E402

raise SystemExit(launcher.run("lint"))
