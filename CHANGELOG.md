# Changelog

User-facing changes per release.

## Unreleased

### Assembly leaves room for tracks

- The assembly steps ask for room for one track between neighbouring courtyards instead of packing them edge to edge, so that a track fits between two parts without changing layers. The gap is the track width plus the clearance of the project's Default net class, or 0.4 mm without a project. The plan parameter `place.part_gap_mm` sets another value; 0 gives the old packing. A `gap_mm` the design intent sets for DFA-SPACE wins, and lint reports are unchanged. On four placements each, the open connections after routing fell from 18 to 6 in total on a 43-part test board and from 75 to 23 on a 100-part one, both on two layers. Existing plans get the new gap on their next run.
- `copperlint place` and the placer in the window keep the same gap on a board that was assembled in steps, so they do not push the parts together again. The result names it (`part_gap_mm`). Boards without an assembly plan are placed as before.
- `copperlint assemble` puts a copy of the project files (`.kicad_pro`, `.kicad_dru`) beside the placed copy, so the placer and the router read the same track rules there. Files already in the output folder are replaced only with `--overwrite-copy`.

### Plane vias under many-pin parts

- Routing on boards with inner planes: on a part with 16 pads or more, the via that takes a power or ground pin down to its plane goes on the inner side of the pin row, under the body, when it fits there. Outside the row it stood in the way of the neighbouring signals. On eight placements of a 100-part four-layer test board the open connections fell from 135 to 112 in total; on eight of a 43-part board they stayed level (40 and 39). Boards without inner planes are unchanged.

### Pads too close to the board edge

- New lint rule EDGE-COPPER (SOFT, placement stage): a part whose nearest pad is closer to the board edge or a cut-out than `clearance_mm` (0.5 mm, KiCad's default; set it to your project's value, also per part) is reported before the design-rule check refuses it. The placer and the assembly read it and keep free parts out of that strip. Connectors and mechanical parts (`skip_roles`), anchored parts and card-edge parts are left out. HARD-OUTLINE and its optional `edge_inset_mm` are unchanged.

### Several assemblies, the best routed one kept

- `copperlint assemble --candidates N` assembles the board N ways, routes each placement and keeps the one that routes best: fewest HARD findings, then fewest open connections, then the lowest SOFT cost of the routed copy. The first candidate is the ordinary assembly; the others aim each block at its place in a floorplan of the first one's blocks. `--candidates-lns` judges with the large-neighbourhood search. All placed and routed copies stay in the output folder. Without the option nothing changes.

### Anchors a little inside the board edge

- Design intent: an anchor with `edge` can carry `inset_mm`, the distance inside the edge at which the part's courtyard stops. Lint, the placer, the assembly and the drawn anchor lines follow it. It is refused without `edge` and together with `overhang_mm`; existing files mean what they meant. EDGE-EXIT names it when an edge anchor holds the part it reports.

### Pins shut in at the board edge

- New lint rule EDGE-EXIT (SOFT, placement stage): a pin whose neighbours leave no gap for a track, so that its only way out runs between its part's pads and the board edge, is reported when that strip has less than `min_room_mm` (0.2 mm, heuristic) of room for the track centre. Typical case: the outer row of a 1.27 mm header placed about 1 mm from the edge, whose pins no router can connect. Track width, clearance and copper-to-edge clearance are parameters (0.2, 0.2 and 0.5 mm, KiCad's defaults); set them to your board's rules. Pins on plane nets are left out. The placer reads the rule like any other, so a free part is moved off the edge.

### Room around a part while its group is built

- Assembly: a group built beside the board is improved a second time with free space on every side when a part is still too far from its pin. The first pass packs into a slot sized by area, so an IC could end against the slot's edge with no room for a decoupling capacitor at the pins on that side. The better of the two results is kept.

### Connectors that share a board edge

- Assembly: parts anchored to a board edge without a position no longer end on top of each other, a mounting hole or a locked part. The anchor step moves each one along its edge to the nearest free place, and says so in its note when the edge has none.

### Faster routing under zone walls

- Routing with `--zones wall`: a walled connection whose search with its walls closed ended on the per-search cap is no longer searched that way again in the same call; its later searches during negotiation and the large-neighbourhood search go straight to the search with its walls as prices. The passes that route each net clear of the others (after negotiation, and in the large-neighbourhood search) still try the walled search first.
- Routing with `--zones wall` and a yield order: negotiation stops when it is stuck. Once the price of a shared cell has reached its cap, six iterations at that price in which the overused cells do not go down and no net gives way end it, and the pass after negotiation settles the cells still shared. Only iterations at the capped price count, and the stop waits while a walled net that may give way is close to giving way.
- On a large mixed-signal test board the two changes together cut the search work by about a third and the routing time by about half, with the same routed count and crossing findings.
- Routes without zones are unchanged.

### Placement variants, colour map and outline speed

- Placement variants: the daemon makes a set of candidate placements for the board or one subcircuit (several strategies and seeds, ranked by lint, with a coarse routing preview for each and a full one for the top few). A person can run, compare and pick them in the window as a single undoable, HARD-gated step; agents may run them with `run_placer` `variants` and read them with `get_assembly` kind `variants`, but never apply one.
- Window: a Variants tab (Korean: 배치 후보) lists candidates in a sortable table, shows two side by side with ghost tracks, heat tiles, open links and differences, and previews and picks one. A refused pick shows its reason (would raise HARD, locked, held, stale); there is no apply-anyway.
- Placement colour map: for one part, the change of the lint key if its origin moved to each point of a grid around it (blue better, orange worse, HARD rises marked), predicted from the rules' deltas and the best cells checked by a full evaluation. Read only; copper-dependent rules are listed as not re-priced. New contract `copperlint/placement-map@0` with a schema and an example.
- Window and hand tab: "Where can it go?" (key M) draws the map around the picked part; a click on a cell places the part there as a drag would, and Esc hides the map. The layer fades and offers Refresh when the board changes.
- Daemon and MCP: the map is served at POST /s/{sid}/placement-map; agents get a read-only `get_placement_map` tool in the placer profile, with one character per grid cell and the best cells listed. A call prices the 600 nearest cells and the last answer is reused until the board changes. Locked parts have no map.
- The session log route no longer returns a person's moves or correction answers to a caller that only holds the daemon token; the window still sees them.
- Faster board-outline distance in the connector-region and fence checks.
- Docs: new pages for variants and the colour map.

### Placer pull, route hashes and fanout nets

- Assembly: a layout copy that is already staged no longer holds its ancestors back in the walk.
- Routing: a plane net left open because it has no zone now reports one unrouted row per connection, not per pad. On a plane made of your own zone, a fanout via stays inside that net's zone when it has one zone on the layer.
- PROX-GROUP now gives the placer a below-limit gradient, so `max_spread_ratio` of a group (default 8, planner groups 2.5, per-group limits) pulls its members together even while the group is inside the limit; a smaller ratio pulls harder. Lint reports are unchanged.
- Route results record the hashes of the project rules and the fab profile, and the KiCad version of a refill, so two runs that differ in those inputs no longer look identical; a committed route golden guards the body on every OS.
- A four-layer example intent file is added.

### Variant copies, stage memo and four-layer planes

- Assembly: a copied cluster layout turns and mirrors as one rigid body, and a parent group waits for a waiting child group before it is placed.
- Replacing a block that has children keeps the root body consistent, and restaging a first-run cluster no longer freezes the floor.
- Stage results can be remembered, and the floor order, rotations, nearest site and region choices are hooks a strategy can set.
- Routing preview for placement variants: a coarse route score, a congestion tile grid and an optional full route of a scratch copy. It is shown only and never applied to the board.
- Four-layer boards: `copperlint route` routes ground and power on the inner planes. Each SMD pad of a plane net gets a short stub and a via through the plane. The route result lists the planes and the fanout via counts, and intent routing entries accept `planes` and `fanout_max_mm`. Two-layer results are unchanged.
- The router bench has a `synthetic4` set of generated four-layer boards.

### Placement variants, inner planes and routing

- Placement variants: the planner can run several candidate layouts, rank them and keep the chosen ones in a variants file (new schema, with an example).
- Variant pictures show ghost routing tracks, congestion tiles, the ratsnest and open or moved marks.
- Inner ground and power planes: the router pours a plane on its inner layer from the intent, from board zones or from the default stack, and adds per-pad fanout vias on plane nets, checked by the exact clearance test.
- The router searches a wider window, runs rip-up rounds and joins starved thermal pads; it drops a via that cannot reach a pad.
- Wider pin access rings and more escape points for the router.
- The routing guide page is translated into French, German and Italian, and the Korean routing page is new.
- The router bench can convert a 2-layer board to 4 layers.
- Part-AD is priced last in the polish pass and is skipped when an exact lower bound already rules the candidate out, so the pass is faster.
- HPWL and PLACE-SPREAD are at version 3: outline allowances are matched by the exact part key, which changes their numbers on three test boards.
- Assembly: a cluster can be placed again, and a layout can be copied from another cluster.
- Capture answers: an Undo button on answered rows, and an undo that only removes the entries one answer wrote.
- A retried undo finishes when the log says undone but the entry is still in the file; each waiver gets its own entry id.
- The person's name is checked for later answers, and one answer lock per session is shared with undo and agent proposals.
- The assembler system text names the anchor, compact and refine steps.

### Person controls guide, snapshots and the floor step

- New guide page on the person's controls in the human loop, in English, Korean, Italian, French and German.
- PNG snapshot rendering waits for the browser when an Edge instance is already running, instead of failing.
- The Korean AI chat page has a stable anchor for its decision-model step.
- Proposing intent through the agent tool is refused while a step is open.
- A repeated click on a special-case answer no longer writes the entry twice.
- The floor step of the assembler looks for the nearest legal site, which gives a smaller group spread on the 100-part board.

### Log reasons, ghost clicks and guide links

- The Log tab captures a one-click reason for a decision: the rule is wrong here, a special case, or later.
- Clicking a floor ghost outline in the Assembly picture no longer fails with a 400 error.
- The headless window test harness covers the ask-a-person checkbox, the ghost outlines and region drag.
- Fixed broken section links in the translated AI chat guide pages.

### Assembly picture, Hand tab and chat fixes

- The Assembly picture shows the floor's ghost outlines and lets you drag a region, and an ask-a-person checkbox sits beside them.
- The Hand tab keeps keyboard focus after a redraw.
- An intent file edited outside the app is read after the current step closes; the gate does not change in the middle of a step.
- The chat assembler answers for the anchor, compact and refine steps.
- An off-board part with an allowed outline no longer counts as off board in wire length and spread.
- New guide page "Placing a group by hand", in English, German, French, Italian and Korean.

### The window: place a group by hand

- The Hand placement tab now edits. Drag parts (snapped to a grid of 0.05 to 1 mm, Alt turns snapping off), nudge
  them with the arrow keys, turn them with R, set an angle, align, spread, or put them in a row or column, and drag
  parts in from the "off the board" list. Everything stays in a draft: Undo and Redo work, the draft survives a reload,
  and nothing reaches the board until Apply, which is one undo step in KiCad behind the usual HARD gate.
- Suggest, Tidy and Stage beside the board show their result as ghost outlines with the score change; click a ghost
  to take it into the draft. If the board changed meanwhile, the window lists the parts that moved and asks whether to
  keep yours or take the board's.
- Done asks about HARD findings before it marks a group placed; Edit in KiCad selects the group there; a group can be
  taken over from the AI, reopened, or handed back.
- The Hand tab no longer says "no assembly plan yet" while the plan is still being read.

### Assembly and plan tabs: a placement column and a whole-run switch

- The Assembly and Plan tabs show a placement column for each group, and a switch that runs the whole placement in one go instead of step by step.

### Hand placement browser harness

- A browser harness drives the Hand placement tab end to end. It is test-only and ships no user-facing change.

### Faster polish pass and stand-in boxes

- The polish pass after placement is faster. Parts without a courtyard get a stand-in box, and HARD-OVERLAP and HARD-KEEPOUT (version 2) check against it; one new finding shows up on a test board.

### The window: decide before it changes

- The placer, an assembly step and a finding's fix show a preview first (the parts that move, drawn on the board, the
  HARD count and soft cost before and after, any HARD finding the step would add). Nothing moves until Apply, which
  is one undo step in KiCad behind the usual HARD gate, and is refused when the board changed after the preview.
- A finding's detail offers Preview this fix, Waive (SOFT findings only: the limit becomes the measured value,
  rounded outward, with your reason) and Allow by specification (HARD findings of the rules that take an allowance:
  a basis, a source or note, the effect on the HARD count, then a second confirmation).
- Right-click a part for its menu: keep it near here, on this side, at this rotation, or next to another part. Each
  is written to the plan approved under your name.

### Placement, lint and docs

- Compaction undoes a move that raises the routed HARD magnitude, so a pulled-in part never leaves the board worse.
- The HARD allowances for KiCad's keepout items without an area now match only when the rule area is named in the
  DRC item descriptions. Items without an area stay HARD.
- The placer's full-board candidate search is bounded by a work cap, and the reasons it gives for an unplaceable
  part are accurate.
- Assembly tests use a frozen clock, so their results no longer depend on when they run.
- The guides for the compact step, `place.floor_order: connected` and the routing prices are in all five languages
  (English, German, French, Italian and Korean).
- New `bench/from_schematic` script: builds a board from a schematic for benchmarking.

### Desktop and window

- The desktop app no longer shows its window through a background program started by another copy of the app
  or before the app was last built or installed (same version, older files): it offers to stop it and start its own.
- New: the copperlint window can show Korean. Choose the language in Settings (`window.language`: auto, en, ko);
  the default follows the system language. Texts from the daemon, such as rule messages, stay English.
- New: the desktop app's menu, dialogs, window titles, splash page and installer are available in Korean. The
  language follows the window's language setting (`auto` uses the Windows display language).
- New: the board picture in the copperlint window is an interactive board view. The wheel zooms at the pointer, drag
  pans, buttons and the keys + - 0 and arrows zoom, fit and move. Parts show their reference, value where there is room
  and a tint by kind; hovering one shows its details and findings. Every part with a finding is marked by its worst
  tier (switch it off with "Mark findings"), clicking one selects its finding in the list, and the selected finding
  is drawn with what its rule measured (gap, overlap or limit ring) next to a panel with the numbers. A legend says
  what the picture and its colours mean.

### Placement

- New: "Clear the board" (Flow tab, Start fresh block). A person presses it in the window and confirms; it moves every
  part that is not locked into a grid beside the board outline, plus the held parts the person releases in the same
  dialog (asked every time), and turns on ignoring the current placement. It is one transaction: one undo step in KiCad,
  a change to the copy on an offline session, refused on a report session; the board file is never written. It is the
  only change that keeps a rise of the HARD count (HARD-OUTLINE rises while the parts are off the board, which the
  answer says is expected); every other change is still rolled back when HARD rises. The exemption is logged with who,
  when, HARD before and after, and the parts moved. Window login only: no agent, MCP tool or command can start it.

- New: a per-board switch, "Ignore the current placement" (Flow tab, Start fresh), for a board that is partly
  placed. While it is on (`project.found_placement: ignore` in the design intent file), the positions found on the
  board carry no intent: the flow shows the place stage as a fresh start (the placer from scratch) and refine waits
  for it, `run_placer` without a mode starts from scratch, the assembly stages every part that is not locked or held
  anew (a plan written as trusted is read as untrusted, and its file and plan hash stay as they are; new plans are
  written untrusted), and coding agents are told the positions carry no intent. The switch moves nothing by itself and
  the lint report judges the same findings. Only a person sets it, in the window; an agent sees it read-only. Turning
  it on asks which held parts to release (select all or none); released parts become like any other unlocked part,
  kept holds stay where they are. Locked parts never move.
- New: hand placement works through the daemon and the MCP tools as well as the window. A hand apply that finds KiCad busy returns `kicad_busy` at once instead of queueing.
- New: a hand placement pane in the window, read-only for now. The board picture can leave out a group.
- New: a person can ask a placement run to stop at a group's floor step. The stop changes nothing about the group
  itself; the planner may still edit or replace it.

- `copperlint place` is several times faster on boards with analog and digital partitions (PART-AD), with the
  same results, and prints the stage and candidate count to stderr every 10 seconds (`--progress-every`).
- A part held only by plane nets now starts beside its IC instead of at the board centre.
- New compaction step after the placer: placed parts are pulled closer together, and fixed parts stay where they are.
- New opt-in floor order `place.floor_order: connected` (design intent) puts the next part group by the pins it shares.
  The default `plan` is unchanged.
- On a board with no copper yet, the placer prices routing rules, so its choices reflect the routing cost.

### Layout patterns

- New: the design intent has a `layout_patterns` section for channel arrays, mirrored pairs, daisy chains, signal
  flow, resistor banks, connector rails, rows, grid tidying, block rooms and test points. Only approved entries count.
- New rules, all SOFT: SYM-CHANNEL, PAT-GRID, PAT-BLOCK, PAT-ORDER, CHAIN-HOP, BANK-CROSS, EDGE-PITCH, FLOW,
  ROW-ALIGN, GRID-SNAP and TESTPOINT.
- New action `apply_pattern` moves the parts of one entry in one undoable step, with a dry run first. Locked, held and
  anchored parts stay, and no part changes board side.
- `run_placer` and `copperlint place` take `patterns: rigid|off` (`--patterns`). By default an approved array or mirror
  whose channels already agree moves as one body.
- The planner agent can draft arrays, mirrors, chains, banks and connector rails from the netlist and the sheets.
- KiCad's Repeat Layout is not used, and no copper is copied.
- See the [layout patterns guide](docs/site/guide/patterns.md).

### Lint

- New rule ISLAND: pour copper with no pad of its net in its piece (dead), and large pour pieces tied to their net
  by fewer than two pads, vias or tracks (weak). Zones without a net are skipped, and hatched or unfilled zones are
  reported as unknown until they are refilled in KiCad.
- New rule PLANE-FRAG: a ground plane split into several pieces on one layer, and long runs of other nets' tracks
  inside a ground plane on its own layer. Fix by joining the pieces or moving the track to a signal layer.
- New rule GND-POLICY: the ground plane follows the ground policy declared for a partition. With
  `split_at_boundary`, ground copper may cross the partition boundary only under the boundary parts; with
  `solid_partitioned`, the plane under the partition must be one piece with the plane around it and must not
  have a long slot along the boundary. Planes that are hatched or not filled are reported as unknown: refill
  the zones in KiCad first. The rule needs an approved partition with a region or components.
- New rule STITCH: ground pours on two copper layers that overlap but are not joined by enough vias. It checks that no
  point of the overlap lies farther from a joining via or through-hole pin than a square grid of `pitch_mm` (default
  10 mm) would leave, and reports the farthest point and the area beyond. A hatched or unfilled pour is reported as
  unknown, not as clean.
- New rule EMC-EDGE-STITCH: a via fence along the board edge where ground pours on two layers reach it. It only runs
  when you give the board `max_freq_mhz` (the pitch is then one twentieth of the wavelength on FR-4) or `pitch_mm`;
  without either it says it is not applicable.
- New rule PROX-PLANE-HOME: a part connected only to power and ground planes (an LED with its resistor, a pull
  resistor, a test point) more than 10 mm from an IC pin on one of its nets.
- New rule PLACE-SPREAD: the hull of the free parts is more than twice the area of their courtyards.
- New rule ROUTE-OPEN: nets whose pads are not all joined by copper, with the nearest open pad pair. Boards with
  no copper are not judged, and nets with an unfilled zone are reported as unknown until they are refilled.
- New rule ROUTE-VIA: signal nets that use more than 2 vias per routed connection. Plane nets and stitching vias
  are not counted.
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

### Ground pours

- New command `copperlint pour BOARD -o COPY --net GND`: writes a ground pour into a separate copy of the
  board. It adds one copper zone per layer over the whole board, refills it with kicad-cli, and places
  stitching vias on a grid (`--stitch-pitch-mm`, default 10) wherever both layers have ground fill with room
  to spare. Your board file is never written, and your own zones are never changed.
- `--edge-fence --max-freq-mhz F` also places a row of vias along the board edge, spaced a twentieth of the
  wavelength at that frequency.
- When an approved partition asks for `split_at_boundary`, the pour is split along the partition's edge with
  copper-pour keepouts. The split stays open under the boundary parts (an ADC, an isolator). With two ground
  nets in an approved `ground_domains` entry, name both with `--net`. The partition's own ground net then
  gets its own zone over the partition. `--policy solid` or `--policy split` overrides the choice.
- A layer that already has one of your zones at priority 0 is not poured, because KiCad needs different
  priorities for zones that overlap. The result says which layer was skipped and why.
- Every zone, keepout and via the command adds is listed in the result file (`<copy>.pour.json`), along with
  the ground-plane lint before and after and the KiCad DRC change. `--replace` removes what an earlier run
  added before pouring again, and leaves everything else alone. Run again with the same options and the copy
  comes out byte for byte the same.
- Without kicad-cli, or with `--no-refill`, the zones are written unfilled, no vias are placed, and the result
  says so.
- New command `copperlint refill BOARD -o COPY`: a copy of the board with every zone refilled by kicad-cli.
- `copperlint wire ... --refill` refills the zones of the wired copy. The result's note then names the
  kicad-cli version that did it.

### Routing

- `copperlint route BOARD -o COPY`: routes a board into a separate copy. Nets are joined with tracks and vias,
  ground nets are poured, and every pad of a poured net gets a join (thermal relief by default, solid for
  exposed pads or an approved entry), written as design rules next to the copy. With `kicad-cli` the zones of
  the copy are refilled; `--verify-drc` and `--lint` compare the copy with the input. The result file is
  `copperlint/route@0`.
- Design intent has a `routing` section: nets in scope, method, layers, width, pad joins.
- `copperlint route` keeps tracks and vias out of solder mask openings and honours pad mask margins.
- Pads a refilled pour does not reach are joined with tracks.

### AI chat

- Decision models for assembly steps: the new services *OpenRouter decision model* and *Other decision model
  server* let the Assembler role use a model that returns probabilities over the step's options instead of
  text, such as Perplexity's pplx-decider (`POST /decisions` in OpenRouter's shape). Each step is one request; a
  new setting *Lowest confidence* leaves a step to copperlint's default policy when the model is less sure
  (`policy:unsure` in the step log). *Load models* lists the decision models OpenRouter offers. A decision model
  can be the model of the `assemble` stage only; other roles refuse it. The evaluation harness takes
  `--provider decisions` and `--min-confidence`.
- NVIDIA's API (build.nvidia.com): the new service *NVIDIA API* (OpenAI-compatible,
  `https://integrate.api.nvidia.com/v1`, `NVIDIA_API_KEY`) for chat models, and *NVIDIA API decision model* for
  the assembler with `perplexity-ai/pplx-decider-v1.3`. The chat sends `max_tokens` to NVIDIA, whose default
  reply limit is 1024 tokens.
- `scripts/decider_server.py`: a small server for a decision model on your own GPU machine. It wraps the
  model's `pplx_decider` package, answers `POST /decisions` and `GET /models` in the shape the chat sends,
  and can require a bearer key. It runs on that machine and imports nothing from copperlint.
- A model per flow stage: *Model per flow stage* in the chat setup gives each flow stage its own service and
  model, for example a large model for the plan and a small one on another machine for assembly steps. Flow and
  Ask chats follow the board's current stage; Planner, Placer and Assembler chats use the stages of their role.
  Every switch is announced with the endpoint board data now goes to, and *What was sent* records the stage and
  model of each request. The table is saved by the daemon (`chat.stage_models` in `settings.json`) without any
  API key text.

### Documentation

- The Korean site shows the rule summaries in the rule reference, the schema descriptions and the demo page in
  Korean. Each rule page itself stays in English.

### Fixes

- The Plan tab is fixed: its docs link to the schematic, per-group hand placement and the window preview, waive, allow
  and part menu work in it.
- Settings and Keys in the copperlint window opened nothing and left the window unclickable until Esc. They open
  again.

## 0.2.0

### Desktop app (Windows)

- New: copperlint desktop shows the copperlint window in its own frame instead of a browser tab. It brings its own
  copy of copperlint, so it needs no Python. It installs for your account only.
- You choose who runs the background program (the daemon): the desktop app or the KiCad plugin. With the desktop
  app, the KiCad buttons hand over to it. The app asks before acting on a daemon that does not match your choice or
  its version.
- New **copperlint: status** button in KiCad: see the daemon, switch who runs it, or stop an idle one.
- The app checks GitHub for a newer release and installs nothing without asking. It installs only updates
  signed with the project's update key.
- Closing the window while an update installs no longer ends it half way: the app says the update continues and
  closes by itself when it is done or stopped. The "background program has stopped" message no longer appears
  during an update.
- An update put off to the next start is offered for installing at that start even when the background program is
  already running. A busy one is not stopped.
- Updating, installing over or uninstalling the app can close the MCP connections of AI coding tools itself, after
  saying what it will close and getting your yes. The tool then has to reconnect. A silent run closes nothing.
- When the running daemon does not match your choice, the message names versions only where they differ.
- With no board open, the window says so instead of showing a broken picture.
- The installer is not code-signed, so Windows SmartScreen warns before running it.
- See the [desktop app guide](docs/site/guide/desktop-app.md). The app does not add the KiCad buttons; install the
  plugin for those.

### Also in this release

- Fixed: copies installed from the wheel (pip, uv, the KiCad plugin), including 0.1.1, lacked the fab profiles and
  file schemas, so `--fab <name>` found nothing and checking an intent file failed.
- Staged assembly for large boards, with an assembly tab in the window and a chat assistant that works on the board.
- A guided path from a finished schematic to a placed board; every flow stage can be done from the window.
