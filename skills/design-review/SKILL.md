---
name: design-review
description: Critically review a proposed product spec, architecture, technical design, or implementation plan against its goals, constraints, and acceptance criteria. Use when the user asks to challenge a design or review a proposal.
---

<!-- Inspired by pstack's interrogate skill, adapted for design review:
https://github.com/cursor/plugins/blob/main/pstack/skills/interrogate/SKILL.md
-->

Review the proposal against the accepted goal, constraints, evidence and existing decisions. Use its scenario references where available. Focus on assumptions that could change the design decision now.

Trace the relevant user or system path through the boundaries it crosses, including who owns state and handles failures. Look for missing or conflicting requirements. When interfaces or storage change, can supported consumers keep working through rollout? Could a simpler design give each component one coherent responsibility behind a small interface that hides its implementation?

Check whether a plausible failure could pass the proposed tests. Inspect code, tests or a project recipe when feasibility is uncertain. Ground any suggested change to the checks in the accepted behavior.

Report readiness for the next step in plain language. For each material finding, cite the proposal or assumption, show the triggering case and consequence, and give the smallest correction and how to verify it. Distinguish blockers from optional improvements and unresolved questions. When independent review is warranted and permitted, give each reviewer a distinct question to answer directly and reconcile findings against evidence. A review-only request ends with recommendations.
