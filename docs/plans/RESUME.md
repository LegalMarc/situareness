# Continuation guide

## Current state

The project contains a Chrome room, an independent Home Assistant NWS integration, public NYC/DC examples, tests, packaging, and a source-research skill. HA defaults to shadow with both output gates false; public examples contain no private footprint, rules, or recipients. The room is not connected to HA health. Do not infer household deployment, real device delivery, or successful commissioning from local tests. Consult [validation](../reports/VALIDATION.md) for evidence rather than assuming a review or test was completed.

Start with the [supervisor handoff](HANDOFF.md) for the latest continuation state. `main` remains at `847d0e5`, which failed independent review. On `wip/supervisor-handoff-20261117`, Round 40 (`06da876`) passed independent **Gemini 4 Neon (high)** `standards` and **Gemini 4 Hydrogen (high)** `specification` reviews with zero findings (and Roadmap **S0** on `wip/s0-public-ci` `6b8de8b` passed independent **Gemini 4 Neon (high)** review with zero findings), while fresh blind **Gemini 4 Neon (xhigh)** `adversarial` reported 9 findings (`ADV-01`–`ADV-09`). Round 41 resolves all 9 adversarial findings (`ADV-01`–`ADV-09`) across `domain.py`, `collector.py`, `delivery.py`, and `__init__.py`, verified across `255` automated tests (`44` Node + `169` `-W error` / `-X dev` HA with zero slow-callback warnings + `7` skill + `13` real HA + `22` Chromium Playwright). Fresh `standards`, `spec`, and blind `adversarial` reviews on Round 41 remain pending (never invoke external non-Google CLIs without explicit user confirmation), after which `wip/s0-public-ci` will be rebased and landed alongside release sign-off. Keep household outputs disabled; no commissioning occurred.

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
