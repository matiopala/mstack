---
name: design-verification
description: Design acceptance and regression tests for a defined change. Identify observable outcomes, reusable repository tests, missing assertions, and any human judgments.
---

Translate the task into observable pass/fail conditions before choosing an implementation. Derive expected behavior from the brief, an accepted decision or a compatibility requirement. Clarify ambiguity that would change the verdict.

Cover material success, failure and compatibility cases. Give the starting state, action through the affected entry point, and assertion that decides the outcome, including required side effects. Name the existing repository test that asserts it or the missing assertion and where it belongs. Choose an assertion that rejects a plausible wrong result and accepts other valid implementations. Match exact wording, order, storage bytes or timing only when the agreed behavior requires it.

Choose the narrowest test in the normal suite that exercises the affected boundary. Control inputs such as the clock or starting data. When several outcomes are valid, assert their shared guarantee. Use a fresh read for persistence and a measurable threshold for a performance requirement. Identify what runs on a PR, prerequisites for on-demand checks and what any substitute covers. For human judgment, identify who should try what and what they should assess.

A small task can fit in one sentence and a test reference. Give scenarios stable IDs when other artifacts reference them. Preserve those IDs and required outcomes through replanning. Investigate a failing assertion before changing its expectation. Record the source and reason for a correction or changed requirement. A design-only request ends with the mapping in chat or the requested artifact. Mark untried commands as proposed and record results with the run.
