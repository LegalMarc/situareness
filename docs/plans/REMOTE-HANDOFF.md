# Remote continuation prompt

Copy the prompt below into a new coding chat. It requires only the public repository; ignored local evidence and private household configuration are not prerequisites.

```text
Continue supervising Situareness from https://github.com/LegalMarc/situareness.

Clone/fetch the repository and check out origin/wip/supervisor-handoff-20261117. Preserve existing work if a checkout already exists. Read AGENTS.md, docs/INDEX.md, docs/plans/HANDOFF.md, docs/plans/RESUME.md, docs/CONTEXT.md, docs/spec/o3-mvp.md, docs/reference/cap-cancellation.md, docs/reports/REVIEW.md, docs/reports/VALIDATION.md, and docs/plans/primary-source-roadmap.md before making changes.

Current branch state:
- `origin/wip/supervisor-handoff-20261117` includes core Round 49 (`0a7d5a9ee7035a9aff2d55bdcb3808fe5dff3f71`) and integrated S0 Public CI & hygiene gate (`eecc9640e409bfe83667bf5abb8dad599e5bbdf6`, ported from `origin/wip/s0-public-ci` @ `c3877d9c59dcd55d08774cefa9a3f21d6fc6ff0b`, which remains intact on its branch).
- Verified state: `329` automated tests (`51` Node, `218` core HA + `14` S0 hygiene = `232` stdlib `-X dev -W error` tests, `7` skill, `26` Playwright, `13` actual-HA 2026.11.1), Ruff `0.15.12` (`18` files), `tools/check_public_hygiene.py` PASS (`80` tracked files clean), deterministic ZIP packaging (`36b06b07...` extension, `604475a0...` HA), anonymous live Playwright smoke (`2026-12-18T21:40:28.815Z`), and local privacy scan (`issue_count: 0`).
- Reviews: Round 49 (`0a7d5a9`) passed Stage 1 (`std-neon-19` & `spec-hydro-19`: PASS). Blind Stage 2 (`adv-neon-11`) passed the Chrome Extension MV3 room, packaging, and privacy hygiene with `0` findings (5th consecutive clean blind audit) and logged `2` deferred HA-only multi-poll quarantine / 5,000-target overflow edge-case findings (see `docs/reports/REVIEW.md`).
- Ready for manual Chrome extension testing on Chrome 123+. Address the `2` deferred HA edge-case items before enabling live HA outputs, or merge to `main` / advance Roadmap S1–S2 per user authorization. Keep `main` unchanged at `847d0e5` until explicitly authorized.

Own planning, integration, tests and Git. Complete fresh independent Standards, Specification, and blind Adversarial reviews (excluding prior reports/handoffs from the blind adversarial snapshot/diff) within the same internal model family/provider when available without invoking external CLIs without explicit authorization, and record exact candidate SHAs, test counts, models, and effort. Before S0 integration or any merge to `main`, verify that all required core and S0 release gates hold cleanly on the final immutable commit.

Keep all household outputs disabled, both live gates false in public defaults, private resources ignored, and `main` unchanged at `847d0e5`. No audible devices, private deployment, or commissioning are authorized. Push accurately labeled checkpoints to `wip/supervisor-handoff-20261117` after inspecting staged diffs and publication history, and report when pushed.
```
