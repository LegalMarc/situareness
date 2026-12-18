# Continuation guide

## Current state

The project contains a Chrome room, an independent Home Assistant NWS integration, public NYC/DC examples, tests, packaging, and a source-research skill. HA defaults to shadow with both output gates false; public examples contain no private footprint, rules, or recipients. The room is not connected to HA health. Do not infer household deployment, real device delivery, or successful commissioning from local tests. Consult [validation](../reports/VALIDATION.md) for evidence rather than assuming a review or test was completed.

Start with the [supervisor handoff](HANDOFF.md) and [review record](../reports/REVIEW.md). On December 18, 2026, `wip/supervisor-handoff-20261117` completed Round 47–49 (`0a7d5a9`) and integrated approved S0 Public CI & hygiene gates (`eecc964`, ported from `wip/s0-public-ci` @ `c3877d9`). Combined checks passed `329` automated tests (`51` Node, `218` core HA + `14` S0 hygiene = `232` stdlib `-X dev -W error` tests, `7` skill, `26` Playwright, `13` actual-HA 2026.11.1), Ruff `0.15.12` (`18` files), `tools/check_public_hygiene.py`, deterministic ZIP packaging (`36b06b07...` extension, `604475a0...` HA), live smoke (`2026-12-18T21:40:28.815Z`), and local privacy scan (`issue_count: 0`). Stage 1 reviews on `0a7d5a9` passed (`std-neon-19` & `spec-hydro-19`: **PASS**), and blind Stage 2 (`adv-neon-11`) passed the Chrome extension, packaging, and privacy hygiene with `0` findings (**5th consecutive clean blind audit**), leaving `2` deferred HA-only multi-poll quarantine / 5,000-target overflow edge-case findings tracked in [review record](../reports/REVIEW.md). Ready for manual Chrome extension testing on Chrome 123+; `main` remains unchanged at `847d0e5`, `wip/s0-public-ci` remains at `c3877d9`, and household outputs remain disabled.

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
