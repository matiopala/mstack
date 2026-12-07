---
name: research
description: Investigate a software question or change through focused codebase research. Use when the user wants findings, constraints, regression risks, and evidence before deciding how to proceed.
---

<!-- Extracted from deliver; workflow inspired by HumanLayer:
https://github.com/humanlayer/humanlayer/tree/main/.claude/commands
Flow tracing also draws on pstack's how:
https://github.com/cursor/plugins/blob/main/pstack/skills/how/SKILL.md
-->

Start with the question the available context leaves open. For behavior questions, trace a representative action from its entry point through validation and state ownership to the result, including a relevant failure path. Check the code, consumers, tests and accepted decisions that bear on the question. A project verification recipe can point to the harness. Confirm what it exercises. Parallelize independent questions when useful and permitted.

Report what happens today, where the evidence comes from, what could regress and which check could resolve the uncertainty. Distinguish source-based conclusions, observed runs and assumptions. Identify the revision and relevant local edits. Recheck affected code when reusing earlier findings. Ask one plain-text question at a time and wait when only the user can settle a consequential choice.

Return findings in the existing task or requested format. Use [adr](../adr/SKILL.md) when a consequential choice warrants a record. Continue into planning or implementation only within the user's request.
