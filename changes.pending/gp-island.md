### Lint

- New rule ISLAND: pour copper with no pad of its net in its piece (dead), and large pour pieces tied to their net
  by fewer than two pads, vias or tracks (weak). Zones without a net are skipped, and hatched or unfilled zones are
  reported as unknown until they are refilled in KiCad.
- New rule PLANE-FRAG: a ground plane split into several pieces on one layer, and long runs of other nets' tracks
  inside a ground plane on its own layer. Fix by joining the pieces or moving the track to a signal layer.
