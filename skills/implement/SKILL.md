---
name: implement
description: Implement a defined software change, verify it, and review and fix material issues before delivery. Use when the user wants implementation without repeating the full interview, research, and planning workflow.
---

<!-- Extracted from deliver; workflow inspired by HumanLayer:
https://github.com/humanlayer/humanlayer/tree/main/.claude/commands
Debugging and verification also draw on pstack:
https://github.com/cursor/plugins/blob/main/pstack/skills/poteto-mode/playbooks/bug-fix.md
https://github.com/cursor/plugins/blob/main/pstack/skills/create-verification-skill/SKILL.md
-->

Start from the agreed plan or criteria, current code and relevant decisions. When given a task record, read its brief, status and links. Preserve the brief and scenario IDs, and keep progress, consequential revisions and evidence there. Use [adr](../adr/SKILL.md) when a consequential choice needs recording.

Before editing product code, select or add a test in the normal repository suite for each objective criterion. Reuse relevant project verification recipes. Assert the approved outcome at the level of detail it promises. Run the tests on the unchanged product. For new behavior or a bug, observe the intended assertion fail and investigate an unexpected pass or setup error. For preserved behavior, including a refactor, establish a passing baseline. Check the cause of a bug against its reproduction and discard edits based on a disproven cause. If an environment is unavailable, still write the feasible check and record the missing prerequisite.

Make the smallest complete change. Add abstractions, configuration or infrastructure for a current requirement or concrete constraint. Measure before optimizing. Give each module one coherent responsibility. Favor deep modules whose simple interfaces hide decisions callers would otherwise repeat. Reuse suitable project code, standard library features or installed packages before writing custom code. Add a dependency when the work it saves justifies its upkeep.

Validate external inputs at their boundary, make dependencies explicit and use data structures that rule out invalid states. Propagate failures a layer cannot recover from and make retryable operations safe to repeat. Comment only on non-obvious constraints and preserve required notices and tool directives. Resolve changes to scope, accepted outcomes or consequential design with the user.

Run the same cases and relevant regressions on the final code. Confirm the named checks exercised the changed component through its normal entry point and observed the required side effects. Verify persistence with a fresh read or restart. If an assertion changes, record why and rerun it on both versions. Distinguish pre-existing failures, skipped checks and unavailable prerequisites. Finish the feasible checks.

Use [code-review](../code-review/SKILL.md) on the full scoped diff, including new files, with the comparison base, criteria and results. Self-review routine changes. When delegation is permitted, use one fresh reviewer if requested or justified by risk. Fix confirmed material issues, rerun affected checks and review the fixes. Explain rejected findings with evidence. Revisit the diagnosis if fixes stop making progress. Disclose which review occurred and any unmet independent-review request.

Link evidence per criterion once, with the tested revision, command, observed result and limits. For interactive changes, give the shortest way to try the result and what to expect. Claim completion when required evidence is present and material findings are resolved. Identify any open check and why it remains open.
