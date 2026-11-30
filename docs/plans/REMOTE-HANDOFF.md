# Remote continuation prompt

Copy the prompt below into a new coding chat. It requires only the public repository; ignored local evidence and private household configuration are not prerequisites.

```text
Continue supervising Situareness from https://github.com/LegalMarc/situareness.

Clone/fetch the repository and check out origin/wip/supervisor-handoff-20261117. Preserve existing work if a checkout already exists. Read AGENTS.md, docs/INDEX.md, docs/plans/HANDOFF.md, docs/plans/RESUME.md, docs/CONTEXT.md, docs/spec/o3-mvp.md, docs/reference/cap-cancellation.md, docs/reports/REVIEW.md, docs/reports/VALIDATION.md, and docs/plans/primary-source-roadmap.md before making changes.

Current branch state:
- Separate S0 (`origin/wip/s0-public-ci` at `c3877d9c59dcd55d08774cefa9a3f21d6fc6ff0b`) is complete and independently reviewed: 14 hygiene unit tests (`-X dev -W error`), Ruff `0.15.12`, `tools/check_public_hygiene.py`, and independent S0 review (`s0-rev-4`, Claude Opus 5.5 medium: PASS). Preserve it on `wip/s0-public-ci` and integrate it only after core release gates pass. Do NOT advance roadmap S1 before S0/core release gates pass.
- Core Round 42d on `origin/wip/supervisor-handoff-20261117` (`e04d2e54989f5b0483c2c97d5507a9cb9a9549c4`, plus follow-up docs checkpoint) passed Ruff lint/format, all 270 automated tests (45 Node, 183 stdlib `-X dev -W error` HA, 7 skill, 22 Playwright, 13 actual-HA 2026.11.1), deterministic ZIP packaging, anonymous live smoke (`2026-11-30T15:55:06.059Z`), local privacy scan (`issue_count: 0`), and Stage 1 reviews (`std-opus-11` & `spec-opus-11`, Claude Opus 5.5 medium: PASS), while fresh blind adversarial review (`adv-opus-3`, Gemini 4 Neon XHigh after `claude-opus-5-5-medium` 429) returned FAIL with 6 deterministically reproduced findings (`ADV-42D-01`–`ADV-42D-06` in `custom_components/situareness/domain.py`, `collector.py`, and `__init__.py`, detailed in `docs/reports/REVIEW.md`). Repair those 6 findings next.

Own planning, integration, tests and Git. Complete fresh independent Standards, Specification, and blind Adversarial reviews (excluding prior reports/handoffs from the blind adversarial snapshot/diff) within the same internal model family/provider when available without invoking external CLIs without explicit authorization, and record exact candidate SHAs, test counts, models, and effort. Before S0 integration or any merge to `main`, verify that all required core and S0 release gates hold cleanly on the final immutable commit.

Keep all household outputs disabled, both live gates false in public defaults, private resources ignored, and `main` unchanged at `847d0e5`. No audible devices, private deployment, or commissioning are authorized. Push accurately labeled checkpoints to `wip/supervisor-handoff-20261117` after inspecting staged diffs and publication history, and report when pushed.
```
