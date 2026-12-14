### Lint

- New rule HS-BEND: right-angle and sharper corners on fast nets, and acute corners on any signal net.
- New rule MEANDER-UNMATCHED: serpentines on a net that has no length or timing target.
- New rule NOISE-3W: a fast or switching net running alongside a sensitive net closer than three track widths.
- New rule PWR-NECK: a power path that narrows well below its own width away from a small pin.
- New rule PWR-IND-CLEAR: signal copper under a power inductor, pour under an unshielded one, and sensitive parts
  in its stray field. Say whether an inductor is shielded with the new optional `inductor_shielding` field of a
  `regulators` entry; it is never guessed from anything but an unambiguous word in the part's name.
- New rule HV-SPACE: copper spacing between nets by their voltage difference, from the IPC-2221B table. Net
  voltages come from the new optional `voltage_v` field of a net class, or from power net names such as `+24V`.
  With an approved class voltage, `copperlint dru` also writes these clearances into the managed rules block.
