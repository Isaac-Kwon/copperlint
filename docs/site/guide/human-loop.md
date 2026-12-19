# Where a person steps in

copperlint decides a lot on its own: it classifies nets and capacitors, picks limits, runs the placer, and lets agents
work on the board. The window gives you a place to see each of those decisions and to overrule it. This page lists
those places. Each one writes your answer, with your name and a reason, to the plan file (the design intent). None of
them writes to your board file: board changes go through KiCad as one undoable step, or to a separate copy when you
work offline.

Most dialogs ask for **Your name**. It is recorded with the answer, and the window remembers it.

## Correct a fact

In the Flow tab, the first stage (the parts stage) has a panel **What copperlint classified**. It lists what copperlint
read from the board, each with the reason it was read that way: the kind of a net, the plane net of a ground domain,
whether a capacitor is a decoupling, bulk or other part, a part's role, its package and its height. Where a height is
unknown, the panel says where a known one came from.

**Override...** on a row opens a dialog with the field, the new **Value**, **Why** and **Your name**; **Save
correction** writes it. The correction is applied after copperlint's own pass and appears in the report, so rules that
depend on the fact (decoupling proximity, the ground rules) use your value. **Remove** takes a correction back.

## Edit or reject a proposal

Proposals from the planner or a skill are listed in the plan review (**Plan review and approval** in the tools). Each
row has:

- **Edit, then approve...**: change a value (say 2.0 mm to 1.5 mm) and **Approve my version**. Your version becomes
  your own approved entry and the proposal is marked as replaced by it.
- **Reject...**: pick a reason (*It is wrong*, *Not on this board*, *Maybe later* or your own text) and an optional
  note. A rejected entry has no effect on the rules, and an agent cannot propose the same entry again until you
  **Un-reject** it. Rejected entries have their own filter next to *Proposed*, *Approved*, *Approved by policy* and
  *All*.
- **I checked this**: marks a cited page or quote as read by you. Citations nobody has checked are listed on the
  sign-off page.

There is no button yet to revoke an entry that a person approved. To change or withdraw one, edit it or reject it in
this review.

## Approval policy and priorities

In the same review, **Approval policy...** edits which kinds of entries may be approved without you (or **Approve
nothing automatically**). Fact corrections, allowed HARD cases and priorities are always yours: the policy cannot
approve them. An entry approved by the policy shows the policy's name and has **Revoke**, which turns it back into a
proposal.

**Rule priorities...** sets P1, P2 or P3 per rule, or turns a rule off for this board. P1 weighs 9, P2 weighs 3 and P3
weighs 1 in the SOFT cost, and a rule that is off does not run.

## Preview before apply

A placer run, an assembly step and a listed fix show a preview first, drawn as ghosts on the board picture with a list
of the parts that would move, their distances and the score change. Then:

- **Apply** puts the result on the board as one step; **Ctrl+Z** in KiCad takes it back. It is off while the preview
  would add HARD findings.
- **Discard** drops it.

If the board changed since the preview, nothing is applied and you run it again. A finding's detail has **Preview this
fix** for the fix it lists.

## The part menu

Right-click a part on the board picture. The menu offers **Lock**, **Keep ... near here**, **Keep ... at this
rotation**, **Keep ... on this side** and **Keep ... next to another part...**. A hold is all-or-nothing; these say what
you mean in between. Each choice except Lock writes an approved entry under your name at once, and a toast names the
entry. A locked part stays locked.

## Waive a SOFT finding, allow a HARD one by specification

Open a finding in the Detail tab.

- **Waive...** (SOFT findings): sets the limit that the finding measures to what was measured, rounded outward, so the
  finding goes. You give a reason and your name; the entry is approved under your name.
- **Allow by specification...** (HARD findings of rules that can be allowed): a HARD finding is not waived, because a
  waiver would only say "I accept this". An allowance says the specification makes the case legitimate. You pick a
  **Basis**: *Fab process (cited)*, *Datasheet (cited)*, *Mechanical (a note)* or *Engineering judgment (a note)*. A
  cited basis needs a **Source** and a **Quote from the source**; the others need a note of at least 12 characters. You
  choose what it **Applies to** (this pin, this pair of parts or this part), may add the process it needs and an extra
  cost, then **Check and show the entry** and **Confirm: allow this**. The dialog shows the HARD count before and
  after. The finding moves to the report's *allowed* list with its basis; it is not hidden. An agent may propose an
  allowance but never approves it, and the policy cannot either. Rules without an allowance (a pad short, for example)
  say so.

**Why this limit** in the detail shows which layer set the limit (an intent entry, a board setting, the ruleset, the fab
profile or the rule default), its value, and the entry and citations behind it.

## Agent commits that wait for you

In the Agents tab, **I approve agent commits (this session)** makes every agent commit wait as a pending card: the
moved parts, the score change and the agent's note. **Accept** keeps it; **Reject and undo** takes it back, with an
optional reason that the agent is told. The HARD rule still applies when you accept.

**Agent limits** sets, per agent, the board steps, the seconds from its first write, the tool characters per
connection, the steps without HARD going down, the commits in a row without a better score, and the rollbacks in a row.
0 means no limit. When an agent hits one, the tab says which, and **Resume agents** clears it.

## DRC items

After a DRC run, **DRC items** (on the sign-off page) lists the imported items and the ones the import dropped, such
as unconnected noise on an unrouted board. You can **Exclude** an item with a reason, and **Take back** later. The
exclusion is stored beside the flow state, not in the board. If DRC has not run in this session, or ran before the last
change, the list says so.

## Sign-off

The stage after the DRC check opens the **Sign-off** page: the state hash, the HARD findings left, the costliest SOFT findings,
manual items to attest (**Attest** with *Pass*, *Fail* or *Waived*), waivers, allowed HARD findings with their
consequences, citations nobody checked, the heuristic defaults used, and the files and items created in KiCad.
**Sign off this state** records your name, the time and the state hash. The sign-off goes stale when the board or the
intent changes.

## Why did you move that? (Log tab)

When you move a part in KiCad, or apply a hand placement, and a finding on or near it gets worse, appears or comes
back, the **Action log** tab lists the move under **Moves that went against a finding**. Each row has one click:

- **Rule wrong here**: for a SOFT finding, writes a waiver as above. For a HARD finding nothing is written; the window
  opens the allowance dialog if the rule allows one.
- **Special case**: keeps the moved part within 5 mm of where it is now.
- **Later**: records the answer and changes nothing.

Rows are marked **guess**: the move and the finding are close, not proven related. A table above them counts, per rule,
how often a move went against it. All of it stays on this machine, in the session data. It is not sent to any model and
not exported.
