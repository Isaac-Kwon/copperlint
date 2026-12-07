"""KiCad action: Attach copperlint to this KiCad and open its window."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import launcher  # noqa: E402

raise SystemExit(launcher.run("start"))
