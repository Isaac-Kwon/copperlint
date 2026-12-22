# Placing a group by hand

By default the [staged assembly](assembly.md) places every group: the assembler chat or the default policy does the
work. For a group you want to arrange yourself, such as a tricky reference or a front end, you can say that a person
places it. The run then leaves those parts alone and waits for you only where it needs your result.

## Who places a group

Every group of the [plan](plan-tab.md) has a **placement** with three values. A group with no value of its own
inherits the one of the group above it; with no value anywhere, the AI places it, as before.

| Value | Meaning |
| --- | --- |
| AI | the run places the group, as it always did |
| person | you arrange the parts and put the group on the board; when you press Done the parts are held, so no agent, policy or placer moves them |
| person, inside | you arrange the parts inside the group; the run may then move and rotate the group as one rigid body when it fits the group onto the board, and the shape you made is kept |

The value is set in three places, all of them plan edits (a reviewed plan loses its review, as with any edit):

- the **Placement** column of the tree in the Assembly tab, the Plan tab and the Hand placement tab;
- the **whole-run switch** in the Assembly tab: *AI places all* (the default), *I place all*, or *Per group*, which
  leaves each group to its own column value;
- **Take over** in the group view of an AI group, which switches it to *person* and opens it. What the AI placed is
  your starting point.

You may set any value. An agent may propose AI to person only as a proposal in the plan review list, and never
takes a group back from you.

## Where the editor is

The editor is a pane beside the plan tree. It shows one group at a time. There are two ways to see it:

- **Hand placement tab**: the same tree with the pane always on. The groups to place by hand come first, and the tree
  has no grouping edits (those stay in the Plan tab). The tab shows a count and says which group the run is waiting for.
- **Plan tab**: tick **Placement** in the toolbar to turn the pane on beside the tree. The parts pool on the right
  moves behind a switch, so you can go back to it. The choice is remembered by the window.

Both need a board session, live from KiCad or offline. Offline, everything you apply goes to the session's copy of the
board, never to your own file.

The tree has extra columns: **Placement**, **Placed** (placed of total), **HARD** (findings in the group) and
**Hand** (to do, in progress, done). Click a group row, or press Enter on it, to open it. Click a part row to pick the
part in the pane. Any group can be opened, also an AI one, but it is read only until you take it over.

## The group view

The picture zooms to the group's region. Its parts are in full colour and every other part is dimmed and read only.
You see the outline, the keepouts, the group's slot and the faint boxes of other groups. Thin lines join the pads of
a net inside the group, and one arrow per net leaves towards the nearest pad outside the group, labelled with that
part. Power and ground nets are marked on the pad, not drawn as lines. Findings that touch the group's parts are drawn
as in the rest of the window. Parts that are not on the board yet wait in a **parts bin** under the picture; drag them
onto the picture.

The side panel shows the group's score (HARD and SOFT, by rule), how it changed since you opened the group, the
findings (click one to highlight it), the picked part (reference, value, rotation, side, nets, held, locked) and the
note and plan-check warnings of the group. Only quantities of the lint are shown.

## Editing, draft and Apply

- Drag to move; the grid is set in the bar (Alt turns snapping off).
- R and Shift+R turn the picked parts by 90 degrees, and the Rotation field takes any angle.
- The arrow keys nudge by one grid step, Shift by ten.
- Box-select, or Shift+click to add parts; align left, right, top, bottom or to the centres, spread evenly, and the
  Row and Column tools.
- Flip a part to the other side in KiCad; the window explains this when you press F.

Edits are held as a **draft**. The picture shows the draft at once, and a quiet preview after each gesture shows the
new score and findings without touching the board. The draft bar counts the changes ("N changes not applied") and
has **Preview**, **Apply**, **Undo**, **Redo** and **Discard** (Ctrl+Enter applies).

**Apply** sends the whole draft as one change: one undo entry in KiCad when live, one write to the copy when offline.
The rule of every board change holds: if the number of HARD findings would rise, nothing is applied and the bar says
which findings rose. Since the draft is applied as a whole, parts crossing each other on the way do not matter.

Three more guards: only parts of the open group move; a part locked in KiCad never moves; and if the board changed
meanwhile (an edit in KiCad, a run step), Apply is refused as stale. The window then reloads the board and offers the
draft again as positions on the new board, listing the changes whose parts moved. Parts you moved become held, as
when you move them in KiCad. With a draft waiting, opening another group or leaving the tab asks whether to apply,
discard or stay.

## Where can it go?

Pick exactly one part in the group view and press **Where can it go?**. The grid around the part is coloured by how the
lint score would change if the part stood there. It is read only: nothing moves, and the map is not a pick. Click a
cell to take the part there in your draft, and Apply checks it as usual.

- Cool colours (blue) are better than where the part is now, warm colours (orange) are worse. An unfilled cell means no
  change. The legend shows the scale and the SOFT change at the ends.
- **Verified** cells (solid, with an outline) were scored with the full lint. **Predicted** cells (faint) are quick
  estimates. The tooltip says which one a cell is, with the HARD and SOFT change.
- A **hatched** cell would raise HARD, so Hand would refuse it. A small check mark means it would lower HARD.
- **Copper not re-priced** lists rules that read tracks. Copper does not move with the part, so the map leaves those
  rules out instead of guessing.
- If the board or the draft changes, the map fades and says so. **Refresh** makes it again; it never reruns by itself.

## Help from copperlint

Both buttons work on request only, with no AI call, and put their result in the draft, not on the board.

- **Suggest** runs the placer on this group alone and shows the result as ghost outlines with the score difference.
  Use all of it, or click ghosts to take them one by one.
- **Tidy** removes overlaps among the group's parts with the smallest moves.
- **Stage beside the board** lays the group's parts out beside the outline as a starting point.

They leave locked parts alone, and your held parts too, unless you tick **May move my held parts**.

## Editing in KiCad instead

**Edit in KiCad** selects the group's footprints in KiCad and zooms to them. The pane keeps showing the group and
redraws on every refresh, so you see the score while you move parts there. Moves in KiCad are your own and are not
checked by the HARD rule; the parts become held. **Show the slot in KiCad** draws the group's slot on the overlay
layer on request.

## Done

Press **Done** when the group is finished. It needs every part on the board (or, for *person, inside*, inside the group's
area) and no HARD finding in the group. With HARD findings you can choose **Done anyway**: the findings stay in the
report, and the run is told that the group is finished with them. It is your call, as in KiCad. A draft must be applied
or discarded first. Done writes only the plan, never the board: the group is marked placed (or staged, for *person,
inside*, until the run fits it onto the board) and as made by you, and the parts are held. **Reopen** undoes this.

**Let the AI place this group** hands it back after a confirmation. Your holds on its parts stay; release them in the
Controls tab if the AI should move them.

## What the run does

The run goes on with the groups that do not depend on a hand group, and waits only when its next step needs one: the
parent's floor step, or nothing else is left. The step for a hand group needs you; the assembler chat and the policy
cannot answer it, and skipping is refused too. Only answers from the window count. While it waits, the Hand placement
tab and a message name the groups still open. Agents cannot move the parts of an open hand group.
