---
name: beautify
description: Run a dedicated clarity and modularity pass on working code without changing behavior. Use when asked to beautify, simplify, or refine a diff, branch, or selected files after tests pass, or when a workflow delegates its refinement stage.
---

# Beautify

Run a focused clarity and modularity pass on working code without changing observable behavior.

## Scope & Starting Gate

Use the requested diff, branch, commit, or files. With no target, inspect the current working change (including pending edits); if no change is identifiable, ask for a target.

Start only from **verified working code**:
- Confirm the relevant tests or checks pass before editing (inside `ship`, start from the snapshotted `candidate` stage; standalone, run the scoped checks on the current code first).
- If checks are failing or missing on risky logic, stop and report that instead of refactoring blind.
- Keep edits strictly scoped to the target change; never rewrite unrelated code.

## Lenses (Beck + Ousterhout)

Inspect the diff as a first-time reader. **A no-op is a good result**—pick the single most consequential reading or maintenance flaw and stop after the strongest clarity improvement unless another material maintenance issue remains. Avoid creating helpers purely to lower nesting or pushing complexity into another module.

1. **Deep modules & information hiding:** Write a normal caller using only the public contract and compare with an alternative. Does the caller no longer need internal order, policy, or representation knowledge?
2. **Locality of change:** Pick one plausible adjacent requirement and trace it. Does a single owner change the policy while other callers keep working?
3. **Clarity & naming:** Read the main path without author notes and predict a tricky case. Do domain names and control flow support the right prediction?
4. **Conceptual consistency:** Compare how the same rule is represented across entry points so a reader learns the concept once.
5. **Useful abstraction:** Inline or remove a suspected forwarding layer in isolation. Is there less indirection without duplicating decisions?
6. **Explicit constraints:** Find one invalid state or ordering rule callers must remember. Can a type, API shape, or boundary check rule it out—or is the constraint clearly explained?
7. **Comments:** Remove prose that merely echoes code using [uncomment](../uncomment/SKILL.md). Preserve rationale, units, guarantees, and necessary exceptions.

## Equivalence, Verification & Rollback

Before keeping a cleaner rewrite, check subtle observable edge cases (such as error ordering, object identity, empty/zero inputs, or backwards-compatible exports). When a tradeoff changes an unspecified detail, surface it to the user or preserve existing behavior.

Rerun the identical checks that passed before the pass (inside `ship`, run `deliver.py run --stage refined --all` and `deliver.py compare --from candidate --to refined`). Keep the refinement **only if identical checks pass and the reader clearly benefits**; otherwise revert cleanly (`deliver.py restore` inside `ship`, or restore the pre-pass state standalone) and report the no-op.

## Report

State clearly whether the refinement was kept or reverted (no-op), summarize the checks rerun, and—when a refinement is kept—show one short snippet or before/after caller worth reading.
