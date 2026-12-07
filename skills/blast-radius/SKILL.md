---
name: blast-radius
description: Assess what a proposed or implemented change could break beyond the edited code. Use when the user asks about blast radius, downstream effects, or regression risks.
---

<!-- Adapted from pstack's blast-radius skill:
https://github.com/cursor/plugins/blob/main/pstack/skills/blast-radius/SKILL.md
-->

Start with the proposal or scoped diff and the existing behavior that must keep working. Reuse earlier research. Trace beyond direct callers to external contracts, independent readers of stored data, pinned dependencies, shared state, lifecycle ordering or versions that coexist during rollout. Prioritize concrete failures by impact and actual exposure.

For each material risk, name the triggering case, affected consumer, consequence and the assumption that protects it. Cite the source. Reuse a regression test or propose the smallest check at the affected boundary. Run it when it resolves the uncertainty.

Return confirmed issues, risks ruled out and remaining unknowns. Distinguish source-based reasoning from an executed check, recording the tested revision, conditions and result. A current-system check can establish a baseline for a proposal. Evidence about changed behavior requires the changed code. Recommend fixes within the review scope.
