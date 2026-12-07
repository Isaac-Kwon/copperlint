"""Regenerate ``tests/golden/<board>/<rule>.json`` for the committed boards and every registered rule.

Run only when a rule or the engine changed on purpose; state the reason per rule in the commit body.
Usage: py -m uv run python scripts/regen_goldens.py [board ...]
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from golden_slices import GOLDEN_DIR, all_slices, committed_boards, lint_body_of  # noqa: E402


def main(argv: list[str]) -> int:
    boards = committed_boards()
    unknown = [a for a in argv if a not in boards]
    if unknown:
        print(f"unknown board(s): {', '.join(unknown)}; known: {', '.join(boards)}", file=sys.stderr)
        return 2
    changed = 0
    for name, path in boards.items():
        if argv and name not in argv:
            continue
        slices = all_slices(lint_body_of(path))
        out_dir = GOLDEN_DIR / name
        out_dir.mkdir(parents=True, exist_ok=True)
        for old in out_dir.glob("*.json"):
            if old.stem not in slices:
                old.unlink()
                changed += 1
                print(f"removed {old.relative_to(ROOT)}")
        for rule_id, data in slices.items():
            target = out_dir / f"{rule_id}.json"
            if not target.is_file() or target.read_bytes() != data:
                target.write_bytes(data)
                changed += 1
                print(f"wrote {target.relative_to(ROOT)}")
    print(f"{changed} file(s) changed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
