# Remote continuation prompt

Copy the prompt below into a new coding chat. It requires only the public repository; ignored local evidence and private household configuration are not prerequisites.

```text
Continue supervising Situareness from https://github.com/LegalMarc/situareness.

Clone/fetch the repository and check out origin/wip/supervisor-handoff-20261117. Preserve existing work if a checkout already exists. Read AGENTS.md, docs/INDEX.md, docs/plans/HANDOFF.md, docs/plans/RESUME.md, docs/CONTEXT.md, docs/spec/o3-mvp.md, docs/reference/cap-cancellation.md, docs/reports/REVIEW-94307ca-native-20261129.md, and docs/plans/primary-source-roadmap.md before making changes.

The latest remote checkpoint preserves incomplete work and partial review findings. Core runtime code was last independently tested at 94307ca414449ca598449a261e2280f02073f819: 255 tests, lint/format, deterministic archives, historical live smoke and local privacy checks passed. Those results are historical observations; rerun them in your environment. Three fresh native reviewers subsequently reported five standards findings, three specification findings and two provisional S0 blockers, then stopped on usage limits before final reports. None is an approval. No fresh adversarial pass exists. The committed partial report contains the findings and candidate line references; do not depend on ignored local logs.

Own planning, important design decisions, integration, tests and Git. Delegate bounded coding tasks to capable economical models with disjoint file ownership. Use fresh stronger reviewers within the same model family/provider when available; do not switch providers merely to obtain a named reviewer. Record the actual models and effort. Do not invoke external model CLIs without explicit authorization.

First reproduce and repair all supported partial findings: CAP sender validation, shared quarantine-ID accounting for semantic and structural failures, bounded durable uncertainty storage, absent-predecessor suspension, live-disable tracking during blocked polls, malformed pagination, and toolbar startup-error visibility. Keep standards/specification findings separate and fix through warnings and nits. Ask about important product or persistence-budget decisions before implementing them, while continuing independent authorized work.

S0 is isolated on origin/wip/s0-public-ci at 27862096500ac791ea8162fb463bc89984c5a2c2, based on the core runtime candidate. Its eight unit tests and hygiene command passed, but partial review found staged-content and ignore-rule gaps. Preserve that branch, repair and review it separately; integrate it only after the core release gates pass. Do not blindly overwrite current handoff/index changes when updating its base. Continue roadmap S1 only after S0 is complete and reviewed.

The handoff records 41 earlier repair rounds. Propose a bounded stabilization slice instead of beginning another indefinite patch loop. Estimate each long job, monitor it, and stop at twice its estimate to request guidance. Keep plans/reports under docs/ and retain them. Use CLI workflows where available; do not send the user manual tasks that can be automated.

Before release, run static/Node/HA/skill/browser/actual-HA checks, warnings-as-errors and lint/format, deterministic packaging and extracted-bundle execution, anonymous read-only source smoke, and publication/privacy checks. Preserve exact immutable candidate and evidence. Require completed independent standards and specification reviews, then a fresh adversarial review with no previous conclusions or implementation discussion. Exclude prior reports and handoff/continuation narratives from both the adversarial source snapshot and diff; include executable code, contracts, standards and raw tests. If the candidate changes, repeat the final gate.

Keep all household outputs disabled, both live gates false in public defaults, and private resources ignored. No audible devices, private deployment or commissioning are authorized. Public examples remain NYC/DC; source research or service acceptance is not proof of receipt. Never publish private footprints, credentials, device identifiers, ignored resources or private history. A fresh remote clone does not contain the user's local private audit criteria: do not invent them or claim to rerun that private scan. Check public defaults, staged content, reachable publication history and archives with available tools, and state the limits honestly.

Push regular accurately labeled checkpoints to the WIP branches after inspecting staged content and publication history. The user explicitly authorized checkpoint pushes and wants notification when pushed. Do not merge main or claim release readiness before the required gates pass. At the next logical stopping point, push the public work, update the handoff, and report the exact remote commit and remaining blockers.
```
