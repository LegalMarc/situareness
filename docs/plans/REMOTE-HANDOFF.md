# Remote continuation prompt

Copy the prompt below into a new coding chat. It requires only the public repository; ignored local evidence and private household configuration are not prerequisites.

```text
Continue supervising Situareness from https://github.com/LegalMarc/situareness.

Clone/fetch the repository and check out origin/wip/supervisor-handoff-20261117. Preserve existing work if a checkout already exists. Read AGENTS.md, docs/INDEX.md, docs/plans/HANDOFF.md, docs/plans/RESUME.md, docs/CONTEXT.md, docs/spec/o3-mvp.md, docs/reference/cap-cancellation.md, docs/reports/REVIEW.md, docs/reports/VALIDATION.md, and docs/plans/primary-source-roadmap.md before making changes.

Current branch state:
- Separate S0 (`origin/wip/s0-public-ci` at `c3877d9c59dcd55d08774cefa9a3f21d6fc6ff0b`) is complete and independently reviewed: 14 hygiene unit tests (`-X dev -W error`), Ruff `0.15.12`, `tools/check_public_hygiene.py`, and independent S0 review (`s0-rev-4`, Claude Opus 5.5 medium: PASS). Preserve it on `wip/s0-public-ci` and integrate it only after core release gates pass. Do NOT advance roadmap S1 before S0/core release gates pass.
- Core Round 43 on `origin/wip/supervisor-handoff-20261117` (`fb9f8b59eced21d57cc780d9d03bd1cf208644df`, plus follow-up docs checkpoint) repaired `ADV-42D-02`–`ADV-42D-06` cleanly and passed Ruff lint/format, all 281 automated tests (45 Node, 194 stdlib `-X dev -W error` HA, 7 skill, 22 Playwright, 13 actual-HA 2026.11.1), deterministic ZIP packaging, anonymous live smoke (`2026-12-01T17:43:03.658Z`), local privacy scan (`issue_count: 0`), and Stage 1 Specification review (`spec-hydro-9`, Gemini 4 Hydrogen high: PASS), while Stage 1 Standards review (`std-neon-9`, Gemini 4 Neon high) returned FAIL with 3 findings (`STD-43-01` High regression in `domain.py:552-575, 642-676`, `STD-43-02` Medium vacuous test in `tests/ha/test_domain.py:2979-3018`, `STD-43-03` Low Poll 4 `activate=True` mask in `tests/ha/test_domain.py:3059-3068`, detailed in `docs/reports/REVIEW.md`). Stage 2 blind adversarial review did not run. Repair `STD-43-01`–`STD-43-03` next.

Own planning, integration, tests and Git. Complete fresh independent Standards, Specification, and blind Adversarial reviews (excluding prior reports/handoffs from the blind adversarial snapshot/diff) within the same internal model family/provider when available without invoking external CLIs without explicit authorization, and record exact candidate SHAs, test counts, models, and effort. Before S0 integration or any merge to `main`, verify that all required core and S0 release gates hold cleanly on the final immutable commit.

Keep all household outputs disabled, both live gates false in public defaults, private resources ignored, and `main` unchanged at `847d0e5`. No audible devices, private deployment, or commissioning are authorized. Push accurately labeled checkpoints to `wip/supervisor-handoff-20261117` after inspecting staged diffs and publication history, and report when pushed.
```
