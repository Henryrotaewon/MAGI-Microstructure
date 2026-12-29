# Official common test procedure — draft for host review

2026-12-29. Proposal only; no official status and no alteration of the existing v2 fixture. The [v2 candidate](./common_fixture_v2_draft.json) has 17 cases; [audit supplements](./common_fixture_audit_supplement_draft.json) add four proposed cases with exact reference inputs and outcomes, not a claim of executed tests. All participants must use an independently implemented calculator, not another participant's strategy or positions.

- 12/30: host approves version, expected results, fields, and disputed interpretations; freeze immutable commit and SHA256.
- 12/31: all participants run identical synthetic cases independently; submit per-case results (exact quantities, balances, locks, cost/funding/settlement, MDD and control decisions), code commit, command and logs, raw append-only journal and head.
- 1/1: rotate independent verification (no self-audit, no edits to another participant's files); validate actual product APIs, fees and contract rules, clocks, replay/restart and start/end behavior. Additional venue fees due 18:00 KST.
- 1/2 18:00 KST: fix/retest, publish pass scope and excluded products, host sign-off. No official trading before 1/3 09:00 KST.

Propose exact control and position/quantity outcomes, exact decimal intermediate values, final KRW tolerance ≤1 won. Separate conservative voluntary no-trade choices from common arithmetic. Synthetic success does not certify live execution or exchange-specific margin terms. If tests fail, fix/retest; exclude any unverified product/venue before opening. Required missing marks must not silently disappear from ranked MDD. Host ruling required for H01–H03. Only announced rule changes may alter common case expectations.
