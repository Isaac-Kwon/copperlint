# Mixed ADC / DAC boards: planner checklist

Work per converter, then per shared item. Tick each line as: set from a document (cited), set from the
schematic or pin table (structure), asked of the person (required input), or not applicable.

## Ask the person first

- Resolution and sample rate, the input bandwidth, the noise target (what the board must achieve).
- Which nets are analog ground, digital ground, chassis; where they are meant to meet.
- Which connector carries the analog signal in or out; which side of the board is analog.
- Any parts that must not move (a mechanical fit): they lock them in KiCad.

## Per converter (`data_converters`)

| Item | Where it comes from | If unknown |
| --- | --- | --- |
| Analog input / output pins | pin table | ask |
| Reference pins, clock pins, digital interface pins, data output pins | pin table | ask |
| Analog supply pins and digital supply pins | pin table | ask |
| Single or split supply | datasheet "power supply" section | `split` is the default; say it is a default |
| How the analog rail is cut from digital | datasheet / EVM design | leave the filter field out |
| Ground pins; policy `all_to_analog` or `split` | datasheet "grounding" section | leave it out; the ground-pin rule then reports unknown |
| Analog and digital ground net names | netlist | ask |
| Output damping resistor distance (`max_output_resistor_mm`) | datasheet layout section | leave out |

## Reference (`references`)

- Which part feeds which converter pin (`load_pins`), or `internal: true` for a converter's own reference.
- Output and reference-pin capacitors (`caps`); where the reference return lands (`return_pin`).
- Stress limits (`min_edge_mm`, `max_edge_mm`, `min_hole_mm`, `min_connector_mm`, `min_heat_mm` with
  `heat_sources`): only from a document that asks for them. No default exists.

## Grounds and returns (`ground_domains`)

- Domains (net names), the `bridge` (a ferrite, resistor or zero-ohm link) if there is one, the `star_point`
  pin or part, `sense_pins` that must see no foreign return, `return_pins` of noisy loads.
- Do not assert a split ground because it sounds careful. If the datasheet says one ground plane, say so and
  propose one domain.

## Clock (`clocks`)

- Source pin, every receiver pin, `kind: sample` for converter clocks, `matched: true` when several
  converters sample together, `rise_time_ns` if known. `max_length_mm`, `max_vias`, `min_gap_mm` only from a
  document.

## Front end and outputs

- `analog_channels`: stages in signal order (connector, protection, filter, driver, converter pin).
- `filters` `adc_driver`: `target` pin and `max_distance_mm` (required; from the datasheet driver circuit).
- `ac_couplings`: `cap`, bias parts and net; `min_signal_hz` is required input from the person, the
  ACNET-CHECK corner cannot be judged without it.
- `guards` for high-impedance nodes: `guarded` nets and `guard` net, `drive` ground or driven.
- `sensor_chains` for shunt / sense pairs.
- DAC output: the reconstruction filter and the output connector as an `analog_channels` entry.

## Supplies

- Ferrite or resistor between rails: `supply_chains` (rails noisy first, `sensitive_loads` on the cleanest).
- LDO feeding analog: `ldos` with `ground_nets` and `loads`; low-noise LDO capacitor distance from its
  datasheet.
- Switching regulator on the same board: `regulators` with `switch_nets`, `feedback_net`,
  `sensitive_nets` (the analog nets it must stay away from), `fsw_khz`.
- Vendor decoupling tables: `decap_requirements` with one row per table row, `max_dist_mm` from the page.

## Before you propose

- Every number set has a quote on a stored page that holds that number.
- Every role list was checked against the pin table, not the net names alone.
- `get_planner_context kind=unknowns` was read before and after; remaining unknowns are listed in the
  hand-over.
- The hand-over names the converter-role and reference entries first: they switch on the most rules.
