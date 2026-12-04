# Remote continuation prompt

Copy the prompt below into a new coding chat. It requires only the public repository; ignored local evidence and private household configuration are not prerequisites.

```text
Continue supervising Situareness from https://github.com/LegalMarc/situareness.

Clone/fetch the repository and check out origin/wip/supervisor-handoff-20261117. Preserve existing work if a checkout already exists. Read AGENTS.md, docs/INDEX.md, docs/plans/HANDOFF.md, docs/plans/RESUME.md, docs/CONTEXT.md, docs/spec/o3-mvp.md, docs/reference/cap-cancellation.md, docs/reports/REVIEW.md, docs/reports/VALIDATION.md, and docs/plans/primary-source-roadmap.md before making changes.

Current branch state:
- Separate S0 (`origin/wip/s0-public-ci` at `c3877d9c59dcd55d08774cefa9a3f21d6fc6ff0b`) is complete and independently reviewed: 14 hygiene unit tests (`-X dev -W error`), Ruff `0.15.12`, `tools/check_public_hygiene.py`, and independent S0 review (`s0-rev-4`, Claude Opus 5.5 medium: PASS). Preserve it on `wip/s0-public-ci` and integrate it only after core release gates pass. Do NOT advance roadmap S1 before S0/core release gates pass.
- Core Round 44b on `origin/wip/supervisor-handoff-20261117` (`42ba488443076eb98f83b3c1ad5385a73cff41e2`, building on HA Commit A `edf340b` and Browser Commit B `fb8920e`, plus follow-up docs checkpoint) repaired `ADV-43C-01`–`ADV-43C-03` + `STD-44-01`, added the Chrome room two-state light/dark toggle (`theme-init.js`, `room.css` `light-dark()`, `room.js`), and added low-noise `Alerts & significant` / `News & context` (deduplicated BBC) / `All (raw)` views + USGS `magnitude` (`normalize.js`, `helpers.mjs`). It passed Ruff lint/format, all 293 automated tests (50 Node, 199 stdlib `-X dev -W error` HA, 7 skill, 24 Playwright, 13 actual-HA 2026.11.1), deterministic ZIP packaging (`44b06b48...` extension, `4c019b22...` HA), anonymous live Playwright smoke (`2026-12-04T21:16:00.360Z`), local privacy scan (`issue_count: 0`), and Stage 1 reviews (`std-neon-13` & `spec-hydro-13`: PASS), while fresh blind adversarial review (`adv-neon-6`, Gemini 4 Neon high) returned FAIL with 7 newly reproduced findings (`ADV-44B-01`–`ADV-44B-07`: 3 High, 3 Medium, 1 Low-Medium across HA outbox/collector/reconcile and Chrome 116–122 `light-dark()` fallback, `QuotaExceededError` toggle lock, and equal-timestamp BBC `Cached · source unavailable` tie-breaking, detailed in `docs/reports/REVIEW.md`). Repair `ADV-44B-01`–`ADV-44B-07` next in Round 45.

Own planning, integration, tests and Git. Complete fresh independent Standards, Specification, and blind Adversarial reviews (excluding prior reports/handoffs from the blind adversarial snapshot/diff) within the same internal model family/provider when available without invoking external CLIs without explicit authorization, and record exact candidate SHAs, test counts, models, and effort. Before S0 integration or any merge to `main`, verify that all required core and S0 release gates hold cleanly on the final immutable commit.

Keep all household outputs disabled, both live gates false in public defaults, private resources ignored, and `main` unchanged at `847d0e5`. No audible devices, private deployment, or commissioning are authorized. Push accurately labeled checkpoints to `wip/supervisor-handoff-20261117` after inspecting staged diffs and publication history, and report when pushed.
```
