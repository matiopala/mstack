---
name: plan
description: Create an implementation plan for a defined software change against durable verification requirements. Use when the user wants to plan or replan how a change will be implemented.
---

<!-- Extracted from deliver; workflow inspired by HumanLayer:
https://github.com/humanlayer/humanlayer/tree/main/.claude/commands
-->

Start with the goal, constraints, accepted decisions and tests. Check affected code and tests for factual gaps. Use [design-verification](../design-verification/SKILL.md) to fill material gaps in what counts as success. Refer to its scenarios or test names. Ask one plain-text question at a time and wait when a consequential choice requires the user.

Choose the smallest approach that meets those outcomes. Describe the interface, data, compatibility and failure-handling decisions that shape it. Name the evidence or decision needed before coding and leave routine choices to implementation. Use verifiable phases when helpful. Schedule test selection or authoring and the baseline before product edits, then the same checks afterward. Reuse project recipes and identify on-demand prerequisites. Use [adr](../adr/SKILL.md) when a consequential decision warrants a separate record.

Keep the plan in the existing task or requested format. Replanning can change test setup while preserving the promised outcomes and their IDs. Take a changed requirement back to verification design with its source and reason. A planning-only request ends with the approach, test references and any remaining decision.
