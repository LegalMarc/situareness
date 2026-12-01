# Continuation guide

## Current state

The project contains a Chrome room, an independent Home Assistant NWS integration, public NYC/DC examples, tests, packaging, and a source-research skill. HA defaults to shadow with both output gates false; public examples contain no private footprint, rules, or recipients. The room is not connected to HA health. Do not infer household deployment, real device delivery, or successful commissioning from local tests. Consult [validation](../reports/VALIDATION.md) for evidence rather than assuming a review or test was completed.

Start with the [supervisor handoff](HANDOFF.md) and [review record](../reports/REVIEW.md). Separate S0 (`wip/s0-public-ci` @ `c3877d9`) passed `14` unit tests (`-X dev -W error`), Ruff, `check_public_hygiene.py`, and independent S0 review (`s0-rev-4`, Claude Opus 5.5 medium: **Verdict: PASS**). Core Round 43 (`wip/supervisor-handoff-20261117` @ `fb9f8b5`) repaired `ADV-42D-02`–`ADV-42D-06` cleanly and passed Ruff lint/format, `281` automated tests (`45` Node, `194` stdlib `-X dev -W error` HA, `7` skill, `22` Playwright, `13` actual-HA 2026.11.1), deterministic packaging, live smoke (`2026-12-01T17:43:03.658Z`), privacy scan (`issue_count: 0`), and Specification review (`spec-hydro-9`, Gemini 4 Hydrogen high: **PASS**), while Standards review (`std-neon-9`, Gemini 4 Neon high) returned **FAIL** with `3` findings (`STD-43-01` High regression in `domain.py:552-575, 642-676`, `STD-43-02` Medium vacuous test, `STD-43-03` Low Poll 4 `activate=True` mask). Repair `STD-43-01`–`STD-43-03`, re-verify, and complete fresh `standards`, `specification`, and blind `adversarial` reviews before S0 integration or `main` merge (`847d0e5` unchanged, household outputs disabled).

## Read first

Read [the index](../INDEX.md), [context](../CONTEXT.md), [the current contract](../spec/o3-mvp.md), [the HA guide](../ha/README.md), and [the primary-source roadmap](primary-source-roadmap.md). The catalog at `config/source-catalog.example.json` is research data, not a runtime input. The local [source skill](../../skills/situareness-sources/SKILL.md) describes catalog research and supported configuration changes.

## Verification

From the project root:

```sh
npm ci
npx playwright install chromium
npm run check
npm run test:browser
python3 -W error -m unittest discover -s tests/ha -p 'test_*.py'
ruff check custom_components/situareness tests/ha tools/package.py
ruff format --check custom_components/situareness tests/ha tools/package.py
npm run package
```

The optional actual-HA tests require the isolated environment in [the HA guide](../ha/README.md); run `npm run test:ha:real` once it is prepared. Tests do not establish real device delivery. Keep `ignored-resources/private-config/room.json` and `ignored-resources/private-config/home-assistant.json` local; HA reads the latter only after it is copied privately to `<config>/situareness.json`.

## Remaining work

Prioritize the [primary-source roadmap](primary-source-roadmap.md): the catalog is not a source engine and unsupported feeds need adapters, validated contracts, and tests. Build an authenticated HA health bridge only with an appropriate design. Separately commission private footprints, rules, phone and speaker targets, and failure behavior before enabling either live gate. Horn control is not implemented. O4 managed compute is a future alternative. Do not claim an independent review was completed without its actual evidence.
