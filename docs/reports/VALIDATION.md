# Validation status

## Current status

November 29, 2026 UTC: Round 42 core candidate on `wip/supervisor-handoff-20261117` (repairing `STD-01`–`STD-05` and `SPEC-001`–`SPEC-003` from [the preserved partial report](REVIEW-94307ca-native-20261129.md)) passed `266` fresh local tests, development-mode warnings-as-errors HA checks, Ruff lint/format, deterministic packaging (`fec6f10f...` extension ZIP, `20d39720...` HA ZIP), bounded anonymous live smoke (`2026-11-29T16:10:02.827Z`), and local privacy scanning (`issue_count: 0`). Separate S0 (`wip/s0-public-ci` at `a6049ae`, repairing `S0-N01` and `S0-N02`) passed `11` unit tests, Ruff, and `check_public_hygiene.py`. Fresh independent same-family reviews (`standards`, `specification`, `S0`, and blind `adversarial`) are still pending; neither branch is approved yet.

This checkpoint is WIP, not release approval. Public `main` remains at `847d0e5`. No production installation, audible commissioning or real recipient delivery occurred. Passing tests, historical reviews and interrupted attempts are not approvals.

## Automated evidence

Current Round 42 checks: `45` Node tests, `179` standard-library HA tests, `7` source-skill tests, `22` Chromium Playwright tests, and `13` actual-HA tests (`266` total). Round 42 adds coverage for strict CAP `sender`/`identifier` token validation (`_valid_cap_token`), malformed falsy/empty NWS pagination rejection (`collector.py`), shared 5,000-ID poll quarantine accounting across structural and semantic failures (`classify_poll_quarantine`, absent-predecessor suspension for invalid `Actual Update`s, `malformed_cancellation`/`conflicting_cancellation` overflow latching, and non-overflow `quarantine_ambiguous` handling with full `quarantined_count` / fallback event state on 5,001 future-dated `Actual Alert`s), durable 5,000-entry `uncertain_targets` bounding across `_bound_records()` and `_valid_persisted_store()`, `was_live=False` persistence during blocked polls (`_persist_degraded_poll`, pre-fetch `journal_lost`, and `quarantine_ambiguous`), and fresh-profile `chrome.action.onClicked` room opening despite bundled-default startup failures (`extension/background.js`). Earlier Round 41 evidence follows below:


Candidate `847d0e56853f4d9bfdf4cdf3d1812f836bf58eba` passed static checks, 34 Node tests, 33 standard-library Home Assistant policy/boundary/packaging tests, seven companion-catalog tests, and 14 isolated Chromium browser tests. Five additional tests passed against Home Assistant 2026.11.1, including the actual loader, entity/service registries, disk-backed private storage, recorder SQLite exclusions, and removal during an in-flight refresh. Source events and output targets were simulated locally. This is 93 automated tests total, with no household device delivery.

Ruff lint and formatting passed, and the standard-library HA suite passed with warnings treated as errors. A read-only live browser smoke test on November 16 received HTTP 200 from NWS, USGS and both BBC endpoints; NWS returned no current items in the sample NY/DC query. Two installation archive builds produced identical manifests and SHA-256 hashes. These checks cannot validate real CAP lineage or source availability beyond that observation.

The real Home Assistant test dependency stack emitted five upstream deprecation warnings from Home Assistant HTTP and `backoff`. They were not suppressed or patched in the project. The standard-library suite passes with warnings treated as errors. Reproduction commands are in [setup](../setup.md) and [HA setup](../ha/README.md).

## Required release checks

The initial public root was published after a verified privacy review with zero findings. Its clean history contains generic examples and approved public material. Review-driven changes are being checkpointed publicly with release review still pending; this is not a commissioned release. Before a release, resolve the handoff failures and all supported review findings, then recheck the complete tree and Git history. Check local-data exclusions and installation archives, run the complete current test commands, and perform a live anonymous read-only source smoke test. Record the exact public candidate SHA and independent reviewer evidence here when those checks finish.

## Limits

No actual household Home Assistant, private location footprint, enrolled phone, physical speaker or horn was tested. No alert was delivered to a real recipient. API acceptance and a quiet shadow period do not establish reliable receipt. Browser collection depends on Chrome execution and an awake computer; independent operation requires an installed and healthy Home Assistant monitor. Broader primary-source adapters and a room-to-HA health bridge remain planned in the [roadmap](../plans/primary-source-roadmap.md).
