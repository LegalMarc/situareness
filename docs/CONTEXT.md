# Project context

## Purpose

Situareness offers a browser room for monitoring public reporting and an independently operating Home Assistant integration for possible household weather alarms. New York City and Washington, DC are public examples that users can change. Private household settings belong outside public artifacts.

## Domain language

A **watched location** is an editable place of interest. A **household footprint** is a separately configured private point used by the Home Assistant policy. A coarse county association is useful for awareness but does not prove exposure. A **qualifying event** has credible current evidence, a concrete household consequence, and useful timely protective action. **Shadow mode** records intended decisions without calling output services.

## Operating model

The Chrome room is a read-only view and does not operate through browser exit or computer sleep. The separately installed Home Assistant integration collects NWS alerts without the room. The initial policy uses approved event and instruction rules, current alert status and times, and a matching private point. It does not automatically authorize an alarm for ordinary news or county proximity.

Both `live_enabled` and `commissioning_passed` default to false. When both are explicitly enabled after commissioning, a qualifying alert targets all configured phone services and speakers only at affected locations. When evidence integrity or persisted-store validation fails (`cancellation_evidence_overflow`, `malformed_cancellation`, `conflicting_cancellation`, `journal_lost`, `malformed_store`), the integration surfaces `situareness_degraded` and blocks all output; if saving to the store fails during a poll, the poll raises `UpdateFailed` without creating `situareness_degraded` (a failure on the pre-delivery save stops the poll before the first service call of that poll except on `outbox_overflow` pre-drain, where bounded pre-drain service calls are already saved per 10-target group before the post-queue save; a crash, power loss, or save failure after a delivery group follows accepted calls and can duplicate that group on retry). On `outbox_overflow`, it withholds only overflowing new plans while continuing bounded queued delivery until capacity clears, per [the O3 Home Assistant contract](spec/o3-mvp.md#home-assistant). Horn control is not implemented; `S6` adds quiet collector-maintenance notifications (`situareness_maintenance`), separate alert acknowledgment (`situareness.acknowledge_alert`), opt-in bounded repeats (`repeat_policy.max_repeats`, default `0`), explicitly scoped silences (`situareness.silence_scope`/`clear_silence`), and configured-speaker stop actions (`situareness.stop_outputs`). A service call is not proof of human receipt.

## Sources and configuration

The room has bundled default adapters for NWS, USGS `all_hour`, and BBC feeds plus opt-in (`enabled: false`) packaged local adapters gated by MV3 `optional_host_permissions` for Notify NYC Everbridge CAP-RSS, NOAA SWPC alerts, NHC Atlantic, SPC Watches, and NTWC Tsunami (`Alert DC` remains `manual_only` / unsupported). One-minute NWS and USGS and five-minute secondary intervals are polling targets, not delivery guarantees. USGS `all_hour` is post-event reporting, not early warning, and delayed FEMA IPAWS Archive URLs are rejected live. The source catalog is research material, not runtime configuration; `config/source-registry.json` (`registry_version: 1`) carries runtime provenance metadata. JSON keeps local configuration editable and portable without a new server or database. Room exports and Home Assistant settings may identify watched places or devices and must remain private.

## Current boundaries

The public examples do not contain household points, approved rules, or recipients. An opt-in read-only Home Assistant health bridge (`lib/ha-bridge.js`) is available in the room while remaining disabled by default with browser-local credentials never exported. Physical household commissioning, live phone/speaker delivery tests, and the O4 managed-compute alternative remain future operational work. See [the primary-source roadmap](plans/primary-source-roadmap.md) and [the continuation guide](plans/RESUME.md).
