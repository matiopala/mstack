# mstack

mstack is my personal collection of agent skills. I develop and maintain this
repo on my own, and only add and keep skills I actually use regularly in my
projects.

Some skills are copied or adapted from other people's work. `bro` and
`grill-me` are two examples. Sources are linked in [Credits](#credits).

The skills use the [Agent Skills](https://agentskills.io/) format. The installer
supports Codex, Pi, Claude Code, and Google Antigravity.

## What's here

| Skill | What I use it for |
| --- | --- |
| [`adr`](skills/adr/SKILL.md) | Keep track of important decisions, their reasoning, and later changes. |
| [`beautify`](skills/beautify/SKILL.md) | Run a dedicated clarity and modularity pass on working code without changing behavior. |
| [`blast-radius`](skills/blast-radius/SKILL.md) | Check what a change could break elsewhere, with concrete evidence and a plain-language explanation. |
| [`bro`](skills/bro/SKILL.md) | Get a simpler version of the previous answer. |
| [`catch-up`](skills/catch-up/SKILL.md) | Catch up on progress and pending decisions, with enough context to act. |
| [`code-review`](skills/code-review/SKILL.md) | Review a PR for proof it works, regression risks, and simple, maintainable code. |
| [`conventional-commits`](skills/conventional-commits/SKILL.md) | Prepare focused Git commits with clear Conventional Commit messages. |
| [`correct`](skills/correct/SKILL.md) | Turn a demonstrated engineering mistake into a repository fix and prove the check catches a recurrence. |
| [`create-verification-skill`](skills/create-verification-skill/SKILL.md) | Create reusable, project-local instructions for driving the real app and collecting proof. |
| [`crux`](skills/crux/SKILL.md) | Write the core edit myself while the agent finds the caller, sets up a runnable case, and probes my change. |
| [`decompose`](skills/decompose/SKILL.md) | Split a bigger design into human-reviewable tasks with explicit review lenses, dependencies, and proof of completion. |
| [`deep-plan`](skills/deep-plan/SKILL.md) | Plan a change whose approach depends on an uncertain assumption, carrying evidence between rounds. |
| [`deliver`](skills/deliver/SKILL.md) | Work through questions, research, planning, implementation, verification, and review and fixes. |
| [`design-review`](skills/design-review/SKILL.md) | Challenge a proposed solution and get concrete findings in plain language. |
| [`design-verification`](skills/design-verification/SKILL.md) | Design acceptance tests and identify missing assertions or human judgments. |
| [`go-deeper`](skills/go-deeper/SKILL.md) | Rewrite a task for greater depth, with primary material, specific methods, and independent evidence, without expanding scope. |
| [`grill-me`](skills/grill-me/SKILL.md) | Get interviewed about an idea, surface assumptions, and clarify what I actually want. |
| [`handoff`](skills/handoff/SKILL.md) | Pass the current work to a fresh agent with artifact references, verification status, and an exact next action. |
| [`implement`](skills/implement/SKILL.md) | Implement a defined change, verify it, and review and fix material issues before delivery. |
| [`in-your-own-words`](skills/in-your-own-words/SKILL.md) | Check the agent's understanding of my intent, constraints, and assumptions. |
| [`maintain-verification-skill`](skills/maintain-verification-skill/SKILL.md) | Check a project's verification instructions against source and live behavior, and fix drift. |
| [`method`](skills/method/SKILL.md) | Explicitly start or resume a durable task with approval gates, independent verification, and a local inspection dashboard. |
| [`plan`](skills/plan/SKILL.md) | Plan implementation and a test-first baseline against the accepted criteria. |
| [`product-spec`](skills/product-spec/SKILL.md) | Define the user problem, desired outcome, and what success looks like. |
| [`project-plan`](skills/project-plan/SKILL.md) | Shape an initial project plan with scope, milestones, dependencies, and the specs needed next. |
| [`prototype`](skills/prototype/SKILL.md) | Reach a concrete goal through a lightweight working prototype and checks suited to that goal. |
| [`research`](skills/research/SKILL.md) | Investigate specific software questions and identify constraints, regression risks, and verification options. |
| [`session-review`](skills/session-review/SKILL.md) | Learn from selected coding sessions and identify evidence-backed workflow improvements. |
| [`ship`](skills/ship/SKILL.md) | Explicitly invoked delivery workflow separating make-it-work, verification challenges, and a dedicated beautify pass. |
| [`show-me`](skills/show-me/SKILL.md) | Get a focused visual explanation. |
| [`tech-spec`](skills/tech-spec/SKILL.md) | Describe how a feature should work technically and how to prove it works. |
| [`uncomment`](skills/uncomment/SKILL.md) | Remove redundant comments and private docstrings while preserving contracts, rationale, and tool-consumed text. |

Use `prototype` to try an idea or answer a question through working code.
It iterates toward the goal and checks that outcome, without a mandatory
code-review loop or general production hardening. A latency or quality goal
still needs appropriate measurements or checks.

Invoke `$method` in Codex or `/method` in Claude Code for a self-contained, recorded workflow from an idea through
approved preparation, implementation, independent verification, human acceptance,
and recorded merge delivery. Method has its own instructions and controller; it
does not invoke or change the other workflow skills. Codex and Claude Code use
the same controller with fresh implementer/verifier agents and manual delivery. It requires
Python 3.9+ and Git on macOS/Linux, without additional runtime packages.

See [How Method works](docs/method.md) for a workflow diagram and a short explanation.

Method adopts a clean checkout or worktree and reuses an eligible branch.
Otherwise it creates a task branch. Durable
records live in `~/.local/share/method/` (override with `METHOD_HOME`), with a
locally ignored `.tasks/locator.json` connecting the workspace to its task. Its
read-only HTML dashboard shows tasks, approval state, artifact revisions,
requirements, plans, candidates, evidence, and history. Decisions stay in the
conversation. To inspect records directly:

```sh
python3 skills/method/scripts/method.py list
python3 skills/method/scripts/method.py serve
```

`serve` prints a loopback URL and runs until interrupted. See Method's
[command contracts](skills/method/references/records.md) for scripted operations,
recovery, and the distinction between recorded authorization and authenticated
human identity. Method is explicit-only in both hosts and installs independently:

```sh
./scripts/install --harness codex method
./scripts/install --harness claude method
```

Claude uses a registration-only subagent handshake, then resumes the returned
agent identity after Method records the run. See the
[host handoff instructions](skills/method/references/hosts.md). No Claude settings,
permission bypasses, additional worktrees, or separate task stores are required.

Use `implement` for a defined change. It owns implementation, verification,
code review, and fixes until the final evidence supports completion and no
material review findings remain. Straightforward, low-risk changes use labeled
self-review; a fresh reviewer is preferred when risk or complexity warrants one.
Explicit requests for independent review are honored, with any inability to
provide it disclosed.

For hands-on work, try `$crux on retry handling. I'll write the fix. Give me
a way to reproduce the bug, then try to break my change.` Use `/crux` in
Claude Code. You can invoke it midway through a task or for a single experiment.

`deliver` ties together `grill-me`, `research`, `design-verification`, `plan`,
and `implement` when the full workflow is wanted. It pauses for your approval
of the verification design and plan before writing tests or product code. It
inherits the implementation review loop. Each stage also works on its own. A
task record holds progress and evidence with links to the acceptance criteria
and tests. `deliver` uses `design-review` and `blast-radius` when the change
warrants them.

Invoke `$ship` in Codex or `/ship` in Claude Code and Antigravity for an
explicit-only delivery workflow alongside `deliver` and `implement`. After the
approval gate, it separates make-it-work, verification challenges (such as
mutation or property probes) plus time and memory complexity checks, a dedicated
`beautify` clarity pass, and `code-review`. Its stdlib-only Python 3.9+ helper
(`skills/ship/scripts/deliver.py`) stores baselines, input/check digests,
snapshots, mutation probes (`--restore-after`), child resource metrics
(`duration_ms`, `cpu_ms`, `peak_rss_kb`), and stage comparisons strictly outside
the target repository. Explicitly invoking swarm mode (`$ship swarm`,
`/ship swarm 4`, or `/ship swarm 4 fast`) runs `N` isolated parallel workers
(default `N=3`, worker and judge models defaulting to `inherit` and declared at
the approval gate), filters and anonymizes diffs via `deliver.py rank --blind`,
judges surviving candidates blindly, lands the winning snapshot with
`deliver.py restore`, and beautifies the winner.

Use `beautify` on its own (`$beautify` or `/beautify`) after tests pass to run a
focused clarity and modularity pass on a diff, branch, or selected files without
changing behavior. It applies seven Beck and Ousterhout lenses (using
`uncomment` for redundant prose), checks observable edge cases, reruns identical
checks, keeps edits only when the reader clearly benefits (a no-op is a good
result), and shows one concise snippet or before/after caller. `ship` delegates
its refinement pass to `beautify`.

`decompose` breaks larger specs into small, human-reviewable PR-sized tasks
centered on one independently defensible engineering decision each, with
verb-first human titles, open-ended review lenses (`Safety Net`, `Tidy`,
`Behavior`, `Migration`, `Perf`, `Ops`, `Spike`, `Cleanup`, `Mechanical`, or a
specific domain lens), a bounded five-gate adversarial critique loop
(`DELIVERS`, `ONE_THING`, `COLD_REVIEW`, `STOP_HERE`, `RISK_FIRST`), and a
stdlib Python 3.9+ helper (`skills/decompose/scripts/decompose.py`) that
deterministically validates DAG waves, implementation and verification
ownership, repo paths, declared write conflicts, and baseline recovery diffs,
renders Markdown/Mermaid plans while protecting manually edited task records
from silent overwrite, and emits `ship`-ready task briefs.

`project-plan` defines the overall project and its milestones before detailed
design. It covers initial planning and asks for missing estimates, deadlines,
or capacity only when needed to decide scope, sequencing, or feasibility. It
never proposes its own estimates or schedules. A larger project can move from
`project-plan` through `product-spec` and `tech-spec` where needed, then
`decompose` and `deliver`. Smaller changes can start with the relevant stage.
`plan` defines the implementation approach for a particular change.

Use `$deep-plan` on its own when investigating an assumption could change the
implementation plan. It borrows questions about primary evidence from `go-deeper`
and uses `plan` for verification design and the final plan. Its Python 3
helper prepares the brief and sourced findings for a fresh agent when available.
A run can finish after one round and allows up to three.

`design-verification` maps each accepted behavior to a test or missing
assertion. Design-only requests return that mapping in chat unless a document
is requested. Use the task or an existing specification for the expected
outcomes. Keep a separate verification plan when the contract needs one.
`plan`, `tech-spec`, and `decompose` reuse these decisions through replanning.

During delivery, write or select the test in the target repository's normal
suite and run it before product edits. Changed behavior should fail for the
intended reason. Preserved behavior should pass on both revisions. Run the
same test on the candidate. Fast tests can run on PRs. Environment-dependent
tests can run on demand with documented prerequisites. Link the runner output
and record skips, missing environments, or judgments that still need a person.

`code-review` checks implemented changes with one reviewer. It accepts
reproducible manual evidence and does not require rerunning supplied proof.
In the implementation loop, the reviewer reports findings and the implementing
agent owns fixes. A standalone review leaves code unchanged unless fixes are
also requested.

Use `create-verification-skill` to capture how to launch, drive, and verify a
project in a project-local `verify-<project>` skill. Point to test selectors
and document setup or human observations needed for a journey. Use
`maintain-verification-skill` for drift audits or requested upkeep. Audits report
findings; maintenance requests also authorize scoped instruction and harness
repairs. Product regressions are reported separately.
Neither is a mandatory delivery stage. `research`, `plan`, and `implement`
reuse an existing project verification skill when relevant; normal delivery
collects fresh evidence and updates affected recipes within scope, rather than
running a full maintenance audit. Recipes live in the project skill; observed
results belong in the task record or artifacts. Reviews still assess the
actual evidence, and prototypes may reuse recipes without requiring upkeep.

Use `session-review` when reviewing selected past sessions, not after every
task. It uses transcript and artifact evidence to recommend narrow improvements;
it does not automatically edit skills or project guidance.

## Credits

- `blast-radius` is adapted from
  [pstack's blast-radius](https://github.com/cursor/plugins/blob/main/pstack/skills/blast-radius/SKILL.md).
- `bro` is adapted from [backnotprop/bro](https://github.com/backnotprop/bro).
- `catch-up` is inspired by
  [pstack's ketchup](https://github.com/cursor/plugins/blob/main/pstack/skills/ketchup/SKILL.md).
- `correct` and `uncomment` adapt Lauren Tan's
  [correct](https://github.com/cursor/plugins/blob/main/pstack/skills/correct/SKILL.md) and
  [no-comments](https://github.com/cursor/plugins/blob/main/pstack/skills/no-comments/SKILL.md).
- `create-verification-skill` and `maintain-verification-skill` are adapted from
  [pstack's creation](https://github.com/cursor/plugins/blob/main/pstack/skills/create-verification-skill/SKILL.md)
  and [maintenance](https://github.com/cursor/plugins/blob/main/pstack/skills/maintain-verification-skill/SKILL.md)
  skills, with their MIT license preserved in each skill directory.
- `go-deeper` draws on the user's prompt and the user-choice guidance in
  [pstack's sharpen](https://github.com/cursor/plugins/blob/main/pstack/skills/sharpen/SKILL.md).
- `grill-me` is adapted from
  [Matt Pocock's original skill](https://github.com/mattpocock/skills/blob/a6bdfd9fed6c17d21b306aeb7ff6a0de8b72ef3c/grill-me/SKILL.md).
- `handoff` is adapted from
  [Matt Pocock's handoff](https://github.com/mattpocock/skills/blob/0f5e033ebc47b142f5ffa56a582ede6d9d9bada3/skills/productivity/handoff/SKILL.md),
  with its [MIT license](skills/handoff/LICENSE) preserved.
- `in-your-own-words` is adapted from
  [pstack's in-your-own-words](https://github.com/cursor/plugins/blob/main/pstack/skills/in-your-own-words/SKILL.md),
  with its [MIT license](skills/in-your-own-words/LICENSE) preserved.
- `show-me` is inspired by [HumanLayer's show-me](https://github.com/humanlayer/skills/tree/main/plugins/show-me).
- `deliver` and its extracted `research`, `plan`, and `implement` stages draw on
  [HumanLayer's research-plan-implement workflow](https://github.com/humanlayer/humanlayer/tree/main/.claude/commands).
  The interview stage uses `grill-me`. Flow tracing, debugging, and verification
  also borrow from [pstack](https://github.com/cursor/plugins/tree/main/pstack).
- `code-review` and `design-review` adapt the review approach from
  [pstack's interrogate](https://github.com/cursor/plugins/blob/main/pstack/skills/interrogate/SKILL.md).
  `code-review` also draws on
  [Armin Ronacher's Pi review extension](https://github.com/mitsuhiko/agent-stuff/blob/main/extensions/review.ts)
  for finding criteria, hidden-failure checks, and informational human notices.

## Install

Clone the repository and install the skills:

```sh
git clone https://github.com/matiopala/mstack.git
cd mstack
./scripts/install
```

By default, this creates symbolic links for every skill in:

- `~/.agents/skills` for Codex and Pi
- `~/.claude/skills` for Claude Code
- `~/.gemini/config/skills` for Antigravity ([Google's discovery guide](https://antigravity.google/docs/customization-discovery/))

To see the installed skills in Antigravity, open **Customizations → Installed**
in the app or run `/skills` in the CLI.

The links point to this clone, so edits and pulls update the installed skill
files too. To update an existing installation:

```sh
git pull --ff-only
./scripts/install
```

Run these commands from this clone. Pulling updates skills already linked here;
rerunning the installer adds new skills and skips existing matching links.

To install for just one tool:

```sh
./scripts/install --harness codex
./scripts/install --harness pi
./scripts/install --harness claude
./scripts/install --harness antigravity
```

Or pick individual skills:

```sh
./scripts/install conventional-commits
```

Installing `deliver` includes `grill-me`, `research`, `design-verification`,
`plan`, and `implement`.
It also includes `design-review`, `blast-radius`, and `code-review`.
Installing `ship` includes `grill-me`, `research`, `design-verification`,
`plan`, `design-review`, `blast-radius`, `code-review`, `adr`, `correct`,
`beautify`, and `uncomment` (leaving `deliver` and `implement` untouched).
Installing `beautify` includes `correct` and `uncomment`.
Installing `implement` includes `code-review`.
Installing `deep-plan` includes `plan`, `design-verification`, and `adr`.
Installing `plan`, `tech-spec`, or `decompose` includes `design-verification`.
`research`, `plan`, and `implement`, along with `project-plan`, `product-spec`,
`tech-spec`, and `decompose`, consult relevant existing decision records and load
`adr` only when a consequential choice warrants creating or revising one.
Installing those workflows or `deliver` includes `adr` so it is available when
needed. `grill-me` records ADRs only when explicitly requested and does not
install `adr` automatically; install it separately when needed.

`crux`, `prototype`, `session-review`, `blast-radius`, `code-review`, `design-review`,
`design-verification`, `create-verification-skill`, and
`maintain-verification-skill` have no companion dependencies.
`create-verification-skill` and `maintain-verification-skill` are installed
independently; workflow discovery hooks do not add them as companions.
Generated project verification skills stay in their projects, not this collection.
Reviews explain their findings directly in
plain language; `bro` remains available for standalone simplification requests.
If you copy workflow folders manually, include their companions too. Rerunning
the installer does not remove previously installed skills.

The installer checks all selected skills and destinations before creating links.
If this initial check finds a conflict, it reports the conflicts and leaves the
installation unchanged. It refuses to replace existing files or links that point
elsewhere. For a copied skill directory or a link to another clone, move the old entry
outside the skills directory before reinstalling. Preserve any local edits you
want to keep.
Use `AGENTS_SKILLS_DIR`, `CLAUDE_SKILLS_DIR`, or `ANTIGRAVITY_SKILLS_DIR` to
override the corresponding directory for installation and removal.

## Uninstall

```sh
./scripts/uninstall
```

The uninstaller removes only links that point to skills in this clone. It does
not delete skill contents or unrelated installations.

## Editing skills

Each skill lives in `skills/<skill-name>/SKILL.md`. Any supporting scripts,
references, or assets stay in the same folder. I keep the shared instructions
compatible across tools wherever possible.

Set up the validation dependencies once:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
```

After editing, run:

```sh
.venv/bin/python scripts/validate
.venv/bin/python -m unittest discover -s tests -v
```

The validator parses YAML frontmatter and checks skill names and required
metadata. The tests cover validation and installation behavior in temporary
directories.

[Behavioral evaluations](evals/README.md) exercise the workflows in isolated
agent sessions. They assess outcomes and tool traces, not exact response wording.
Run relevant cases when changing workflow behavior and record live-agent results
separately from deterministic tooling CI.

## License

Licensed under the [Apache License 2.0](LICENSE), except for these MIT-licensed
adaptations:

- [`handoff`](skills/handoff/LICENSE)
- [`correct`](skills/correct/LICENSE)
- [`uncomment`](skills/uncomment/LICENSE)
- [`in-your-own-words`](skills/in-your-own-words/LICENSE)
- [`create-verification-skill`](skills/create-verification-skill/LICENSE)
- [`maintain-verification-skill`](skills/maintain-verification-skill/LICENSE)
