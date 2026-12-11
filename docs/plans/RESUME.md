# Continuation guide

## Current state

The project contains a Chrome room, an independent Home Assistant NWS integration, public NYC/DC examples, CI/public-hygiene tooling, tests, packaging, and a source-research skill. HA defaults to shadow with both output gates false; public examples contain no private footprint, rules, or recipients. The room is not connected to HA health. Do not infer household deployment, real device delivery, or successful commissioning from local tests. Consult [validation](../reports/VALIDATION.md) for evidence rather than assuming a review or test was completed.

Start with the [supervisor handoff](HANDOFF.md) and [review record](../reports/REVIEW.md). **Waves 1–3 are complete** on `wip/burn-down-20261209`:
- **Wave 3 (`3a83dd8` — `S3`, `S4`, `S5`)**: Stage 1 and fresh blind Stage 2 **`PASS`**; `366` automated checks (stdlib HA suite verified with bare system Python); see [validation](../reports/VALIDATION.md). Next: **Wave 4 (`S6`)**.
- **Wave 2 (`4fdab87` — `S1` & `S2`)**: Cleared independent Stage 1 (`Standards Reviewer (Wave 2 R2)` & `Specification Reviewer (Wave 2 R2)`: **`Verdict: PASS`**) and fresh strictly-blind Stage 2 (`Blind Adversarial Auditor (Wave 2 R2)`: **`Verdict: PASS`**) with `0` unresolved findings. Passed `python3 tools/check_public_hygiene.py`, Ruff lint/format (`17` files), `346` automated tests (`57` Node, `242` stdlib `-X dev -W error` HA, `7` skill, `27` Playwright, `13` actual-HA 2026.11.1), deterministic ZIP packaging (`aae560bc...` extension `18` files, `802fffe9...` HA `13` files), live read-only smoke (`2026-12-10T22:58:15.669Z`), observational freshness sample (`docs/reports/FRESHNESS.md`), and privacy scan (`issue_count: 0`).
- Physical HA commissioning and real recipient delivery remain uncommissioned (`live_enabled: false`, `commissioning_passed: false`). Next work starts **Wave 3 (`S3` + `S4`/`S5`)** in [primary-source-roadmap.md](primary-source-roadmap.md).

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
