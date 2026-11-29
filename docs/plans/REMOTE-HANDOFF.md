# Remote continuation prompt

Copy the prompt below into a new coding chat. It requires only the public repository; ignored local evidence and private household configuration are not prerequisites.

```text
Continue supervising Situareness from https://github.com/LegalMarc/situareness.

Clone/fetch the repository and check out origin/wip/supervisor-handoff-20261117. Preserve existing work if a checkout already exists. Read AGENTS.md, docs/INDEX.md, docs/plans/HANDOFF.md, docs/plans/RESUME.md, docs/CONTEXT.md, docs/spec/o3-mvp.md, docs/reference/cap-cancellation.md, docs/reports/REVIEW.md, docs/reports/VALIDATION.md, and docs/plans/primary-source-roadmap.md before making changes.

Current branch state:
- Separate S0 (`origin/wip/s0-public-ci` at `c3877d9c59dcd55d08774cefa9a3f21d6fc6ff0b`) is complete and independently reviewed: 14 hygiene unit tests (`-X dev -W error`), Ruff `0.15.12`, `tools/check_public_hygiene.py`, and independent S0 review (`s0-rev-4`, Claude Opus 5.5 medium: PASS). Preserve it on `wip/s0-public-ci` and integrate it only after core release gates pass. Do NOT advance roadmap S1 before S0/core release gates pass.
- Core Round 42b runtime code (`02602adb2cad3d04815e8082d483921dce128ed6`) passed 268 automated tests (45 Node, 181 stdlib `-X dev -W error` HA, 7 skill, 22 Playwright, 13 actual-HA 2026.11.1), Ruff lint/format, deterministic ZIP packaging, anonymous live smoke, and privacy scan, and passed independent Standards (`std-opus-9`, Claude Opus 5.5 medium: PASS) and Specification (`spec-opus-9`, Claude Opus 5.5 medium: PASS) reviews.
- Fresh blind Adversarial review (`adv-opus-2`, Gemini 4 Neon high) reproduced one single Medium finding (`ADV-42B-01`) with zero defects across all 8 other probed areas:
  - `custom_components/situareness/collector.py:288-321, 322-362`: When a normalized `Actual Cancel` with unrecoverable references (`not _cancel_refs_recoverable(event)`) or 5,000-ID poll overflow (`not fits` or `eid in overflowed_ids`) collides with an earlier feature sharing `id`, the normalized-collision branches set `state["conflicting_cancellation"] = True` and `continue` without setting `state["uncertain_cancellation"] = True` (unlike lines 195-201, 219-225, 272-278, and 365). Output stays fail-closed via `conflicting_cancellation`, but same-reason `acknowledge_rejected` re-latching for `malformed_cancellation` becomes page/feature-order dependent.

Own planning, integration, tests and Git. Repair `ADV-42B-01` in `custom_components/situareness/collector.py` plus order-invariance regression tests in `tests/ha/`, rerun the complete sequential verification gates (static/Node/HA `-X dev -W error`/skill/Playwright/actual-HA, Ruff lint/format, deterministic packaging x2, anonymous live smoke, privacy checks), and obtain completed fresh independent Standards, Specification, and blind Adversarial reviews (excluding prior reports/handoffs from the blind adversarial snapshot/diff) within the same internal model family/provider when available without invoking external CLIs without explicit authorization. Record exact candidate SHAs, test counts, models, and effort.

Keep all household outputs disabled, both live gates false in public defaults, private resources ignored, and `main` unchanged at `847d0e5`. No audible devices, private deployment, or commissioning are authorized. Push accurately labeled checkpoints to `wip/supervisor-handoff-20261117` after inspecting staged diffs and publication history, and report when pushed.
```
