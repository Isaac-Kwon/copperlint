### Lint

- New rule GND-POLICY: the ground plane follows the ground policy declared for a partition. With
  `split_at_boundary`, ground copper may cross the partition boundary only under the boundary parts; with
  `solid_partitioned`, the plane under the partition must be one piece with the plane around it and must not
  have a long slot along the boundary. Planes that are hatched or not filled are reported as unknown: refill
  the zones in KiCad first. The rule needs an approved partition with a region or components.
