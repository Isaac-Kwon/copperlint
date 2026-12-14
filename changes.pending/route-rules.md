### Lint

- New rule ROUTE-OPEN: nets whose pads are not all joined by copper, with the nearest open pad pair. Boards with
  no copper are not judged, and nets with an unfilled zone are reported as unknown until they are refilled.
- New rule ROUTE-VIA: signal nets that use more than 2 vias per routed connection. Plane nets and stitching vias
  are not counted.
