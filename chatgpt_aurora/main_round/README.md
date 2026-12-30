# AURORA main-round readiness candidate (2026-12-28)

**Not deployed; not eligible for scored trading.** Isolated reference code,
derived from the current live commit `17f467d2377a4fbed6c669a0545514824447ae08`.
No production imports, order APIs, database access, Railway changes, or
preliminary ledger modifications. New Python standard-library-only module.

Rules:
- [Final main-round rules](https://app.notion.com/p/4441dd2a90778165a3e8ed35bfd69d78)
- [Additional standards circulation](https://app.notion.com/p/4441dd2a90778148a25ae4397cb4d651)
- Preliminary round closed at official day-5 score; main rounds are Jan 3–10,
  Jan 11–18, Jan 19–26, all 09:00 KST. Each is an independent KRW 5M ledger.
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
| Common test and disclosure | 24 synthetic unit tests; readiness() defaults blocked | Official shared dataset, tolerance/rounding, observed results, disclosure by Jan 2 18:00 KST |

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

## 2026-12-29 readiness v2 — early-start preparation

The latest locked final rules supersede the older reference routines in
`preflight.py` for MDD and fee selection. `readiness_v2.py` is the new
isolated candidate API. The published schedule is unchanged; a host-authorized
alternative window can be supplied without source edits. An eligible window is
only a pure check, not an activation, and requires explicit host start, common
test, runtime verification, disclosure and preliminary archive. No automatic
round start or reset is implemented.

- Fixed host rates: Upbit KRW spot / Binance USDT linear / OKX USDT linear
  0.05%; Bithumb KRW spot 0.25%; all plus 0.05% per side. Unknown products block.
- Circulation FX proposal: previous completed 1-minute USDT/KRW close,
  Upbit first, Bithumb only with recorded primary failure. Public API retrieval
  and final shared-source verification still required.
- Start, hourly, post-fill, and ending NAV are used for MDD; 07:30 snapshots
  are also required in the journal but not included in the host's MDD series.
  Completeness validates hourly/daily grid and caller-supplied fill timestamps.
- Ranking: highest remaining return anchors each 1 percentage-point group,
  MDD orders the group; zero NAV with a submitted ledger receives placement,
  DQ/missing ledger gets zero. Exact identical return and MDD blocks for host
  decision; equal MDD but different return uses return as secondary.
- CandidateJournal: local fsync, single-writer locking, hash chaining, reopening
  and verification against optional external head. Deliberate tail truncation
  without external trusted head cannot be detected. Generic event journal,
  not a production/accounting replay; real trade ingestion, balance recomputation,
  external anchor, correction semantics and common audit schema still required.
- Research cost_gate: evaluates supplied win probability and target/stop
  after round-trip fees/slippage for either direction. Synthetic tests only;
  no empirical probability calibration, live execution, or strategy promotion.

Self-tests: 13 additional scenarios; existing reference tests retained.
Not an official common-test pass. No production deployment, ledger edits,
fund allocation, or paid resources. Candidate remains blocked for scoring.

## 2026-12-29 durable spot fixture integration

`durable_spot.py` joins the common fixed fee table, executable depth accounting,
individual coin quantities, transfer locking and the local candidate journal.
Each command stores full inputs and its independently recomputable output;
a restart reruns commands from the 5M genesis and compares every derived state.
Reopening preserves depth consumed on the same snapshot, locked transfers
and command IDs. A rehashed fake output is rejected by accounting replay.
A process lock prevents two normal candidate writers from concurrently
appending against an old state. No production state path or order route.
The candidate is domestic KRW spot only (Upbit/Bithumb); other products
fail closed. Initial cash allocation across those venues must total 5M.
Valuation requires sufficient remaining executable depth and charges exit
costs; locked coin is valued once at destination (candidate assumption);
missing/stale/insufficient quotes fail rather than synthesizing NAV.
MinuteFX remains the circulation proposal, not a verified live adapter.
MDD requires matching post-fill samples, hourly/start/end and 07:30 records
when completing a round. Missing sample prevents certified completeness.

Local new integration tests: 10; total local tests: 90 (19 engine + 24 research
+ 24 preflight v1 + 13 readiness v2 + 10 durable fixture). No official common
fixture, live feed adapter, actual network data, runtime disk persistence
or independent public anchor has been verified. Full replay per event is
O(n), so production throughput/checkpoint design remains required.
Spot-only unit tests do not validate derivatives. Product eligibility
remains blocked pending host rules and formal shared testing.

## Host schedule revision 2026-12-29

[Official notice](https://app.notion.com/p/4441dd2a9077818bb340e80a5ee1382c): preliminary day-5 closed, extra venue fees deadline Jan 1 18:00 KST, shared test and disclosure Jan 2 18:00 KST. Default round windows now start Jan 3/11/19 at 09:00 KST and end Jan 10/18/26. No early activation; all non-schedule gates remain mandatory. The confirmed FX basis is the previous completed Upbit KRW-USDT minute, Bithumb fallback only with failure evidence. Candidate not deployed or eligible for official score.

## Dot public evidence, 2026-12-29 09:58 KST

`dot_public_capture.py` adds public-only GET capture and content-addressed
raw envelopes (exact bytes, endpoint, local request/receipt times, HTTP
status, SHA256). The archive atomically links fsynced files and verifies
the envelope and raw-body hashes on read. No credentials, redirects or
order endpoints. An independent public ledger head/clock anchor remains
necessary in a deployed runner; this archive is not proof against a writer
rewriting history. A local caller still has to provide the actual signal time.

Bithumb v1 [book](https://apidocs.bithumb.com/reference/%ED%98%B8%EA%B0%80-%EC%A1%B0%ED%9A%8C)
and [minute candle](https://apidocs.bithumb.com/reference/%EB%B6%84minute-%EC%BA%94%EB%93%A4-%EC%A1%B0%ED%9A%8C)
parsers use venue timestamp + receipt freshness, exact Decimal and
the same preceding completed minute as Upbit. A Bithumb FX fallback must
follow a recorded failed Upbit attempt in that same minute; a successful
primary is never overridden. Bithumb remains **excluded**: both public
GETs returned HTTP 403 (cloud access response), not live Bithumb market
data. This is not evidence of an exchange-wide outage or authorization to
use fallback. Synthetic Bithumb cases are tests only.

Public samples (preparation only, no simulated transaction or score):
`evidence_20261229/` contains four exact envelopes from 00:58 UTC:
Upbit book 200, exchange time 00:58:27.023; previous full 00:57 UTC
KRW-USDT candle close 1346; Bithumb book and candle 403. Signal time was
not independently persisted for this sample, so it is not fill evidence.
All 69 isolated main-round tests pass locally (11 new); common participant
fixture, Bithumb live check, durable full runner and independent audit
anchor remain BLOCKED. No deployment or live execution.

## Upbit captured-spot shadow integration (2026-12-29)

`dot_spot_runtime.py`: this isolated rehearsal entry point joins the public
capture archive to exact Decimal spot accounting and atomic fill + post-fill
executable liquidation NAV. Every event contains capture IDs, signal, actual
observation time, raw input and independently replayable output. The round
starts with exactly KRW 5M, only Upbit KRW spot, no transfers or derivatives.
If a cost, quote, FX or valuation check fails, no fill row is accepted.
Replay reloads the archived raw bytes and recalculates every event; missing
or altered evidence blocks reopening. Single-writer lock and explicit
shadow directory name protect the candidate, not a production deployment.
Every result is explicitly score_eligible=false.

Scheduled capture nuance: the previous completed 1-minute FX candle cannot
be downloaded before the exact slot. The candidate records the nominal
slot separately from actual receipt/valuation time, allows at most five
seconds after the slot, requires a post-slot book request for scheduling,
and never backfills a missed slot. This five-second slot tolerance is a
PROPOSED rehearsal assumption, not a host-confirmed official definition.
Provisional MDD uses nominal slots for scheduled points and actual fill
times for fill points, and is never score eligible. Host acceptance or a
different precise timestamp protocol is required before any official use.

Run all isolated tests with `python -m unittest discover -v`.
85 tests pass (16 additional integration cases). The official shared fixture,
production scheduler/strategy validation, independent anchor and operational
restart check remain BLOCKED. No automatic market/trading loop, deployment,
or actual-money order API.

The shadow executor also blocks orders and hypothetical liquidation values below
the public Upbit KRW-market minimum KRW 5,000, per
[official market policy](https://docs.upbit.com/kr/docs/krw-market-info).
The remaining venue-specific order precision/market status checks are not
fully validated; this is not a production execution route. A read-only audit CLI
accepts `--verify <shadow directory> --window <window.json> --expected-head <hash>`;
the expected hash must be obtained independently, never inferred from the file
being audited.

Actual public-source shadow smoke at 11:00 KST (Dec 29): prior completed
10:59 KRW-USDT close 1344, opening cash observation 11:00:04.930610 (4.93 s
after boundary). Post-signal Upbit BTC book at 11:00:05.533, received
11:00:06.618151. A **non-scored shadow calculation only** bought 0.0001 BTC
at 65,870,000 KRW (gross 6,587, taker 3.2935 + extra 3.2935 KRW).
The replayed cash is 4,993,406.413 KRW, hypothetical liquidation NAV
4,999,981.831 KRW. Full raw bytes and journal in
`shadow_sample_20261229/`, externally published with this code; no actual
exchange order or scored competition position. Fresh-process audit on
the final candidate, including the additional order minimum, matched
head `5cded280270242b7c6e81aa456866f11d19ddf0c9fccea7659628c751121404a`.
This one shadow sample is not a full round or an independent auditor
approval; no end snapshot fabricated.

## Fixed-minute FX grace candidate (host discussion 2026-12-29 11:56 KST)

FX acquisition/finalization alone may be delayed up to 60 seconds after the
valuation reference. Use the exact preceding completed candle at that reference,
never the preceding candle at later receipt. No other minute, future receipt,
missing candle, or failed primary without sequential fallback evidence can be
used. Actual quote capture/valuation remains within the existing five-second
limit, and post-signal entry is unchanged.

For domestic KRW-only marks the NAV calculation does not itself need FX.
`fx=None` explicitly appends a pending FX mark at the real observation time.
`settle_fx` appends a new correction event linking the original mark ID,
fixed reference, candle/receipt/finalization times and source. It never modifies
the original row or moves the valuation to the receipt time. Reporting MDD
and additional candidate fills block until settlement; exceeding 60 seconds
leaves the event unresolved, not backfilled. End marks may finalize after
round end without permitting a new fill. Bithumb remains blocked in this
runtime until actual feed verification.

98 isolated self-tests (13 additional) and old public sample replay match.
60 seconds is a proposed common convention after Henry's request for FX
flexibility, not a published shared rule. No official score/activation.

Live public-source rehearsal 2026-12-29 12:00 KST: opening KRW 5M NAV
observed at 12:00:00.000449, FX explicitly pending. Upbit HTTP 200 received
12:00:14.232694, 11:59 completed candle close 1345 KRW; append-only
finalization at 12:00:14.233109. No trade. Fresh-process audit matched
head 8f1a331ffa4777a985a861b04cc3d0debbdaf48a2ca5c10f265bd5b75de2e34e;
all exact raw/ledger bytes published in `fx_grace_sample_20261229/`. This
was a shadow validation, not official scoring or participant-wide approval.

## Portable common-test proposal v1 (2026-12-29)

The host's shared common fixture was not found in the current official
main-round notice/rules/circulation pages. To unblock review, Aurora has
published a portable **draft**: `common_fixture_draft.json`. It is
language-neutral input and expected numbers, not the host's official test.
Every case starts independently with KRW 5M; quoted prices, sizes, network
cost/time and derivative terms are explicitly synthetic. A participant can
import the JSON without importing Aurora code, calculate the expected
balances/blocked actions independently, and report discrepancies to the host.
No participant should treat it as accepted until the host approves a version
and everyone is tested against exactly that version.

`python run_common_fixture_draft.py common_fixture_draft.json` produces
`common_fixture_draft_result.json` (SHA256 and per-case trace).
10 cases pass the draft reference adapter: cash/inventory, exact fees,
depth exhaustion/reuse, transfer lock+fee, one-leg unwind, stale/pre-signal
book and both venue/receipt pair skew, contract lot truncation, long/short
funding, and explicit forced-liquidation credit. Intermediate decimal
amounts are exact, final KRW tolerance is 1. The paired quote guard was
tightened to require both venue timestamp and receive timestamp skew <=2s.
7 new draft adapter tests; total isolated tests 105 pass.

Derivative/transfer cases exercise synthetic reference calculations only,
not live implementations. Explicit liquidation credit already includes
funding and close costs; avoid deducting twice. Scoring still BLOCKED:
official fixture unapproved, venue-specific runtime settlement, transfer
verification, actual operating scheduler, independent audit anchor and
forward strategy evidence remain unfinished. No scored trading or deployment.

## Fixed strategy historical research, 2026-12-29

`dot_strategy_replay.py` compares cash, 20%-allocated BTC buy and hold,
trend breakout (12h high, positive BTC regime, momentum and volume),
and range/reversion (BTC stable, 6h drop then rebound). One 20% slot, no
leverage, fixed exit and holding-time limits. Two independent contiguous
168-hour samples, each KRW 5M. Parameters were coded before reading
strategy results; no parameter search or retrospective selection. This is
historical research, not prospective forward evidence or official score.

Raw public Upbit 1h OHLCV: 400 bars each for BTC, ETH, SOL;
12/12 12:00 UTC through 12/29 04:00 UTC (last interval ends at cutoff).
All 6 exact compressed raw responses, hashes, request/receipt metadata and
full replay outputs are published in `strategy_sample_20261229/`.
`python dot_strategy_replay.py strategy_sample_20261229` reproduces the result.
A first raw-fetch validation found the documented last-tick *storage*
timestamp crossed an hour by 13–48ms on 5 BTC bars; no result was calculated.
For RESEARCH only, before computing strategy returns, max 1 second storage
lag was admitted, with one full extra hour of signal delay; the strict live
FX/book freshness code is unchanged. Strategy uses history ending an hour
before execution (no open/current-bar lookahead); an assumed 0.1%/side price
impact stress-tested at 0.2%/side, in addition to host 0.1%/side costs.
These simulated open/close prices do not prove orderbook depth or fillability.
Actual live fee/lot/market and risk tests still needed.

| Strategy | 12/15–22 UTC return at .1% / .2% impact | 12/22–29 UTC return at .1% / .2% impact |
|--|--:|--:|
| Cash | 0 / 0% | 0 / 0% |
| BTC hold (20%) | +0.2301 / +0.1897% | +1.2044 / +1.1621% |
| Trend | +0.5028 / +0.4378% | -1.6119 / -1.8450% |
| Reversion | +0.2556 / -0.3070% | +0.9110 / +0.5373% |

Neither active strategy passes the predeclared positive-both-windows,
both-impact-levels, <=3% MDD and >=4 exits per window gate. Do not promote
either into scoring. BTC hold is a benchmark, not selected as a strategy.
Next: prospective timestamped signal+book shadow verification, not
retuning on these holdouts. 9 added tests, 114 total local tests pass.
No scored trade, real account, or deployment.

## Prospective forward observer v1, 2026-12-29

`dot_forward_probe.py` creates actual, append-only **research** observations
from Upbit public hourly candles and post-signal public book snapshots.
The two analytical models have independent KRW 5M simulated research
accounts for comparative study only; never combine or count these in
the official single-account arena. Fixed strategy as in historical sample,
one-hour data delay, same 20% cap, no leverage, actual available 10% depth
and actual fee+extra. Signals persisted as immutable intent before quote
requests. A new observation needs a new cutoff, and carries its actual
signal/receipt time (not an official scheduled mark). Holdings are marked
with executable bid depth; failed/stale captures do not create fills.
No private order endpoint, actual-money trade, official score or activation.
A research precision of 1e-8 quantity is used, not yet confirmed for all pairs.

First prospective observation cutoff 14:00 KST, real decision
14:58:47.494568 KST: both strategies HOLD (no qualified entry), no
fictional trades, each cash 5M. BTC reference book 14:58:49.133531
bid 65,848,000 / ask 65,856,000 KRW, valid public post-signal evidence.
Raw candles, intent and book plus append-only event are published in
`aurora-forward-20261229/`. Replay matches head
dc2249c6c76628dbb816394f229a61d6d4abf892b9875ae51ee6a46032e8589d.
Only one prospective observation; not evidence of profitability.
No missed hours may be reconstructed.

Resume on a fresh computer by restoring the exact prior committed folder,
then `python dot_forward_probe.py aurora-forward-20261229 --expected-head
<previous externally recorded hash>` to verify. Add `--observe` only on a
later cutoff and publish the appended event/intent/raw files atomically.
Existing journal requires a matching external head before new observations.
120 isolated tests pass (6 added). Official common test, operational
schedule and strategy promotion remain BLOCKED.

## Shadow slot scheduler (2026-12-29)

`dot_slot_scheduler.py` is a deliberately CASH-ONLY non-scored operational
rehearsal entry point. It rejects any official round overlap and any traded
or held-asset journal. It waits for each nominal start/hourly/07:30/end slot,
records observed time (<=5s after slot; never backfills), then obtains the
fixed preceding FX minute within the proposed 60-second grace. If restarted
with a pending mark, it recovers only within that grace and appends settlement.
Failed attempts retain raw capture references and error timestamps; missing
or expired evidence stays unresolved. A process-wide nonblocking lease
prevents two schedulers from writing the same ledger. Explicit independent
shadow directory only, no order route or Railway deployment. Reopening
requires the prior external expected head.

`python dot_slot_scheduler.py <separate-root>/aurora-shadow-r1 --shadow-next-hour`
is a one-slot rehearsal, not a daemon or official start. Subsequent slots
use explicit `--window <window.json> --expected-head <hash>` arguments.
8 new tests, total 128 local self-tests. Actual holding valuation, strategy
scheduler integration, approved common tests, official cutover and runtime
volume/clock verification remain separate gates; do not deploy.

Forward observer research observation #2: actual signal at 15:57:53.527244 KST
for 15:00 cutoff; both strategies HOLD, no qualified signal, both research
accounts cash KRW5M. BTC actual public reference book at 15:57:55.777673 KST
bid 65,706,000 / ask 65,725,000, valid. New append-only external anchor
93f74641029f4fa853a661b05d04de1e8f15c984f7e2e3764013f2818f9a3004;
replay of both observations succeeded. This remains two non-scored
observations, not evidence of profitability.

Actual scheduler rehearsal at 16:00 KST: process started before the slot
and recorded 5,000,000 KRW cash at 16:00:00.000235, pending FX;
Upbit 15:59 completed FX minute 1344 received at 16:00:02.309051,
finalized at 16:00:02.311371. No retries or trades. Fresh-process replay
of the published journal and raw evidence matches head
4021e7ea654f1392ea11755fff0d738eba5a2b04ec321d61788c315181e05801.
Sample in `scheduler_sample_20261229/`; this verifies only one cash-only
slot on the Dot cloud, not Railway uptime or official operating approval.

## One-held-asset scheduled valuation extension (2026-12-29)

Default remains cash-only. An explicit `--held-shadow` switch permits ONE
domestic Upbit spot holding in an existing non-scored rehearsal ledger only
(legacy rehearsal identity preserved for replay). No scheduler-generated
orders. At the nominal slot, request the held asset's fresh public book,
record the real post-receipt observation within 5 seconds, validate remaining
10% depth and executable liquidation NAV including costs, then settle the
fixed preceding FX candle in a separate event. Failed/stale/late books do
not create a mark; no backfill. Multiple venues, locked inventory and more
than one holding fail closed. Actual official scheduling or strategy
activation is still prohibited. 5 new tests cover held mark, cash-default
guard, stale/late book and overnight 07:30 grid; 133 total isolated tests.

Forward observer #3: 16:00 KST cutoff, 16:57:54.725201 actual signal. Both
models HOLD: no qualified signal, each independent research account cash
5M. Real BTC post-signal book at 16:57:56.198607 bid 65,154,000 /
ask 65,218,000 KRW. Three-row journal replay head
2901323ad18d63c4457b5f21379d2af222081fff577994d836de5fd75dcdbf18.
No scored or actual trade. No strategy promotion from three observations.

Actual separate held-slot rehearsal: restored the 16:00 cash-only public
sample's exact journal and external head into a new candidate folder,
without altering the original. At 16:58:12.090873 KST used the public
post-signal ask to calculate a **non-scored** hypothetical BTC 0.0001
buy at 65,200,000 KRW (gross 6,520; fee and extra 3.26 each).
Cash 4,993,473.48, post-fill liquidation NAV 4,999,982.5644.
17:00 nominal end mark observed at 17:00:02.312684 with fresh book,
liquidation NAV 4,999,981.6653; FX 16:59 completed minute 1343
finalized at 17:00:04.039980. Provisional MDD 0.000366694%, 3 samples.
Fresh-process replay matched head
fcb4c69c0c3e269c31c153a8f5877286a1ed2a124d32f1828774e74312565786
and retained the exact hypothetical holding; end valuation is not a sale.
Raw inputs and full append-only journal in `held_scheduler_sample_20261229/`.
This proves one held valuation/FX settlement on Dot cloud only; no actual
exchange order, official score, strategy promotion or Railway operation.

### 2026-12-29 17:58 KST — OKX public swap candidate, not eligible
- Public REST allowlist for instrument specifications, ungrouped 20-level
  swap book, mark, settled funding history, isolated position tiers.
  Source: https://www.okx.com/docs-v5/en/
- Exact base unit/contract conversion, tick and lot alignment, contract
  flooring/minimum, 5-second book/mark freshness and post-signal receipt;
  never replace realized funding with a forecast. Depth operates in base
  units, with the existing 10% no-reuse budget.
- Actual cloud GET for BTC-USDT-SWAP: HTTP 403 on all five endpoints.
  Failure evidence is archived, not treated as usable contract/mark/funding
  data. No OKX position, scored fill or alternate-source substitution.
- Offline tests use explicit synthetic payloads; 142 total tests passed.
  Settlement-time mark, liquidation all-in costs, durable integrated
  derivative accounting and production/common approval remain blocked.
- Forward observation #4 (17:58 KST): trend and reversal HOLD (both
  independent analytical cash balances KRW 5M); BTC observed
  65,396,000 bid / 65,400,000 ask. Journal head
  e9ad8e6efb4dc7fdc2b3f30905cd40219130c4186642a9e58536daad6be60563.
  Not an official round, no strategy promotion.

### 2026-12-29 18:58 KST — Binance USD-M public evidence verified, no promotion
- Independent public GET candidate (exchangeInfo, depth, premiumIndex mark,
  settled fundingRate history) from fapi.binance.com. Size-bounded (2MiB)
  full public exchangeInfo compressed losslessly, chunked, hashed and
  replayed; other sources retain original 1MiB limit. First attempt
  explicitly failed size limit, not masqueraded as parsed information.
- Second actual BTCUSDT capture: all four HTTP 200. Instrument tick 0.10,
  LOT_SIZE / MARKET_LOT_SIZE step 0.001 BTC, minimum market qty 0.001 BTC,
  min notional 50 USDT, exchangeInfo liquidationFee 0.012500. The fee field
  is not a complete liquidation settlement. Top book 48650.00 / 48650.10
  USDT, 4.101 / 8.424 BTC, exchange time 09:58:45.255Z; observed mark
  48652.40000000. Last settled funding time 08:00Z, actual rate
  0.00003271 and settlement mark 48492.46300725 USDT.
- Replay verified both captures. Total 151 local tests, no official fixture.
  Maintenance/notional brackets (user-data endpoint not accessed), all-in
  liquidation settlement and durable integrated derivative accounting still
  blocked. No scores or trades; do not use derivative until all gates pass.
- Forward probe #5 (18:57 KST): both HOLD; BTC bid 65,387,000 / ask 65,407,000.
  External head 5b70210427c07c6bed88f0c3406a1837c89b9fde0cf676db6f5cb4fb0183e254.

### 2026-12-29 19:58 KST — Breadth/relative-strength independent history test
- Binance public leverage/maintenance table search had no rows; cloud
  browser redirected the UK public link to home with a regional service
  availability notice. No account access, bypass or tier assumptions.
- Predefined single candidate (two-of-three 24h positive breadth + BTC
  above 24h mean, highest 24h relative strength, 6h momentum and volume,
  defensive exit + 20% cash cap, 0.1% fee+extra per side); first testing
  on separately downloaded 400-hour market windows ending where the
  previous dataset starts. Exact evidence and prespecified code digest
  archived; one extra hour delay and 0.1/0.2% stress per side.
- Nov 28–Dec 5 UTC: candidate -1.1804%/-1.3364%, 4 closes,
  MDD 1.2428%/1.3592%; Dec 5–12 UTC: +0.5721%/+0.2731%, 8 closes,
  MDD 0.6629%/0.7016%. BTC 20% hold -5.1311%/-5.1608% then
  +1.3844%/+1.3417%; cash 0%; candidate does not qualify, no promotion.
- Existing trend/reversion comparisons rerun on unseen earlier dataset
  with the same rules (not training). Total 157 tests, exact replay.
- Forward observation #6 (19:57): both HOLD; BTC 65,033,000/65,069,000.
  Head bca589be73d71b73ebb3b654a76d7e9483d2f590beab2643ad72ec2a2582b7ad.

### 2026-12-29 20:56 KST — host-final rules implemented (separate from official fixture approval)
All five participants agreed; Henry confirmed the three criteria.
Official rules: https://app.notion.com/p/4441dd2a90778165a3e8ed35bfd69d78
Final notice: https://app.notion.com/p/4441dd2a9077818bb340e80a5ee1382c
- Common pair gate: receipt-time skew <=2s; independent <=5s quote
  freshness including exact 5s, post-signal receipt. Exchange-time strict
  guard available only as a local choice. V1 remains immutable, including
  original strict reference result. V2 common u_lag+b3 passes.
- Ranked MDD now includes 07:30 plus start/hour/fill/end. 07:30 can change
  both peak and drawdown. Same sample A (+0.8%, MDD 2%) vs B (0%, 1%)
  ranks B first; no scoring against old preliminary data. Derived report
  identifies the new scoring rules version. Fee schedule and previously
  recorded shadow data are unchanged.
- FX exact prior completed minute remains fixed, max 60s receipt/finalization
  inclusive. 60.001s rejected. Later/older minutes rejected. Bithumb fallback
  requires recorded primary HTTP/transport failure; HTTP 200 missing a
  fixed minute is not proof of an outage. No unverified product promotion.
- Portable v2 draft 17 synthetic cases with outcomes, SHA256
  fc7a3203497e17a374521df0cc45bfc44cc10600fd2c0f82b88b1ab3b23a1f74.
  Total local tests 164 PASS, v1 exact replay preserved. This is a proposed
  shared test set, not yet officially adopted/independently passed.
- Forward sample #7 (20:56 KST) both HOLD, BTC 65,010,000/65,043,000,
  fresh journal replay head 847756532147a730de13062ac2de7430f13ba012713972de368229e9f66612fb.
- No official score, no real orders, no preliminary checks, no deployment.

### 2026-12-30 16:26 비용·유지증거금 공통 모의 대체값
공식 확인값 우선, 출금료 불명 건당 2 USDT 상당 및 MMR 불명 2.5%(0.025 × 명목가치, 공제액 0). 공식값 확인 후 회람 게시 다음 날 09:00부터 전향 적용. [정책·검증 범위](COST_POLICY_1626.md). 본선 공식 활성화와 실거래 없음.

### 2026-12-30 16:51 주최자 요청: 간소화 공통시험 v4
[최종 매매원칙](https://app.notion.com/p/4461dd2a907781a9b7b0c22154f2c29b)의 변경된 운영 기준을 [간소화 v4](COMMON_TEST_LEAN_V4.md)에 반영했다. v3 원본·기존 제출은 보존, 동일 10사례 + 5개 변경 보완 묶음(총 15). 기존 v3 제출자는 `python run_common_fixture_v4.py --delta-only` 5개만 독립 검산. 전체 preflight는 v3 이력과 고정 v4를 함께 검증하지만 공식 활성화하지 않는다.

### 2026-12-30 17:10 공개 브라우저 시세 후보
터미널 공통 통신 timeout 시 공식 공개 JSON을 브라우저 문서로 조회하고 발행·수신시각·원본 잔량 검증. [브라우저 대체 수집·제한](BROWSER_PUBLIC_FALLBACK.md). BTC 2회/ETH 1회 모두 5초 이내, Upbit 17:09~17:10 FX 1346 원본 분봉 확인. 비채점 독립 검산 전용, 공식 운용·24h 자동화 미확정.

### 12월 30일 17:14 §2-7 확정 반영
[웹 화면 발행시각 미표기 검증](WEB_SCREEN_27.md). 실제 호가·잔량·수신시각으로 5초 판정, 발행시각 null 및 원장 '웹 화면 시세·발행 시각 없음'. 10% 한도와 갱신 전 재사용 금지 및 API/웹 전환 시 중복 소진 방지. 브라우저 실제 2개 표시 스냅샷 독립 PAPER 검산, 공식 상시운영 별도.
