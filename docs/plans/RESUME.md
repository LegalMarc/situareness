# Continuation guide

## Current state

The project contains a Chrome room, an independent Home Assistant NWS integration, public NYC/DC examples, CI/public-hygiene tooling, tests, packaging, and a source-research skill. HA defaults to shadow (`live_enabled: false`, `commissioning_passed: false`); the room defaults `live_actions_enabled: false` and displays HA status as **not connected** unless an optional read-only HA health bridge (`extension/lib/ha-bridge.js`) is explicitly enabled locally; public examples contain no private footprint, rules, credentials, or recipients. Do not infer household deployment, real device delivery, or successful physical commissioning from local automated tests. Consult [validation](../reports/VALIDATION.md) for evidence rather than assuming a review or test was completed.

Start with the [supervisor handoff](HANDOFF.md) and [review record](../reports/REVIEW.md). **Waves 1–4 (`S0`–`S6`) are complete and approved** on `wip/burn-down-20261209`:
- **Wave 4 (`aee5a2d` — `S6`)**: Stage 1 (`Standards Reviewer (Wave 4)`, `Specification Reviewer (Wave 4)`) and fresh strictly-blind Stage 2 (`Blind Adversarial Auditor (Wave 4)`) all returned **`Verdict: PASS`** (`0` unresolved findings); `399` automated tests (`76` Node, `273` stdlib `-X dev -W error` HA on bare system Python, `7` skill, `29` Playwright, `14` actual-HA 2026.11.1), Ruff clean (`22` Python files), deterministic ZIPs (`46e61b6d...` ext `19` files, `960f32cc...` HA `17` files), live read-only smoke, public hygiene (`102` tracked files, `26` index links), and privacy scan (`issue_count: 0`); see [validation](../reports/VALIDATION.md).
- **Wave 3 (`3a83dd8` — `S3`, `S4`, `S5`)**: Stage 1 and fresh blind Stage 2 **`PASS`**; `366` automated checks; see [validation](../reports/VALIDATION.md).
- **Wave 2 (`4fdab87` — `S1` & `S2`)**: Stage 1 and fresh blind Stage 2 **`PASS`**; `346` automated tests.
- Physical HA household commissioning and live device delivery remain separate from software verification (`live_enabled: false`, `commissioning_passed: false`, `live_actions_enabled: false`).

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

Software packages `S0` through `S6` in [the primary-source roadmap](primary-source-roadmap.md) are implemented, verified, and reviewed with zero open software findings. Remaining operational/future items: configure private household footprints, rules, phone/speaker targets, and sustained shadow observation locally (never commit private settings); perform coordinated live phone and speaker physical commissioning tests before enabling `live_enabled` and `commissioning_passed`; enroll optional live NWWS-OI or international/IPAWS-authorized channels if required; and design `S7` (O4 external watchdog / managed compute) once multi-controller ownership is specified. Horn control is not implemented. Do not claim physical commissioning or independent review without recorded evidence.
