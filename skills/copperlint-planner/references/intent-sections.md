# Intent sections the planner writes

Schema: `copperlint/intent@0` (see the schema page of the docs site). Every entry has an `id`; copperlint
fills `status: proposed`, `provenance {by: ai, source, at}` and `bound` (a fingerprint of the parts a limit
or constraint names, so a changed part makes the entry stale). Do not write those fields.

## Structure and limits

| Section | Use for | Key fields |
| --- | --- | --- |
| `groups` | parts that move together: a regulator with its capacitors, a crystal with its load capacitors | `components`, `lead`, `allowed_rot_deg` |
| `anchors` | a part fixed on an edge or position: connectors, mounting holes | `component`, `edge` (N/S/E/W), `at_mm`, `rot_deg`, `side`, `overhang_mm` (past the edge) or `inset_mm` (inside it), `external`; with `edge`, `at_mm` sets the position along the edge only |
| `partitions`, `keepouts` | areas for domains; areas a class of part must stay out of | see schema |
| `limits` | one rule parameter for one part, pin, net, pair or entry | `rule`, `param`, `value`, `on`, `citations` |
| `constraints` | a requirement no named rule states | `kind`, `purpose`, kind fields, `citations` |

`limits.on` is exactly one of `{part: U4}`, `{pin: U4.2}`, `{net: +5V}`, `{pair: [C8, U4]}`,
`{group: hot_loops/BUCK_LOOP}`. The value is in the unit the parameter declares. Which parameters accept
which kind of `on`, and which direction is stricter, comes from `get_planner_context kind=kinds`. The
strictest approved value wins when several match one instance, so a citation can only tighten, never exempt.

Constraint kinds: `CON-DIST` (a, b, max_mm / min_mm, measure), `CON-REGION` (components, mode keep-in /
keep-out, polygon_mm, frame), `CON-SIDE` (components, side or same_side_as), `CON-ORIENT` (components,
allowed_rot_deg or relative_to + delta_deg), `CON-SPREAD` (components, max_extent_mm), `CON-NET-LEN` (net,
max_length_mm, from / to), `CON-NET-VIAS` (net, max_vias).

## Citations

`citations: [{doc, page, quote}]`, at most 5 per entry. `doc` is the id from `kind=parts` or
`documents list` (`sha256:...`). `quote`: 12 to 600 characters, verbatim from the page (whitespace may
differ), and it must hold the number you set, in the direction you set it ("within 2 mm" for `max` 2).
Refusals you can fix: `not_found` (wrong text, wrong page), `too_short`, `found_other_page` (use that page),
an unresolved name. A unit conversion (mil to mm) is still your number: quote the original and state the
conversion in `note`.

## Roles for the lint rules (mixed-signal and power)

| Section | Feeds | Key fields |
| --- | --- | --- |
| `data_converters` | MS-DIG-AWAY, AN-DIG-UNDER, MS-STACK-OVERLAP, MS-PIN-GND, MS-SUPPLY-SPLIT, MS-OUT-DAMP, MS-IC-ORIENT | `part`, `kind`, `analog_pins`, `reference_pins`, `digital_pins`, `clock_pins`, `output_pins`, `analog_supply_pins`, `digital_supply_pins`, `supply` (single / split), `analog_supply_filter`, `ground_pins`, `ground_pin_policy`, `analog_ground_nets`, `digital_ground_nets`, `max_output_resistor_mm` |
| `references` | REF-TOPO, REF-KELVIN, REF-STRESS | `part`, `internal`, `output_pin`, `ground_pin`, `load_pins`, `return_pin`, `caps`, `min_edge_mm`, `max_edge_mm`, `min_hole_mm`, `min_connector_mm`, `min_heat_mm`, `heat_sources` |
| `ground_domains` | STAR-TIE, STAR-RETURN | `domains`, `bridge`, `star_point`, `sense_pins`, `return_pins` |
| `clocks` | MS-CLK-ADC, CLK-FANOUT | `source` / `sources`, `loads`, `kind`, `topology`, `matched`, `rise_time_ns`, `max_length_mm`, `max_vias`, `min_gap_mm`, `max_skew_mm` |
| `analog_channels` | MS-INPUT-CHAIN | `stages` (connector to converter), `max_stage_mm`, `max_filter_mm`, `order_tol_mm` |
| `filters` | PROX-CRIT (`adc_driver`), PSU-AN-FILTER | `kind` (e.g. `adc_driver`, `psu_filter`), `components`, `target`, `max_distance_mm`, `element`, `raw_net`, `clean_net`, `loads` |
| `ac_couplings` | ACNET-CHECK, ACCAP-POS | `cap`, `bias_parts`, `bias_net`, `end_pin`, `min_signal_hz`, `corner_ratio`, `max_dist_mm` |
| `guards` | HIZ-SPACE, GUARD-RING, GUARD-NET, GUARD-VIA, HIZ-UNDER | `guarded`, `guard`, `drive`, `drivers`, `min_clearance_mm`, `guard_gap_mm`, `style`, `stitch_pitch_mm` |
| `sensor_chains` | SENSE-PAIR | `kind`, `p`, `n`, `shunt`, `amp`, `filter`, `gap_mm`, `max_uncoupled_mm` |
| `regulators` | PWR-FB-ROUTE, PWR-SW-CLEAR, PWR-SW-SHIELD, PWR-CIN-ORDER, PWR-FB-NODE | `ic`, `topology`, `switch_nets`, `inductor`, `input_net`, `output_net`, `input_caps`, `output_caps`, `feedback_net`, `feedback_pin`, `divider`, `sensitive_nets`, `fsw_khz` |
| `ldos` | PSU-AN-LDO | `ic`, `input_pin`, `output_pin`, `ground_pin`, `ground_nets`, `loads`, `source`, `sense`, `max_cap_dist_mm` |
| `supply_chains` | PSU-AN-ORDER | `rails` (noisy first), `sensitive_loads`, `noisy_loads` |
| `decap_requirements` | PDN-CAPSET | `ic`, `rail`, `items` (one row per vendor table row), `max_dist_mm`, `value_tolerance` |
| `net_signals` | HS-BEND, RET-PATH, RET-VIA, STACK-REF, STUB (scope: a record with an edge up to `scope_max_rise_ps` brings its net in); MS-CLK-ADC, MS-DIG-AWAY, NOISE-3W (an intolerant victim record lists runs that reach `sim_margin_ratio` of the allowance as needing simulation); ROUTE-DETOUR (net speed order). The router does not read it. | `nets`, `role` (aggressor / victim / both), `edge_rise_ps`, `toggle_khz`, `bandwidth_khz`, `swing_mv`, `noise_tolerance_uv`, `basis` and `cite` per field |
| `hot_loops`, `net_classes`, `diff_pairs`, `matched_groups`, `current_paths`, `kelvin`, `interfaces`, `thermal_pairs` | power loops, widths, pairs, sense | see schema |

Numbers in these sections that are limits (`max_length_mm`, `min_gap_mm`, `max_dist_mm`, ...) follow the same
rule as `limits`: set them only from a document, else leave them out and the rule uses its default or reports
the value as required input. Pin lists and part names are not numbers; take them from the pin table and the
netlist.

### `net_signals`: per-net speed and noise

Integers only: ps, kHz, mV, uV. A field you leave out is unknown, never zero. `basis` maps each given field to
`datasheet`, `intent` or `heuristic`; `cite` maps it to the datasheet name with page or table, or to the
intent entry id (`clocks/CLK_SAMPLE`). `cite` is required for `datasheet` and `intent`, left out for
`heuristic`. Order of sources: the driver or converter datasheet, then the approved intent, then these
category defaults. All defaults are heuristic (from memory, unverified); the person approves or changes them.

| Net category (how you find it) | `role` | `edge_rise_ps` | `swing_mv` |
| --- | --- | --- | --- |
| `clocks` entry with `rise_time_ns` | aggressor | `rise_time_ns` x 1000, basis `intent`, cite `clocks/<id>` | I/O rail |
| clock source with no rise time; `high_speed` class; usb2, usb3, pcie, hdmi, lvds, mipi_dphy, jesd204, ethernet_mdi interfaces; differential pairs | aggressor | 500 | I/O rail |
| `spi` interfaces; converter digital and clock pins | aggressor | 2000 | I/O rail |
| other digital nets | aggressor | 20000 | I/O rail |
| analog, reference, `sensitive`, `guards` nets | victim | none | none |

I/O rail: `voltage_v` of the net class of the driver's I/O supply net, or the output voltage of the regulator
entry of that rail (basis `intent`, cite the class or regulator id),
else 3300 (heuristic). Victim nets get `bandwidth_khz` and `noise_tolerance_uv` only from a datasheet; with
none, propose the record with `role: victim` and no number. Record victim and aggressor nets in separate
entries. You propose; a person approves (every entry you write is `status: proposed`).

## Tool arguments at a glance

| Call | Arguments |
| --- | --- |
| `get_planner_context` | `session`, `kind` (parts, suggestions, unknowns, kinds, document, verify, fetch), `refs`, `sections`, `all_parts`, `doc`, `pages {from, to}`, `find`, `cursor` |
| `propose_intent` | `session`, `entries [{section, entry}]`, `accept [refs]`, `withdraw [proposed refs]`, `dry_run`, `expected_intent_hash` |

Errors: `stale_intent` (the file changed; read again, pass the hash from the details), `no_intent`,
`intent_refused` (you touched an approved entry or wrote a protected field; nothing was written),
`documents_not_allowed` (fetching is off), `unknown_document`.
