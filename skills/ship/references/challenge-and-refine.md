# Challenge Verification & Beautify Reference

Load this reference only on non-trivial changes. Do not treat every row as a mandatory checklist—pick the single experiment or lens with the highest signal for this diff.

## Part 1 — Challenge the evidence (Step 5)

| Risk in this change | Cheapest experiment | Evidence to retain |
| --- | --- | --- |
| A rule must hold over many inputs | **Property / finite enumeration**: generate or enumerate inputs and assert an independent invariant | Minimal failing example and replay input or seed |
| Assertions may be too weak | **Mutation probe**: break one condition or branch in isolation (`deliver.py run --stage probe --name <mutant> --restore-after`) | Killing assertion, surviving behavior, or equivalence reason |
| A rewrite must preserve behavior | **Differential check**: compare old and new versions or a simple reference on identical inputs (excluding intended deltas) | Smallest disagreement, both outputs, and resolving contract |
| Unexpected input shapes matter | **Budgeted fuzzing**: exercise valid and malformed inputs within a fixed budget | Reproducible input, observed error, and budget |
| State or lifecycle ordering matters | **Model-based testing**: run action sequences against a tiny independent state model and compare visible effects | Shortest failing sequence and first divergence |
| Timing, retries, or partial failure matter | **Deterministic simulation** (where available): control clock, scheduling, or fault injection | Replayable schedule and violated guarantee |

Keep domain models, generators, and lasting assertions in the target project's normal test suite. Promote confirmed blind spots into lasting regression tests, or use `correct` for recurring repository rules.

## Part 1b — Time & memory complexity check (after correctness, before Beautify)

Evaluate structural performance before polishing names so algorithmic fixes happen once:

1. **Name the real scaling inputs:** distinguish total dataset/catalog size ($|S|$) from per-call request size ($|R|$), payload size, and I/O fan-out.
2. **Catch asymptotic and resource traps:** nested $O(N^2)$ lookups, copying an entire collection per call (e.g., `dict(stock)` when only touched keys change), N+1 queries or network round-trips, unbounded buffering, or retained references that block GC.
3. **Measure when scale matters:** run a cheap $N$ vs $10N$ scaling probe through `deliver.py` and compare relative `duration_ms`, `cpu_ms`, and `peak_rss_kb` (`compare` → `resource_delta`).
4. **Guardrail:** measure before optimizing—never trade away clarity for constant-factor micro-optimizations unless a concrete latency/memory target or benchmark justifies it.

## Part 2 — Beautify exercises (Step 6 · Beck + Ousterhout)

Start from the checkpointed working candidate. **A no-op is a good result**—stop after the single strongest improvement unless another material maintenance problem remains. Avoid creating helpers purely to lower nesting, hiding complexity in another module, or rewriting unrelated code.

1. **Deep modules & information hiding:** Write a normal caller using only the public contract and compare with an alternative. Does the caller no longer need internal order, policy, or representation knowledge?
2. **Locality of change:** Pick one plausible adjacent requirement and trace it. Does a single owner change the policy while other callers keep working?
3. **Clarity & naming:** Read the main path without author notes and predict a tricky case. Do domain names and control flow support the right prediction?
4. **Conceptual consistency:** Compare how the same rule is represented across entry points so a reader learns the concept once.
5. **Useful abstraction:** Inline or remove a suspected forwarding layer in isolation. Is there less indirection without duplicating decisions?
6. **Explicit constraints:** Find one invalid state or ordering rule callers must remember. Can a type, API shape, or boundary check rule it out—or is the constraint clearly explained?
7. **Comments:** Remove prose that merely echoes code (`uncomment`). Preserve rationale, units, guarantees, and necessary exceptions.

Before declaring equivalence on a cleaner rewrite, check subtle observable edge cases (such as error ordering, object identity, or empty/zero inputs). When a tradeoff changes an unspecified detail, surface it to the human or preserve existing behavior. End by showing the human one short snippet or before/after caller worth reading.
