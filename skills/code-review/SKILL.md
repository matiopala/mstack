---
name: code-review
description: Review a PR, diff, or implemented change for irrefutable proof, regression protection, and code quality. Use when the user requests review or an implementation workflow calls for it.
---

<!-- Inspired by pstack's interrogate, adapted for a focused single-reviewer workflow:
https://github.com/cursor/plugins/blob/main/pstack/skills/interrogate/SKILL.md
Finding criteria, hidden-failure checks, and human notices are also inspired by
Armin Ronacher's Pi review extension:
https://github.com/mitsuhiko/agent-stuff/blob/main/extensions/review.ts
The code rubric follows this repo's implement principles.
-->

Review the actual scoped diff against the goal, accepted behavior, relevant decisions and comparison base. Use one reviewer who performs the review directly. Delegate only when authorized and permitted. Label self-review. A standalone review returns findings and suggested checks. Make edits only when also requested. In delivery the implementer owns fixes.

Start with the evidence. Did the named check exercise the changed component through its normal entry point on the relevant revision? Would its assertion catch the reported failure? Could a correct change fail an overly specific assertion? Check required effects, including a fresh read for persistence, preserved behavior and any changed expectations against the brief. Examine baseline and candidate results, prerequisites and simulated or human-only parts. Distinguish supplied evidence from your own observations. Rerun a focused check when it resolves a concrete doubt.

Base code findings on problems the diff introduces or worsens. Trace regressions to an affected caller, contract or failure path. Check where external input is validated and what prevents invalid state. Could a fallback report success or an empty result after a failure? Could a retry apply an effect twice? Review changed design against project conventions. For contested or high-impact behavioral findings, provide a reproducible counterexample (input, expected, observed, and replay command) and rerun it before accepting the finding; label unexecuted concerns clearly.

- **Single responsibility and modularity.** Does one module own unrelated decisions? Would changing one rule require edits across modules? Show where that rule belongs.
- **Deep modules.** What complexity does a simple interface hide? Look for callers repeating internal steps or forwarding layers that leave those details exposed.
- **Reuse and dependencies.** Could project code, the standard library or an installed package replace custom code or a new dependency? Weigh a new package’s benefit against its maintenance risk and the dependencies it pulls in.

Ask what current requirement justifies a new abstraction or configuration, and what measurement supports a performance claim. A design blocker needs a material maintenance cost and a simpler in-scope alternative that meets the requirements. Record the cost of justified compromises. Keep optional polish out of blocking findings.

Give the readiness verdict and reason. Link sufficient proof or name the missing check and expected result. For a material finding, give a location, triggering scenario, consequence and smallest useful remedy. Flag migrations, permission or dependency changes, breaking contracts and irreversible actions as notices. A ready verdict requires sufficient acceptance and regression evidence and no material blockers.
