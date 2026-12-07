---
name: deliver
description: Guide a software change through requirements interviewing, research, verification design, implementation planning, implementation, and review and fixes. Use when the user requests this development workflow.
---

<!-- Inspired by Matt Pocock's grill-me and HumanLayer's research-plan-implement workflow:
https://github.com/mattpocock/skills
https://github.com/humanlayer/humanlayer/tree/main/.claude/commands
-->

Resume from completed work. When given a task record, read its brief, status and links, preserve the brief, and keep progress and evidence there. Otherwise use the conversation. Read a stage's skill on first entry and reuse it while in context. Stop at the requested stage. Ask one focused question per plain-text message and wait for the answer.

1. Establish the intended change, its scope and what must keep working. Use [grill-me](../grill-me/SKILL.md) for consequential choices and [research](../research/SKILL.md) for facts the existing context leaves open.
2. Reuse adequate acceptance tests or use [design-verification](../design-verification/SKILL.md) to turn the goal into checkable outcomes. Use [plan](../plan/SKILL.md) for the approach and [design-review](../design-review/SKILL.md) for consequential design choices. Reuse a review while its assumptions hold and address material findings before implementation.
3. Present the verification design and implementation plan together. Even on an end-to-end request, wait for explicit approval before writing tests, running the baseline or editing product code. Present requested revisions for approval.
4. Hand the approved work to [implement](../implement/SKILL.md) for the baseline, code, verification, review and fixes.

At any stage, use [blast-radius](../blast-radius/SKILL.md) when a downstream risk remains open or new evidence reveals one. Carry the resulting regression check through to the final code.
