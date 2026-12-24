# Placement variants

One run gives one placement. When you want to choose, copperlint can make several candidates for the whole board or for
one group of parts (a subcircuit), rank them, and show them side by side. You compare and you pick. Nothing moves
until you press **Apply**.

Candidates and the colour map are previews. They are drawn on copies and as ghosts on the board picture. Only a person
applies a candidate, in the window. An agent can start a set and read it, but it has no way to pick.

## Make a set

Open the **Variants** tab. At the top, write the **Scope** (`board`, or the id of a group) and the number of
**Candidates** (2 to 8, the most you ask for; copperlint tries up to three times as many runs and drops runs that end with the same moves, so a set can have fewer rows than you asked for), then press **Run candidates**. The board does not change while they are made. An agent can ask
for the same with `run_placer` and its `variants` argument and read the result with `get_assembly` (`kind: variants`);
the set then shows up in this tab.

The same inputs give the same candidates, so a set can be made again with the same result.

A set is kept in a `variants` folder beside the design intent (next to `assembly.yaml`), so the set and the record of
a pick are still there after the daemon restarts. A new set of the same scope replaces the older one. The copies a
full route makes stay in a temporary folder.

For the whole board, each candidate takes every group off the board and places them all again, then tidies the loose
parts. A group whose parts are held by tracks is not placed again, and the set lists it as kept; its parts that no
track holds can still move a little when the loose parts are tidied. The set also
carries the board as it is now, as a reference to compare with; it is not a candidate and cannot be picked.

For a group inside another group, copperlint makes one run: such a group is placed again where it stands, and no
strategy changes that, so the set has one candidate and the tab says so.

A set that cannot be made says why at once, and no candidate is made:

- there is no assembly plan (propose and approve one first);
- tracks hold every part a run could move, or a part of every placed group (remove those tracks in KiCad);
- nothing on the board was placed by Assemble yet (run Assemble first).

If a set or a full route fails after it started, the tab says why above the table.

## Read the table

Each row is one candidate: **Rank**, **Name**, **Strategy**, HARD, SOFT, **Moved** (parts), **Open (coarse)** and, for
candidates that were routed, **Routed** (completion), **Vias** and **Open**. When a set is made, copperlint by default routes the best two candidates on a copy and ranks those again by the result. The others show only the coarse count until you press **Route fully (R)**. Click a column to sort by it.
The first row, in italics, is the reference: the board as it is now, scored the same way. It is the default run each
candidate is compared against; it has no rank and cannot be picked. Above the table the tab lists which groups were
kept fixed (not placed again, with the reason); every other group of the scope was varied.

The rank puts fewer HARD findings first, then the size of them, then the coarse count of open links, then SOFT. The
coarse count is an estimate. A candidate that was routed on a copy is ranked again among the routed ones by the lint
of that copy. Other columns, such as spread, are only for reading. A candidate that did not finish says **failed**, shows no numbers (it sorts after the others) and says under its picture why it did not finish. One that hit its time limit (capped) shows a rank number but ranks after all finished ones. You cannot pick either of them (the window says "This candidate did not finish, so it cannot be picked"), and you cannot route either fully.

## Compare two

Two pictures, **A** and **B**, sit side by side. They are static pictures: there is no zoom or panning. Select a row for A and press
**Space** to put another row in B. **X** swaps them. Under each picture are its numbers: routed completion, vias and
open links, or "Coarse only".

Toggles for the pictures:

- **Ghost tracks (T)**: the tracks of a routed copy, drawn faintly.
- **Heat tiles (C)**: where wiring would be crowded.
- **Open links (N)**: the links that are still unrouted. After a full route these are the links the routed copy left
  open; before one, every link of the candidate is drawn as an airwire.
- **Differences (D)**: the parts that moved compared with the board.

**Route fully (R)** routes the chosen candidate on a copy so that its picture shows real tracks. Routing is only a
preview: the tracks are never applied to your board, and the copy is not kept beside it. The copy is made from the
board as it is now in your session, so unsaved moves and tracks count. It routes with the net classes and via rules of
the KiCad project file beside your board (`.kicad_pro`), as `copperlint route` does. When a set could not route a
candidate on a copy, its picture says why (for example, KiCad was busy).

If the router closed a connection although a HARD rule breaks, a warning under the picture says so and lists the
first five of them. The route document of a candidate also lists, under `needs_sim`, the coupled runs that
`MS-DIG-AWAY`, `MS-CLK-ADC` and `NOISE-3W` pass but do not judge (the same items as the route result file; the first
50, with the rest counted in `needs_sim_more`). Check them in a circuit simulation. The window shows the count under the picture, with the first few of
them.

## Keys

Up and Down, or J and K, select a row. 1 to 9 jump to a row. Space sets B, X swaps, T, C, N and D are the toggles above,
R routes fully, Enter previews, Esc discards the preview. The keys work while the panel has focus, and every key has a
button.

## Preview, then Apply

**Enter** (or the **Preview** button) asks the daemon what the pick would do and shows the HARD count before and after, and a warning if it would raise it. Enter again moves focus to **Apply**; a key never applies by itself. Then:

- **Apply** puts every move on the board as one step. In KiCad, **Ctrl+Z** takes the whole step back. It works
  only on the board that the candidate was made for. A pick can also report "waiting for KiCad" (nothing is final until
  KiCad answers) or "rolled back by the check" (nothing changed). A successful pick also records the groups' new
  positions in the assembly plan.
- **Discard** drops the preview.

copperlint refuses the pick, and changes nothing, when:

- it would raise the HARD count, or the commit check would roll it back;
- one of its parts is locked, held or in a hand group, because a pick is all or nothing;
- the board or the plan changed since the set was made (the rows are greyed and the tab says to run it again).

Offline, a pick goes to the separate copy and never to your board file.

## Related

- [The Plan tab](plan-tab.md) and [staged assembly](assembly.md), where groups are staged and placed.
- [Placing a group by hand](hand.md), including the colour map **Where can it go?**.
- [Where a person steps in](human-loop.md) for the other previews and the Apply rule.
- [Daemon and MCP](daemon-mcp.md) for the agent side.
