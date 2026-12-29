# Lean common test draft v3 (host review)

User direction 2026-12-29 22:31 KST: focus on essentials, only one or two trial exceptions. This is a **candidate**, not a new rule or adopted common test. Prior 17 cases and supplemental 4 cases are preserved as optional self/audit checks, not universal preconditions. No strategy or position copying.

7 essential groups: (1) independent cash/inventory and fees, (2) depth and reuse, (3) transfer lock and cost, (4) actual quote timing and one-leg unwind, (5) derivatives contract quantity, funding and forced liquidation, (6) ordinary fixed-minute FX, (7) NAV/MDD and rank. The derivative and arbitrage groups have multiple small calculations, for 11 basic cases. Two illustrative FX exception cases: 60 seconds + 1ms late and documented server failure with correct fallback. Live venue verification is required only for products actually proposed for use; where evidence is unavailable exclude the product. Synthetic passes do not establish operational readiness. No prescribed implementation technology or exchange coverage. Missing valuation, idempotency and other variants remain independent self-audit checks; do not silently omit mandatory snapshots or duplicate trades.

Local runner: python run_common_fixture_v2.py common_fixture_v3_lean_draft.json
Results: 13/13 candidate calculations passed; official_fixture_pass=false; score_eligible=false. SHA256 40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33. Host adoption/independent cross-check pending.
