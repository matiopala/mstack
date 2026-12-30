---
name: decompose
description: Break a larger software design, architecture, or feature specification into small, human-reviewable tasks with clear review lenses, dependencies, acceptance criteria, and proof of completion. Use when the user asks to decompose a larger body of work.
---

# Decompose

A good decomposition makes the next engineering decision easy to review, safe to merge, and demonstrably useful toward the original goal.

Each task should normally fit **one independently defensible engineering decision** in one focused PR. If the work already fits one coherent PR, use one task and skip `decompose.py`—do not invent a split.

## 1. Establish accepted outcomes, invariants, and context

Before cutting any tasks, freeze the accepted obligations derived directly from the source design and relevant context: required outcomes (`requirements`), scope, shared invariants, and consequential decisions already made. Carry accepted ADR links into `context`; load [adr](../adr/SKILL.md) only when a new consequential design, rollout, or compatibility tradeoff warrants creating or revising a record.

Investigate the codebase around specific decomposition questions: existing behavior, ownership, contracts, dependencies, and verification options. Ask about consequential ambiguities that inspection cannot resolve without reopening settled decisions. If an uncertainty blocks useful decomposition, isolate it in a bounded **`Spike`** task (question, required evidence, decision it unlocks) and mark dependent tasks `provisional`.

## 2. Cut tasks for human review (Beck + Ousterhout)

- **One decision & human-first titles:** Name each task with a plain, verb-first, outcome-oriented PR title describing what becomes true when it merges. Keep stable slugs secondary for tooling—never lead human headlines or dependency lines with `T01` / `Task 1`.
- **One primary review lens + secondary constraints:** Declare a specific plain-language `lens` naming the reviewer's primary question (common examples: `Safety Net`, `Tidy`, `Behavior`, `Migration`, `Perf`, `Ops`, `Spike`, `Cleanup`, `Mechanical`, or any specific domain lens such as `Security` or `Copy` with an explicit `lens_question`). Never use vague buckets (`Other`, `Misc`, `Chore`). When one decision carries extra risk-specific proof obligations (e.g., a security-sensitive mechanical migration), capture them in `secondary_constraints` rather than distorting the primary lens. Avoid mixing unrelated review lenses in one PR.
- **Size by full review burden:** Weigh novelty, risk, changed contracts, migrations, tests, and surrounding context—not just file count. A reviewer should explain what changes, which invariant survives, what plausible failure would invalidate it, and what evidence exposes that failure in one sitting. Keep essential invariants together; independently correct changes that are not yet user-facing are explicitly permitted.
- **Tidy just in time (Beck):** Place a `Tidy` task directly before the change it concretely simplifies—never speculative upfront cleanup.
- **Information hiding over horizontal layers (Ousterhout):** Prefer narrow behavioral slices over dead layer tasks (`schema -> service -> handler`). Whenever a task introduces a new module or abstraction, ask *what policy, representation, or ordering knowledge disappears from callers* and what useful capability exists immediately on merge. Avoid conjoined PRs where PR A makes no sense without PR B.
- **DAG-wide Stop-Here invariant:** Every *permitted merge order* in the DAG must preserve correctness, compatibility, and operability after each merge. Distinguish intentional expand-phase compatibility infrastructure from dead scaffolding, and encode every necessary ordering constraint as a dependency.
- **Order by learning and reversibility:** Retire consequential unknowns early (Walking Skeleton or `Spike`) before irreversible commitments (`Migration`, wire contracts). Treat tasks as parallel only when shared contracts, migrations, and verification environments are independent and declared touchpoints do not overlap.

## 3. Assign implementation and verification ownership

Reuse accepted criteria, scenario IDs, and tests, or load [design-verification](../design-verification/SKILL.md) when verification design is missing or incomplete. Every `change` requirement must have explicit `implements` ownership and a verifier reachable at or after implementation; `preserve` requirements need `verifies` ownership; every declared scenario must be owned by a task verifying its requirement. Keep failure handling, acceptance tests, regression protection, intermediate-state scenarios, migration integrity/compatibility proof, and docs with the change that introduces it. Designate at least one final verifier (`verifies_assembled: true`) whose prerequisite closure covers all contributing tasks.

## 4. Validate, critique, and refine (2+ tasks)

Use `python3 <skill-dir>/scripts/decompose.py` ([references/schema.md](references/schema.md)) to enforce objective invariants deterministically while keeping design judgment in the LLM. Store the scratch JSON outside `--repo` (or tied explicitly to the authoritative records so neither drifts).

1. **Cut `v1.json` as the initial complete baseline and pass Tier 1 hard gates:**
   Incorporate the frozen source `goal`, `context`, and `requirements` unchanged into `v1.json` (your first structurally valid complete baseline), then run:
   ```sh
   python3 <skill-dir>/scripts/decompose.py validate --spec "$TASK/v1.json" --repo "$REPO"
   ```
   Fix every hard `error` (types, titles, lenses, DAG cycles, prerequisite closure, `implements`/`verifies`/scenario reachability, assembled verification closure, ordered repo file lifecycle). Inspect warning leads (including any `unassigned_task` declaring no obligations) without chasing raw counts.
2. **Adversarial 5-gate review (Tier 3):** Use a fresh reviewer for consequential multi-task designs when delegation is permitted; explicitly label self-review otherwise (routine two-task splits rarely need a separate reviewer). Give the reviewer the **original source design**, frozen accepted requirements, relevant repo evidence, and proposed plan—**withholding author self-assessment**. On consequential plans, ask the reviewer to attempt a concrete counterexample (a plausible wrong implementation, unsafe permitted merge order, or missing outcome that would still satisfy the proposed proof). Judge five gates (`PASS`, `FAIL`, or `INSUFFICIENT_EVIDENCE`; every non-PASS must cite a specific task, dependency, missing obligation, or merge boundary and its concrete consequence):
   - **`DELIVERS`** *(non-negotiable)* — Compared against the source design, every accepted outcome has sufficient implementation and verification ownership, including assembled behavior (and any unassigned task is genuinely preparatory rather than missing obligation links).
   - **`ONE_THING`** — Each task is one independently defensible decision with a coherent primary review question (and real information hiding for any new abstraction).
   - **`COLD_REVIEW`** — A reviewer can understand necessary context, predict a plausible failure, and judge the evidence in one sitting without needing a later PR.
   - **`STOP_HERE`** — Every permitted DAG merge order preserves correctness, compatibility, and operability, with a justified purpose for any temporary compatibility infrastructure.
   - **`RISK_FIRST`** — Consequential unknowns are resolved before expensive commitments, and preparatory work has a concrete near-term benefit.
3. **Revise and compare (max 2 refinement rounds):** If `v1.json` passes `validate` and 5/5 reviewer gates with zero revisions, stop immediately (no `diff` needed; a no-op is a success). On any `FAIL`/`INSUFFICIENT_EVIDENCE`, revise affected boundaries (`v2.json`), rerun `validate --repo "$REPO"`, compare against the initial complete baseline via `decompose.py diff --old "$TASK/v1.json" --new "$TASK/v2.json" --repo "$REPO"`, and re-review affected tasks and whole-plan integrity. **Unresolved `diff` errors block acceptance regardless of reviewer passes.** After two unsuccessful rounds, escalate the specific unresolved engineering tradeoff with alternatives to the human.

## 5. Output, handoff, and mid-flight recovery

- **Render & preserve authority:** Follow the user's requested destination or issue tracker, then repo conventions; otherwise render to `docs/features/<feature>/tasks.md` (`render --format md`) or stable `<slug>.md` files (`render --format files --out <dir>`, keeping wave order in `README.md`). Untouched generated pending files update cleanly on revision; any manually edited or progressed record carrying execution status or evidence refuses overwrite without `--force`. Keep one authoritative record per task.
- **Execution handoff:** Use `decompose.py ready --repo "$REPO"` (checks eligible `pending` tasks, prerequisite closure, and filesystem-aware write conflicts against peers and `in_progress` work) and `decompose.py brief --task <slug>` (carries top-level `context`/ADRs into `ship` or trackers).
- **Mid-flight recovery:** When new evidence invalidates remaining tasks, reconcile actual completed and in-progress work with the authoritative records, freeze completed briefs, obligations, progress, and evidence in the baseline spec, re-cut only affected unfinished work (keeping historical completed verifiers immutable and adding a new final `verifies_assembled: true` owner when new contributing work follows), verify with `validate --repo "$REPO"` and `diff --old <frozen-baseline> --new <revised> --repo "$REPO"`, re-review affected boundaries, and update existing records without losing execution history.

Stay focused on decomposition until implementation is requested.
