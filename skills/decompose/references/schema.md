# `decompose.py` Input Contract & CLI Reference

Store the structured JSON specification in private scratch space outside the target repository (or explicitly synchronized with the authoritative task records so neither drifts). All fields are strictly typed—explicit `null` values and wrong types are rejected instead of coerced.

## Canonical JSON Shape

```json
{
  "goal": "Support percentage coupon codes at checkout",
  "context": ["docs/checkout-coupons.md", "docs/adr/0012-atomic-discounts.md"],
  "requirements": [
    {
      "id": "R1",
      "summary": "Existing non-coupon totals stay identical",
      "kind": "preserve",
      "scenarios": ["S1"]
    },
    {
      "id": "R2",
      "summary": "Valid percentage coupon persists discount and code atomically",
      "kind": "change",
      "scenarios": ["S2", "S3"]
    }
  ],
  "tasks": [
    {
      "slug": "pin-checkout-totals",
      "title": "Pin current checkout totals with characterization tests",
      "lens": "Safety Net",
      "purpose": "Lock down current subtotal, tax, and rounding behavior before refactoring.",
      "preserved": "Zero production code changes.",
      "proof": "Characterization suite passes untouched and fails when rounding is mutated.",
      "stop_here": "Main gains regression protection with zero behavior change.",
      "verifies": ["R1"],
      "scenarios": ["S1"],
      "touchpoints": { "existing": [], "new": ["tests/test_checkout_char.py"] },
      "status": "pending"
    },
    {
      "slug": "apply-percentage-coupons",
      "title": "Apply percentage coupon discounts atomically at checkout",
      "lens": "Behavior",
      "secondary_constraints": ["atomic persistence"],
      "purpose": "Validate coupon codes and commit code plus discounted total in one transaction.",
      "preserved": "Orders without coupons produce identical totals and receipts.",
      "proof": "Coupon tests fail before and pass after; injected write failure leaves zero partial redemption on fresh read.",
      "stop_here": "Coupons work end-to-end with verified atomicity.",
      "depends_on": [
        { "task": "pin-checkout-totals", "needs": "regression safety net for non-coupon totals" }
      ],
      "implements": ["R2"],
      "verifies": ["R1", "R2"],
      "scenarios": ["S1", "S2", "S3"],
      "touchpoints": {
        "existing": ["src/checkout.py"],
        "new": ["tests/test_coupons.py"],
        "deleted": []
      },
      "reading_order": "Start in src/checkout.py, then check atomic failure test in tests/test_coupons.py.",
      "verifies_assembled": true,
      "status": "pending",
      "evidence": [],
      "notes": ""
    }
  ]
}
```

## Field Rules

- **Top level:** `goal` (required string), `requirements` (required non-empty list of `{id, summary, kind?, scenarios?}`; `kind` is `"change"` or `"preserve"`, default `"change"`), `context` (optional list of spec/ADR strings), `tasks` (required non-empty list). Omit optional keys rather than passing `null`.
- **Required task strings:** `slug` (`^[a-z0-9][a-z0-9._-]*$`; `"readme"` reserved), `title` (human PR title; bare ID prefixes like `T01 Foo` or `[T03] Bar` rejected), `lens` (specific review lens; `Other`/`Misc`/`Chore` rejected; custom non-canonical lenses require string `lens_question`), `purpose`, `preserved`, `proof`, `stop_here`.
- **Obligation & assembly reachability (purely DAG-based, zero lens exemptions):**
  - Every `"change"` requirement needs ≥1 task in `implements` and ≥1 verifier in `verifies` whose prerequisite closure (`{V} ∪ ancestors(V)`) contains all of its `implements` tasks.
  - Every `"preserve"` requirement needs ≥1 task in `verifies`.
  - Every declared scenario on requirement `R` must be owned by ≥1 task that verifies `R` (at or after `implements(R)` for `"change"` requirements); undeclared task scenarios are rejected even when requirements declare no scenarios.
  - Every multi-task plan (`>=2` tasks) requires at least one `verifies_assembled: true` (JSON boolean) task whose prerequisite closure covers **every** contributing task (`implements`, `verifies`, or `scenarios`). Completed historical verifiers remain immutable when superseded by a newer final verifier during recovery.
- **Touchpoints & ordered filesystem lifecycle:** Optional `{ "existing"?, "new"?, "deleted"? }` with repo-relative POSIX paths (no NUL bytes, absolute paths, or `..`). Duplicate `new` declarations across tasks are rejected unless an intermediate deletion strictly sits on the path `Creator1 -> D -> Creator2`. Ordered lifecycle rules reject `Create -> Delete -> Edit`, `Delete -> Edit`, and `Create -> Delete -> Delete` without an intervening recreation. With `--repo`, conflict checks resolve symlinks and filesystem case sensitivity (`README.md` vs `readme.md` on macOS/Windows), and the latest completed create/delete state per path is checked against disk. Omitting `touchpoints` yields `null` (unknown) rather than claiming no write conflict.
- **Execution, evidence & diff:** `status` is one of `pending`, `in_progress`, `done`, `provisional`, `blocked`. Prerequisites of `done`/`in_progress` tasks must be `done`, and `ready --repo --done` validates the effective state identically to persisted `status: "done"`. Duplicate `depends_on` entries targeting the same task are rejected. On `diff`: `--old` is structurally validated and `--new` supports `--repo`; `done` tasks' contract fields and accepted obligations (`goal` + `requirements`) are immutable unless `--reconcile-obligations` is passed (requirements already referenced by `done` tasks cannot be mutated in place—add a superseding requirement ID; mutated unfinished requirements and their scenarios require fresh reachable unfinished verification); recorded `evidence` is append-only across **all** statuses (`in_progress`, `done`, etc.).
- **Safe rendering:** `render --out` stamps `<!-- decompose-digest:<hash>:progressed=<0|1> -->` so untouched pending plans update cleanly on revision, while any manually edited file OR previously rendered progressed/evidenced record refuses overwrite without `--force`.

## Commands

```sh
python3 <skill-dir>/scripts/decompose.py validate --spec "$TASK/v1.json" --repo "$REPO"
python3 <skill-dir>/scripts/decompose.py diff --old "$TASK/baseline.json" --new "$TASK/v2.json" --repo "$REPO"
python3 <skill-dir>/scripts/decompose.py render --spec "$TASK/v2.json" --format md --out docs/features/<feature>/tasks.md
python3 <skill-dir>/scripts/decompose.py render --spec "$TASK/v2.json" --format files --out docs/features/<feature>/tasks
python3 <skill-dir>/scripts/decompose.py ready --spec "$TASK/v2.json" --repo "$REPO"
python3 <skill-dir>/scripts/decompose.py brief --spec "$TASK/v2.json" --task <slug> --format md
```
