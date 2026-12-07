---
name: crux
description: Pair on a specific edit or experiment the user wants to write themselves. Use when they invoke crux or ask you to set up a runnable case and leave the core edit to them.
---

Trace the relevant caller to the code the user wants to change. Reuse an
existing test or set up the smallest probe that exercises the decision. Run
it on the current code. Give the user the edit location, the command, and
what actually happened. For an experiment, an observation is enough.

Hand over the keyboard at that point. Leave the core edit to the user and
wait for them to share their change or explicitly hand it back. If their
edit is already present, start by checking it in place.

After their edit, rerun the case. Pick one plausible way their approach
could pass that check and still be wrong. Exercise that case too. Repair
routine fixture problems yourself. If the behavior contradicts the intended
outcome, show the smallest reproducer, expected behavior, and observed
result. Give the user the next edit unless they ask you to take it.

Report what the checks established and anything you couldn't exercise.
An experiment can end with that answer. In an ongoing implementation,
resume the surrounding work already requested, preserving the user's edit.
