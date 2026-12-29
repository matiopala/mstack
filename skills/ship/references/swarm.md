# Swarm Implementation & Blind Judge (Explicit-Invocation Only)

Load this reference **only** when the user explicitly invoked swarm mode (e.g., `$ship swarm`, `/ship swarm 4`, `/ship swarm 4 fast`, or explicit `swarm` approval at Step 3). Never start a swarm on your own.

## Swarm Controls (Count & Models)

- **Worker count (`N`):** Default to **`N=3`** independent workers. Honor explicit user overrides inline or at Step 3 (e.g., `swarm 4`, `swarm N=5`; keep within a practical budget such as `2..6`).
- **Worker model:** Default to **`inherit`** (the session's current model, portable across Codex, Claude Code, and Antigravity). Honor explicit user overrides by tier (`fast` / `cheaper`, mapped to the host's faster tier such as `flash`, `sonnet`, or `mini`) or by explicit model name (e.g., `/ship swarm 4 fast`, `/ship swarm 4 flash`).
- **Blind Judge & Beautify model:** Default to **`inherit`** (the session's primary model) unless the user explicitly specifies another judge model—swarm quality depends on a strong judge separating subtle edge cases.
- **Step 3 declaration & honesty:** Always state the planned swarm configuration before launching (`Swarm: N=<count> · workers: <model/tier> · judge & beautify: <model>`). If the host does not support model overrides for subagents or a requested model is unavailable, **disclose that before starting** instead of silently substituting.

## Prerequisites & Guardrails

- **Strong verifier first:** Swarming only pays off when Steps 1–3 produced discriminating checks (invariants, property/contract tests, or benchmarks) that separate subtle bugs from sound solutions.
- **Real isolation required:** Every worker must run in its own isolated workspace (isolated worktree, branch clone, or disposable repo copy) so parallel edits never collide or disturb the user's checkout.
- **Honest fallback:** If the host cannot launch independent parallel workers in isolated workspaces, **stop and disclose that limit**; ask whether to continue with standard single-agent `ship`. Never fake a swarm sequentially in one shared context.

## Step 4 (Swarm) — Parallel Competing Candidates

1. Run the approved **baseline** in the target repo first (`deliver.py run --task "$TASK" --repo "$REPO" --id <id> --stage baseline ...`) so `--check` digests and baseline `--source` snapshots are frozen in `$TASK`.
2. Launch `N` independent workers (default `N=3`, default model `inherit`, or the user's approved count/model), each in its own isolated workspace containing the baseline product and frozen `--check` files.
3. Give workers **artifact-only context**: the approved brief, scope/constraints, frozen checks, and their exact `deliver.py` command using a unique name (`--stage candidate --name w1` .. `wN`). Never share sibling workers' drafts or chat.
4. Each worker implements independently and runs `deliver.py run --task "$TASK" --repo "<worker-dir>" --id <id> --stage candidate --name wK --expect pass`. `deliver.py` releases its task lock during subprocess execution so workers run truly in parallel while capturing isolated snapshots and `cpu_ms` / `peak_rss_kb`.

## Step 5 (Swarm) — Hard Filter, Challenge & Blind Judge (Before Beautify)

1. Run the mechanical filter and blinded summary (pass `--no-diff` for compact JSON; `--blind` automatically writes full untruncated anonymized diffs to `$TASK/blind-diffs/<id>/C1.diff`..`CN.diff` and records `diff_path` on each candidate):
   ```sh
   python3 <skill-dir>/scripts/deliver.py rank \
     --task "$TASK" --id <id> --baseline baseline --stage candidate --blind --no-diff
   ```
2. **Hard filter (non-negotiable):** Disqualify any candidate with `eligible: false` (non-zero exit, timeout, `unstable_inputs`, changed `argv`, modified `--check`, or unchanged `--source`).
3. **Challenge survivors:** For risky logic, run the same Step 5 Challenge / mutation / scaling probes against eligible candidates (discarding any survivor that fails a real counterexample).
4. **Blind Judge (`C1..CN`):** Give ONLY the blinded `rank` summary and the full `blind-diffs/<id>/C*.diff` files (never `blind_map_path`, worker/model names, or workspace paths) to a fresh judge when delegation is permitted (otherwise label self-judging clearly). Evaluate surviving candidates on four axes in order:
   - **Correctness & edge cases** (contract guarantees, subtle semantics such as error ordering or object identity)
   - **Time & memory complexity** (asymptotic $O(T)/O(M)$ in real scaling variables + relative `cpu_ms` and `peak_rss_kb`)
   - **Clarity & modularity** (Ousterhout lenses + `leads_vs_baseline` churn, max indent, duplication)
   - **Blast radius** (minimal surface area and compatibility)
5. **Select or note synthesis:** Pick the winning blind label (e.g., `C2`), and optionally note one concrete idea from a runner-up to fold in during Step 6 (**Beautify**).

## Landing the Winner & Continuing to Step 6

1. Reveal the winner from `blind_map_path` (`C2 -> candidate:w3`).
2. Land the exact snapshotted `--source` bytes into `$REPO` without touching Git or unrelated user edits:
   ```sh
   python3 <skill-dir>/scripts/deliver.py restore \
     --task "$TASK" --repo "$REPO" --id <id> --stage candidate:<winner>
   ```
3. Clean up disposable worker workspaces only after landing and verifying the winner in `$REPO`.
4. Continue into **Step 6 (Beautify the winner)** — comparing `--from candidate:<winner> --to refined` (use `--no-diff` when inspecting metrics only) — and **Step 7 (Review & deliver)** as usual.
