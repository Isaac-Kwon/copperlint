"""Generate a synthetic KiCad board with N two-pad footprints on a grid (for polling-cost probes).

    python gen_board.py OUT_DIR N

Writes OUT_DIR/b.kicad_pcb (format 20240108, which KiCad 10 reads and upgrades) with deterministic uuids.
"""

import sys
import uuid
from pathlib import Path

NS = uuid.UUID("6d1c2f64-0000-4000-8000-000000000001")


def uid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


def footprint(i: int, x: float, y: float) -> str:
    ref = f"R{i}"
    return f"""  (footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu") (uuid "{uid(ref)}") (at {x:.3f} {y:.3f})
    (property "Reference" "{ref}" (at 0 -1.5 0) (layer "F.SilkS") (uuid "{uid(ref + "r")}") (effects (font (size 1 1) (thickness 0.15))))
    (property "Value" "10k" (at 0 1.5 0) (layer "F.Fab") (uuid "{uid(ref + "v")}") (effects (font (size 1 1) (thickness 0.15))))
    (attr smd)
    (fp_rect (start -1.5 -0.75) (end 1.5 0.75) (stroke (width 0.05) (type solid)) (fill none) (layer "F.CrtYd") (uuid "{uid(ref + "c")}"))
    (pad "1" smd roundrect (at -0.825 0) (size 0.8 0.95) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25) (uuid "{uid(ref + "1")}"))
    (pad "2" smd roundrect (at 0.825 0) (size 0.8 0.95) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25) (uuid "{uid(ref + "2")}"))
  )
"""


def board(n: int) -> str:
    cols = max(1, int(n**0.5) + 1)
    body = "".join(footprint(i + 1, 10 + (i % cols) * 4.0, 10 + (i // cols) * 3.0) for i in range(n))
    return f"""(kicad_pcb (version 20240108) (generator "copperlint-probe") (generator_version "8.0")
  (general (thickness 1.6) (legacy_teardrops no))
  (paper "A3")
  (layers
    (0 "F.Cu" signal) (31 "B.Cu" signal)
    (32 "B.Adhes" user "B.Adhesive") (33 "F.Adhes" user "F.Adhesive")
    (34 "B.Paste" user) (35 "F.Paste" user)
    (36 "B.SilkS" user "B.Silkscreen") (37 "F.SilkS" user "F.Silkscreen")
    (38 "B.Mask" user) (39 "F.Mask" user)
    (40 "Dwgs.User" user "User.Drawings") (41 "Cmts.User" user "User.Comments")
    (44 "Edge.Cuts" user) (45 "Margin" user)
    (46 "B.CrtYd" user "B.Courtyard") (47 "F.CrtYd" user "F.Courtyard")
    (48 "B.Fab" user) (49 "F.Fab" user)
  )
  (setup (pad_to_mask_clearance 0) (pcbplotparams (layerselection 0x00010fc_ffffffff)))
  (net 0 "")
{body}  (gr_rect (start 5 5) (end {10 + cols * 4.0 + 5:.1f} {10 + (n // cols + 1) * 3.0 + 5:.1f}) (stroke (width 0.1) (type default)) (fill none) (layer "Edge.Cuts") (uuid "{uid("outline")}"))
)
"""


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    (out / "b.kicad_pcb").write_text(board(int(sys.argv[2])), encoding="utf-8", newline="\n")
