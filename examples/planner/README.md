# Worked example: a planner session

A planner agent plans the 5 V regulator of the committed board `fixtures/boards/n0183to2k` (BSD-2-Clause, see
`fixtures/LICENSES.md`). The calls and answers below come from running the real MCP tools by
[`replay.py`](replay.py); long lists are cut with `...`. Rerun it with

```bash
uv run python examples/planner/replay.py OUT_DIR
```

It uses a temporary copy of the board and a temporary datasheet store, so your files are not touched.
A test checks that the run still produces [`design_intent.proposed.yaml`](design_intent.proposed.yaml).

**About the datasheet.** [`ldl1117-layout-note.html`](ldl1117-layout-note.html) is a short text written for this
example. It is not a vendor document and its numbers are not data for the real part. It only shows how a
citation works. This board has no ADC or DAC; for converter boards see the checklist in the skill
(`skills/copperlint-planner/references/mixed-signal-checklist.md`).

## 1. Open the board and read what is there

```text
open_session {mode: "offline", board_path: ".../n0183to2k.kicad_pcb"}
  -> session s1, 41 footprints, hard 0, soft_cost 38.49, never writes the board

get_planner_context {session: "s1", kind: "parts"}
  -> items: LDL1117S50 (U4) missing, mic5504-3.3 (U3) missing,
            PIC18F27Q84_ISS (U1) missing, TLE9250VSJXUMA1 (U2) missing
     fetch: {allowed: false, reason: "fetching is disabled ... register a local file with
             `copperlint documents add FILE --mpn PART`"}
```

The agent picks U4 (the regulator) as the first critical part and asks the person for its datasheet. The person runs

```bash
copperlint documents add ldl1117-layout-note.html --mpn LDL1117S50
```

and the agent reads the parts again: `LDL1117S50 ... status: "have", docs: ["sha256:bfe4f521...6895d"]`.

## 2. Read the guidance and the proposer drafts

```text
get_planner_context {session: "s1", kind: "document", doc: "sha256:bfe4f521...6895d", find: "output capacitor"}
  -> items: {page: 1, snippet: "Place the output capacitor within 2 mm of the OUT pin, with its ground
             return on the same side of the"}

get_planner_context {session: "s1", kind: "suggestions"}
  -> 12 drafts, among them anchors/ANCHOR_J1, anchors/ANCHOR_J4, anchors/ANCHOR_J5 ("J4 position taken from
     the board"), net_classes/NC_PWR__5V ("most-used routed width 0.6 mm over 18 segments ...") ...

get_planner_context {session: "s1", kind: "kinds", refs: ["PROX-DECAP", "CON-DIST"]}
  -> PROX-DECAP max_distance_mm: default 5.0 mm, on: net | pair | part | pin, stricter: lower
     CON-DIST: fields a, b, max_mm, measure, min_mm
```

## 3. Propose

The agent groups the regulator with its two capacitors, accepts the three connector anchors, and sets a
per-pin limit that tightens the 5 mm default to the 2 mm of the note, citing the sentence.

```text
propose_intent {session: "s1", dry_run: true,
  entries: [
    {section: "groups", entry: {id: "LDO_5V", components: ["U4", "C8", "C9"], lead: "U4",
       provenance: {evidence: "the regulator and its two capacitors belong together"}}},
    {section: "limits", entry: {id: "U4_OUT_DECAP", rule: "PROX-DECAP", param: "max_distance_mm",
       value: 2.0, on: {pin: "U4.2"},
       citations: [{doc: "sha256:bfe4f521...6895d", page: 1,
                    quote: "Place the output capacitor within 2 mm of the OUT pin"}]}}],
  accept: ["anchors/ANCHOR_J1", "anchors/ANCHOR_J4", "anchors/ANCHOR_J5"]}
  -> written: false; results: groups/LDO_5V proposed; limits/U4_OUT_DECAP proposed
     (checks: quote found on page 1, direction match, value match); three anchors proposed
```

The same call without `dry_run` writes the file (`written: true`), and a last read checks the citations:

```text
get_planner_context {session: "s1", kind: "verify"}
  -> items: {entry: "limits/U4_OUT_DECAP", ok: true, status: "proposed",
             checks: [{status: "found", page: 1, direction: "match", value: "match"}]}
```

The result is [`design_intent.proposed.yaml`](design_intent.proposed.yaml). Every entry is `status: proposed`;
`provenance` says it came from the planner, and the limit carries a `bound` fingerprint of the part it names,
so it goes stale if the part changes. The board file is unchanged.

## 4. Hand over, and the approval

The agent ends with a short message, in this shape:

> Proposed 5 entries in `copperlint/design_intent.yaml`. Approve first: `limits/U4_OUT_DECAP` (the only value
> that differs from the defaults: 2 mm instead of 5 mm, quoted from the layout note, page 1), then
> `groups/LDO_5V`. The three anchors are read from the board; check that the edges are the ones you mean.
> Missing: datasheets for U1, U2, U3 (no limits proposed for them; the rule defaults stay).

The person reviews and approves. Only a person runs this:

```bash
copperlint intent check   --intent copperlint/design_intent.yaml --board n0183to2k.kicad_pcb
copperlint intent approve --intent copperlint/design_intent.yaml --board n0183to2k.kicad_pcb \
    --by "Your Name" limits/U4_OUT_DECAP groups/LDO_5V
```

```text
approved groups/LDO_5V by Your Name
approved limits/U4_OUT_DECAP by Your Name
```

Linting before and after shows the effect: overrides `applied` goes from 0 to 1 and the report lists the
limit with its citation. The finding count does not change here (PROX-DECAP checked 5 pairs and none fires
at 2 mm; the placement already satisfies the tighter limit), which is a fair result: the planner states what
the part needs, the lint says whether the board has it. The anchors stay proposed until the person approves
them too; the placer then works from the approved entries.
