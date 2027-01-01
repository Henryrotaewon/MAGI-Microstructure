# Aurora active PAPER strategy candidate (not activated)
Separate review branch based on operational cutover candidate 3696aac.
Existing 19:00/20:00 isolated rehearsals and official Upbit-only runtime
unchanged. For final operation, prefer a single exact approved combined
code commit containing both reviewed cutover and strategy policy, rather
than silently switching the code pin after joining the new ledger.
If strategy review cannot complete, the already-reviewed operational
candidate is retained unchanged; a later active strategy must be
explicitly approved and safely pinned, never self-activated.

## Choice and risk (organizer is the only approver)
- 15-minute aligned completed Upbit BTC/ETH/SOL KRW candles, with one
  extra closed-bar delay. Fresh signal requires directional BTC two-
  and four-hour confirmation and broad market participation. Risk-off
  breadth: BTC-USDT-SWAP short through verified OKX 2-2 source; bullish
  breadth: BTC futures long, or Upbit ETH/SOL spot if a relative leader
  outperforms BTC. A separate strong relative-spot route remains available
  even if BTC is positive but broad trend is weaker. One directional
  sleeve at a time, no averaging down. No competitor data/strategy used.
- Futures collateral max 30% latest confirmed NAV and 1.5m KRW nominal
  initial, 2x max, total exposure max 60% NAV/3m KRW. Spot max 40% NAV/
  2m KRW, no derivative/spot simultaneous directional holding. Initial
  retained legacy spot inventory can reduce, not expand, until flat.
- Actual mark (futures) or actual executable bid (spot) triggers
  1% stop and 1.6% take, opposite direction, eight-hour max, and
  reduction before round end. Fills always actual post-signal books,
  partial risk reduction persists until flat. Max four new positions
  per KST day, 30 min cooldown, 2% daily loss risk guard, 8% round
  drawdown guard; risk estimates do not guarantee fills or bound gaps.
- No profitability gate. This is unproven live PAPER experimentation;
  failed prior backtests are retained, not concealed. Actual losses,
  fees/funding and outcomes must be recorded without reinterpreting
  history. The first public signal snapshots observed no eligible entry.

## Activation and funding
The combined approved manifest must explicitly add an approved pilot
object (strategy_id=aurora-btc-breadth-15m-pilot-v1, approved=true,
mode=PAPER_ONLY, review_commit, approval_ref, exact evidence for
Upbit->Binance USDT TRC20). The risk and strategy code both remain gated
by the approved exact code commit and host effective date. Route evidence
must be same-day when moving funds, or have a separately explicit host
valid-through deadline bounded to 36h from checked time. Merely writing
a config never constitutes approval. No API key or private exchange API.

After the old actual 09:00 valuation and verified handoff, the new writer
uses the existing 5m ledger. One paper purchase of USDT using actual
fresh Upbit depth (fee included in cap), actual fill valuation/FX, then
one verified transfer from acquired USDT, 15-minute modeled lock,
arrival from the original transfer ID. No new collateral before remote
prefix is verified; no topup. Pending or stale FX, outdated transfer
evidence, insufficient depth, a held legacy spot asset, or unverified
checkpoint blocks new risk, not stop/funding/valuation. After arrival,
the next timely quarter-hour signal can trigger a spot or futures entry.
If the handoff and funding finish on time Jan2, earliest plausible
directional entry is approximately 09:30 KST; market signal and actual
quotes determine the real time, not a promised fill. Need current host
TRC20 route confirmation (or explicit validity) and final strategy plus
scope approval after current ongoing actual rehearsals.

## Evidence and integration
dot_active_pilot_signal.py records exact raw candle hashes, actual
receipt time, immutable decision, and rejects stale/gapped/lookahead data.
dot_active_pilot_policy.py contains fixed risk caps and shared replayable
risk triggers. dot_active_pilot_supervisor.py joins actual USDT funding,
transfer, arrival, signal, OKX open or domestic spot entry, protective
reduction. OKXPortfolio replays the strategy signal and execution
constraints with no new capital. run_controller starts the pilot
worker only when the exact static approval and immutable target metadata
permit it; ordinary risk, FX, funding, and slot workers remain independent.
Checkpoint includes the raw pilot candle files and exact journal.
test_dot_active_pilot.py drives the actual supervisor through the full
funding/lock/arrival/long/short/spot and partial-stop paths with deterministic
fixture market inputs, independent replay, remote-entry guard, prior
approval gate, stale signal, risk caps, raw tamper check, and restart.
Fixtures are not genuine market executions. Actual earlier three-runner
E2E 53109208346 independently validated real public quote / transfer /
open / held-position relay / exit, with 100->99.80221220 USDT; that was
a connectivity probe, not evidence of this strategy's profitability.
Separate actual active code rehearsal (fixture gate only, not host
approval) may use verified current isolated old prefix, real public
books/candles, no invented signals. Report actual completed steps only.

## 2027-01-01 20:12 independent review follow-up (staged, not approved)
The original 19:15 real-public-data v1 pilot rehearsal remains exactly
replayable. Its risk profile is retained only for backward compatibility.
The proposed **target100-v2** profile must be explicitly present as
`pilot.risk_profile` in the host-reviewed and approved static manifest.
The signal model/market sources are unchanged; new sizing/exit risk is
a separate policy, unproven live PAPER only.

| Parameter | Historical v1 | Proposed target100-v2 |
|---|---:|---:|
| Futures collateral | 30% NAV / KRW 1.5m | 50% NAV / KRW 2.5m |
| Leverage & notional cap | 2x / 60% NAV / KRW 3m | 3x / 150% NAV / KRW 7.5m |
| Spot cap | 40% NAV / KRW 2m | 45% NAV / KRW 2.25m |
| Asset-price stop / take | 1% / 1.6% | 1.5% / 3.5% |
| Daily entries / cooldown | 4 / 30m | 6 / 15m |
| Daily loss / round MDD stop | 2% / 8% | 8% / 25% |
| Max holding | 8h | 12h |

Actual approved OKX tier may further reduce permitted leverage. Existing
quote age, post-signal capture, actual depth, fee, mark, liquidation,
funding, FX, 15-minute travel, single-capital and inventory rules stay
unchanged. One directional sleeve, no averaging down. P&L is not
guaranteed; one full exposure stop is roughly 2.25% NAV plus costs and
may be far larger in a gap. A loss guard stops new entries, not exits.
At 7.5m fixed maximum notional, 42 hypothetical 3.5%-take wins net
0.2% basic round-trip costs = 10.395m KRW (+207.9% initial NAV) before
spread/funding/losses; this is an illustrative payoff budget, not a return
forecast, hard ceiling, or evidence the signals can achieve it. After
tomorrow's cutover fewer than seven full days remain.

Hot-path replay maintains a process-local verified economic state, checks
the full persisted byte prefix under the journal lock, and validates
only newly appended commands. Altered/rolled-back journal or manifest
fails closed; failed mutation discards cache. Full economic/raw replay
remains mandatory on start, restore, explicit audit, and termination;
periodic checkpoint validates a frozen copy independently outside the
active writer lease. Midnight fallback uses the latest actual finalized
round NAV before midnight, never fabricates an official evaluation or
changes MDD. The baseline timestamp is exposed in status.

The organizer at 20:18 explicitly confirmed Binance TRC20 USDT deposit
at 2027-01-01 20:12 KST, valid only through 2027-01-02 10:00 KST.
This is route confirmation, not activation approval. The target100-v2
profile now additionally checks the exact official Upbit wallet status
web page (USDT / Tron / withdrawal enabled / normal), with raw response
hash and received/requested time, at collateral purchase and again
immediately before transfer (60s maximum, transfer proof must be after
purchase). Missing, ambiguous, stale, suspended, HTTP denied or unavailable
status fails closed. No auth-only endpoint or regional restriction bypass.
The 19:15 historical v1 proof is unchanged. Final host manifest must
record the actual Binance check time and the stated validity, not noon.
Direct public HTML HTTP 200 did not contain the live table (isolated run
53131233003), so the checker uses the actual installed Chrome/ChromeDriver
public page only after direct HTTP 200, exact final URL, no custom UA,
no credentials and no attempt after HTTP denial. Isolated GitHub-hosted
read-only run 53131351146 succeeded at 20:22:15 KST: displayed row
`입출금 | USDT | Tron | 정상 | 89375740 | 0분전 | -`, response
SHA256 463392bd77f423411de4f4cb3a746ae51f4b7f3e71f58232f1b067961de8cfeb.
This is a successful probe, not permission to reuse it for tomorrow's
transfer; both runtime checks remain mandatory.
