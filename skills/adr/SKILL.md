---
name: adr
description: Create and maintain decision records for consequential product, architecture, and implementation choices. Use when asked to document decisions or when a development workflow calls for durable decision capture.
---

Record one independently reconsiderable decision when explicitly requested, required by the project, useful across features, or worth its own revision history. Follow amendment and supersession links to find the current decision. Keep feature-local reasoning in the existing task or spec when that is enough. Leave unrelated questions open.

Follow project conventions. Otherwise use `docs/adr/NNNN-short-title.md` and update `docs/adr/README.md`. Record status, date, context, choice, scope, rationale, consequences and genuine open questions. Link the source and alternatives actually considered.

Mark a decision accepted only when the user explicitly chose it, approved it or delegated that choice. Record the basis. Otherwise mark it proposed. Revise proposals in place and mark declined choices rejected. Correct an accepted record in place only when its meaning stays the same. Put substantive changes in a new linked record. A proposed replacement leaves the current decision in force. An accepted full replacement supersedes it and links both ways. For an accepted partial amendment, link both records, identify exactly what changed and keep the remaining scope accepted.

Capture qualifying decisions as they arise and honor discussion-only requests. Update the index and affected spec or task links. Approval records agreement. Implementation authorization and verification come from their respective workflow steps.
