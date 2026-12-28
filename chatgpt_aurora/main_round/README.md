# AURORA main-round readiness candidate (2026-12-28)

**Not deployed; not eligible for scored trading.** Isolated reference code,
derived from the current live commit `17f467d2377a4fbed6c669a0545514824447ae08`.
No production imports, order APIs, database access, Railway changes, or
preliminary ledger modifications. New Python standard-library-only module.

Rules:
- [Final main-round rules](https://app.notion.com/p/4441dd2a90778165a3e8ed35bfd69d78)
- [Additional standards circulation](https://app.notion.com/p/4441dd2a90778148a25ae4397cb4d651)
- Preliminary round ends on the existing schedule; main rounds are Jan 4–11,
  Jan 12–19, Jan 20–27, all 09:00 KST. Each is an independent KRW 5M ledger.
  No preliminary P&L is carried forward. Points: 5/4/3/2/1 times round number;
  aggregate winner, third-round points tiebreak. No final-round activation here.

| Requirement | Candidate and tests | Not yet verified/implemented |
|---|---|---|
| Fee/cost | Exact Decimal; versioned venue/product taker rate and 0.05% per-side cost; no real default fee | Common official fee table, config freeze and agreed rounding order |
| Common FX | Explicit trade ID/time/source; Upbit primary; Bithumb only if primary failed; no silent fallback | Actual trade adapter, reliable shared timestamp and 07:30 capture, FX conversion/exchange balances and final consensus on freshness |
| MDD | Start NAV plus 07:30 KST and post-fill points only; no arbitrary ticks | Full live executable-liquidation NAV and timestamp capture |
| Spot/arb | Inventory/cash check, 10% per snapshot per level shared budget, post-signal quote, 5s validity, 2s pair skew, one-leg adverse unwind fixture | Production routing, network verification, automatic unwind/retries, persistent snapshot usage and depth across restarts |
| Transfers | Lock net of fee until confirmed arrival, count once; prohibit unavailable networks | Actual network fee/time adapter, currency conversion |
| Futures | Contract unit/lot rounding/tier freshness; Binance recording / alternate quote-source restriction; signed funding math and simple isolated liquidation threshold; explicit settlement required | Full venue-specific margin tiers, actual realized funding history/schedule, complete futures ledger and accurate liquidation settlement; no production approval |
| Ledger | Immutable in-memory JSON rows, hash chain, quote/fill/fee evidence, balances and locked inventory | Durable append-only storage, correction/replay and common schema / auditor rotation |
| Audit | Symmetric >15 pp change; 21:00 overdue still provisional | Common definition of daily pp delta and external independent audit workflow |
| Common test and disclosure | 24 synthetic unit tests; readiness() defaults blocked | Official shared dataset, tolerance/rounding, observed results, disclosure by Jan 3 18:00 KST |

Synthetic fixture values are not actual venue fees/tiers. Costs are calculated
as gross notional times (fee + 0.0005); no intermediate rounding; lot quantity
rounded down to step. FX freshness uses 5 seconds as a provisional conservative
candidate bound, not an agreed FX rule. Reference spot arb supports matching
symbols only. Transfers use supplied fixture network evidence, not live
confirmations. Liquidation trigger is a simplified linear isolated reference
calculation, not an exchange-accurate model. Funding and liquidation functions
do not change a production or fixture account. The candidate's ledger is memory
only; do not call it a persistent public ledger. No strategy or competition state
is changed, and score is disabled.

Verification, from `chatgpt_aurora`:
```sh
python -m unittest discover -v
(cd research && python -m unittest discover -v)
(cd main_round && python -m unittest discover -v)
```
2026-12-28 local run: 19 existing engine tests + 24 existing research tests +
24 new preflight tests = 67 passed. Common participant-supplied tests have NOT
been provided/run. Next: consume the actual shared rate/config/fixture version,
add public-source adapters and durable independent main-round paper state;
compare exact balances, publish missing assumptions and eligibility before the
deadline. Do not deploy the candidate as an official runner.
