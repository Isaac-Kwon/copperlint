# The Plan tab

The Plan tab of the copperlint window shows the plan of [staged assembly](assembly.md) as a tree of groups and
parts, and lets you edit it. The plan is the file `copperlint/assembly.yaml`; editing it moves nothing on the board.
The tab needs a board session, live from KiCad or offline. With a report alone it is empty. The digit 9 opens it.

## Starting a plan

When there is no plan, choose how to start. The plan is written at once.

- **Start empty**: no groups.
- **One group per schematic sheet**: groups nest as the sheets do. With *Let copperlint form small groups inside each
  sheet* (on by default), decoupling capacitors, regulator parts and the like are gathered under their IC.
- **Start from the automatic proposal**: the draft copperlint makes from the netlist and the design intent.
- **Ask the AI planner** opens the [AI chat](ai-chat.md), where the planner role can propose the groups.

## Reading the tree

The left side is the plan. A group row shows who made it (AI planner, proposer, person or fill), its id, label,
kind, domain and region (an inherited region is dimmed), its own and total part counts, its status (todo, staged,
placed or skipped) and the warnings of the plan check, such as *big group*, *single part*, *nested deep* or
*parts that fit another group*. The warnings are advice and block nothing.

A part row shows the reference, value, footprint, sheet and why the part is in its group, and the marks *seed* (the
part a group is built around), *held*, *locked* and *left out on purpose*.

The right side, **Not in any group**, lists the other parts, grouped by sheet, kind, value or package. Each side has
its own filter. *Collapse to groups* hides the parts, *Expand to parts* shows them, and the line above the tree
counts groups and parts.

## Picking parts

Click a row to pick it, Ctrl+click to add or remove one, Shift+click for a range. A plain pick on one side clears the
picks on the other. With a live board, double-click or Enter selects the part, or all parts of the group, in KiCad
and zooms to them, and **Take the KiCad selection** picks here what is selected in KiCad. **Clear** removes the picks.

## Editing

| Action | Key | What it does |
| --- | --- | --- |
| New group | `n` | makes a group of the picked parts and groups, with label, id, kind, domain and parent group; without an id you get one from the label or the first part |
| Move to... | `m` | moves the picks into a group; with no group as target, parts go to the pool and groups to the top level |
| Edit | F2 | label, kind, domain, region, slack and note of one group |
| Merge into... | | merges one group into another that is not below it |
| Dissolve | Delete on a group | removes a group; its parts go to the group above or to the pool (asks to confirm) |
| Up, Down | Alt+Up, Alt+Down | moves a group among its neighbours; the order is the order of assembly |
| To the pool | Delete on a part | takes parts out of their group |
| Leave out on purpose | | records that parts belong to no group, with an optional reason |
| Remove the mark | | undoes the above |

You can also drag: rows onto a group, groups onto *Drop groups here for the top level*, and parts onto the right side
to take them out. A group whose last part and last child group leave is removed.

In a tree the arrow keys, Home and End move, Right and Left open and close a group, `*` opens all groups beside the
current one, Space picks, Ctrl+A picks every visible part and Escape clears.

## Draft and Save

Edits are first held as a **draft** in the window. The tree shows the plan as *Save* would write it, each step is
checked without writing, and a step that would make an invalid plan is refused with the reason. The draft bar counts
the unsaved edits, and a dot marks the tab.

- **Save** (Ctrl+S) writes the draft. **Undo** (Ctrl+Z), **Redo** (Ctrl+Y or Ctrl+Shift+Z) and **Discard** work on
  the draft only; saved edits are not undone from here.
- A draft holds up to 200 edit operations (one action can take several). From 180 on the bar asks you to save.
- The draft survives a reload of the page. When you switch boards you are asked to keep or discard it.
- When the plan was reviewed and your edits change it, the bar says that saving drops the review.
- When the stored plan changes while you edit (a planner or another window wrote it), the draft is applied to the new
  plan. You are asked to keep or drop the steps that no longer apply or that concern a changed group. A step that
  does not apply holds *Save* until you resolve or undo it. If the change is found only at *Save*, nothing is saved:
  check the draft and save again.

A group you make or edit is marked as yours. An agent's edit of the plan cannot change or remove it unless the agent
states that you asked for that.

## Replacing the plan

**Replace the plan...** starts again (empty, per sheet or from the proposal). Unsaved edits must be saved or
discarded first. *Keep the groups people made or edited* is on by default. The dialog shows how many groups would be
added, removed and changed before anything is written, and the button asks once more.
