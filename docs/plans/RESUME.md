# Continuation guide

## Current state

The project contains a Chrome room, an independent Home Assistant NWS integration, public NYC/DC examples, tests, packaging, and a source-research skill. HA defaults to shadow with both output gates false; public examples contain no private footprint, rules, or recipients. The room is not connected to HA health. Do not infer household deployment, real device delivery, or successful commissioning from local tests. Consult [validation](../reports/VALIDATION.md) for evidence rather than assuming a review or test was completed.

Start with the [supervisor handoff](HANDOFF.md) and [review record](../reports/REVIEW.md). Separate S0 (`wip/s0-public-ci` @ `c3877d9`) passed `14` unit tests (`-X dev -W error`), Ruff, `check_public_hygiene.py`, and independent S0 review (`s0-rev-4`, Claude Opus 5.5 medium: **Verdict: PASS**). Core Round 43c (`wip/supervisor-handoff-20261117` @ `6a9fb2a`) resolved `STD-43B-01`, passed Ruff lint/format, `282` automated tests (`45` Node, `195` stdlib `-X dev -W error` HA, `7` skill, `22` Playwright, `13` actual-HA 2026.11.1), deterministic packaging, live Playwright smoke (`2026-12-01T20:14:22.428Z`), privacy scan (`issue_count: 0`), and Stage 1 reviews (`std-neon-11` Gemini 4 Neon medium & `spec-hydro-11` Gemini 4 Hydrogen medium: **PASS**), while fresh blind adversarial review (`adv-neon-5`, Gemini 4 Neon high) returned **FAIL** with `3` reproduced High HA findings (`ADV-43C-01`–`ADV-43C-03` in `domain.py:1414-1420` and `__init__.py:494-525, 690-702`). The independent Chrome extension passed Playwright, live smoke, packaging, and blind MV3 review cleanly; repair `ADV-43C-01`–`ADV-43C-03`, re-verify, and complete fresh reviews before S0 integration or `main` merge (`847d0e5` unchanged, household outputs disabled).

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
