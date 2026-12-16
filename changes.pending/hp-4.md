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
