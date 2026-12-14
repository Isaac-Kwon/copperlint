### Lint

- New rule STITCH: ground pours on two copper layers that overlap but are not joined by enough vias. It checks that no
  point of the overlap lies farther from a joining via or through-hole pin than a square grid of `pitch_mm` (default
  10 mm) would leave, and reports the farthest point and the area beyond. A hatched or unfilled pour is reported as
  unknown, not as clean.
- New rule EMC-EDGE-STITCH: a via fence along the board edge where ground pours on two layers reach it. It only runs
  when you give the board `max_freq_mhz` (the pitch is then one twentieth of the wavelength on FR-4) or `pitch_mm`;
  without either it says it is not applicable.
