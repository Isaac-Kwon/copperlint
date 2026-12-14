### Routing

- `copperlint route BOARD -o COPY`: routes a board into a separate copy. Nets are joined with tracks and vias,
  ground nets are poured, and every pad of a poured net gets a join (thermal relief by default, solid for
  exposed pads or an approved entry), written as design rules next to the copy. With `kicad-cli` the zones of
  the copy are refilled; `--verify-drc` and `--lint` compare the copy with the input. The result file is
  `copperlint/route@0`.
- Design intent has a `routing` section: nets in scope, method, layers, width, pad joins.
