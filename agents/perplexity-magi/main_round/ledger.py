"""Append-only main-round accounting, validation, and MDD/ranking engine.

Implements all three finalized clarifications from AURORA-FINAL-RECONFIRM-20261229-2049:
1. Arbitrage quote simultaneity: receipt time diff <= 2s, each quote age <= 5s
   (inclusive), received after signal. Both exchange_ts and received_ts are logged.
   Optional exchange_ts diff <= 2s is NOT enforced as a common requirement.
2. Ranking MDD includes START (5,000,000 KRW), HOURLY, POST_FILL, DAILY_0730,
   and ROUND_END_0900 snapshots in one unified peak-to-trough series.
3. USDT/KRW FX uses only the most recently completed Upbit KRW-USDT 1m candle
   close (Bithumb only with outage evidence). Up to 60s grace after ref_ts is
   allowed solely for receiving/settling that fixed candle; subsequent candles
   and backdating are forbidden. Delays log append-only PROVISIONAL / SETTLED /
   PENDING_HOLD rows.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
from typing import Any

from .rules import (
    CROSS_AUDIT_DAILY_DIFF_PCT,
    CROSS_AUDIT_NAV_THRESHOLD_KRW,
    EXTRA_ONE_WAY_COST_RATE,
    FX_EVAL_FALLBACK_MAX_CANDLES,
    FX_EVAL_FALLBACK_TOTAL_WAIT_SECONDS,
    FX_FAILOVER_SOURCE,
    FX_GRACE_SECONDS,
    FX_PRIMARY_SOURCE,
    INITIAL_CAPITAL_KRW,
    MANDATORY_MDD_SNAPSHOT_KINDS,
    MAX_ARB_RECEIPT_DIFF_SECONDS,
    MAX_ORDERBOOK_LEVEL_USAGE,
    MAX_QUOTE_AGE_SECONDS,
    MDD_ELIGIBLE_FX_STATUSES,
    STANDARD_TRANSFER_ETA_SECONDS,
    TAKER_FEES,
    TIE_BREAK_RETURN_WINDOW_PCT,
    floor_minute_ts,
    round_krw,
)


def _d(value: Decimal | int | str | float) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


@dataclass(frozen=True)
class QuoteRecord:
    exchange: str
    symbol: str
    book_version: str
    side: str  # "buy" (uses ask) or "sell" (uses bid)
    price: Decimal
    available_qty: Decimal
    exchange_ts: Decimal
    received_ts: Decimal
    # Optional full orderbook levels ordered best-to-worst: ((price, available_qty), ...)
    levels: tuple[tuple[Decimal, Decimal], ...] = ()

    def to_audit_dict(self) -> dict[str, str]:
        return {
            "exchange": self.exchange,
            "symbol": self.symbol,
            "book_version": self.book_version,
            "side": self.side,
            "price": str(self.price),
            "available_qty": str(self.available_qty),
            "exchange_ts": str(self.exchange_ts),
            "received_ts": str(self.received_ts),
        }


@dataclass(frozen=True)
class FxCandleRecord:
    source: str
    candle_start_ts: Decimal
    candle_end_ts: Decimal
    close_krw_per_usdt: Decimal
    received_ts: Decimal
    raw_ref: str
    outage_evidence: str | None = None

    def to_audit_dict(self) -> dict[str, str | None]:
        return {
            "source": self.source,
            "candle_start_ts": str(self.candle_start_ts),
            "candle_end_ts": str(self.candle_end_ts),
            "close_krw_per_usdt": str(self.close_krw_per_usdt),
            "received_ts": str(self.received_ts),
            "raw_ref": self.raw_ref,
            "outage_evidence": self.outage_evidence,
        }


def validate_quote(
    quote: QuoteRecord,
    *,
    signal_ts: Decimal | int | float | str,
    decision_ts: Decimal | int | float | str,
    enforce_max_age: bool = True,
) -> dict[str, Any]:
    """Validate single quote causality and optional age (<= 5s inclusive for entries)."""
    sig = _d(signal_ts)
    dec = _d(decision_ts)
    age = dec - quote.exchange_ts
    reasons: list[str] = []

    if quote.received_ts <= sig:
        reasons.append("quote_received_before_or_at_signal")
    if quote.received_ts > dec:
        reasons.append("quote_received_after_decision")
    if age < Decimal("0"):
        reasons.append("quote_exchange_ts_in_future")
    if enforce_max_age and age > MAX_QUOTE_AGE_SECONDS:
        reasons.append("quote_age_exceeds_5s")

    return {
        "ok": len(reasons) == 0,
        "reasons": reasons,
        "quote_age_s": age,
        "enforce_max_age": enforce_max_age,
        "quote": quote.to_audit_dict(),
    }


def validate_arbitrage_quotes(
    quote_a: QuoteRecord,
    quote_b: QuoteRecord,
    *,
    signal_ts: Decimal | int | float | str,
    decision_ts: Decimal | int | float | str,
    self_max_exchange_ts_diff_s: Decimal | int | float | str | None = None,
) -> dict[str, Any]:
    """Validate two arbitrage quotes under Finalized Item 1.

    Common pass rule:
    - Each quote independently passes causality and age <= 5s (inclusive).
    - abs(quote_a.received_ts - quote_b.received_ts) <= 2s (inclusive).
    - Both exchange_ts and received_ts are returned for ledger audit.
    - Exchange issued-time diff is NOT enforced unless caller explicitly sets
      self_max_exchange_ts_diff_s (tracked separately from common pass).
    """
    res_a = validate_quote(quote_a, signal_ts=signal_ts, decision_ts=decision_ts)
    res_b = validate_quote(quote_b, signal_ts=signal_ts, decision_ts=decision_ts)
    receipt_diff = abs(quote_a.received_ts - quote_b.received_ts)
    exchange_diff = abs(quote_a.exchange_ts - quote_b.exchange_ts)

    common_reasons: list[str] = []
    if not res_a["ok"]:
        common_reasons.extend(f"leg_a:{r}" for r in res_a["reasons"])
    if not res_b["ok"]:
        common_reasons.extend(f"leg_b:{r}" for r in res_b["reasons"])
    if receipt_diff > MAX_ARB_RECEIPT_DIFF_SECONDS:
        common_reasons.append("receipt_diff_exceeds_2s")

    self_risk_ok = True
    if self_max_exchange_ts_diff_s is not None:
        self_risk_ok = exchange_diff <= _d(self_max_exchange_ts_diff_s)

    return {
        "common_ok": len(common_reasons) == 0,
        "common_reasons": common_reasons,
        "self_risk_ok": self_risk_ok,
        "receipt_diff_s": receipt_diff,
        "exchange_ts_diff_s": exchange_diff,
        "leg_a": res_a,
        "leg_b": res_b,
    }


def validate_fx_candle(
    candle: FxCandleRecord,
    *,
    ref_ts: Decimal | int | float | str,
) -> dict[str, Any]:
    """Validate fixed previous-minute KRW-USDT candle under Finalized Item 3."""
    ref = _d(ref_ts)
    expected_end = floor_minute_ts(ref)
    expected_start = expected_end - Decimal("60")
    receipt_delay = candle.received_ts - ref

    reasons: list[str] = []

    if candle.source == FX_PRIMARY_SOURCE:
        pass
    elif candle.source == FX_FAILOVER_SOURCE:
        if not candle.outage_evidence:
            reasons.append("bithumb_failover_missing_outage_evidence")
    else:
        reasons.append("invalid_fx_source")

    if candle.candle_end_ts > expected_end:
        reasons.append("subsequent_candle_forbidden")
    elif candle.candle_end_ts < expected_end or candle.candle_start_ts != expected_start:
        reasons.append("not_exact_previous_completed_1m_candle")

    if receipt_delay < Decimal("0"):
        reasons.append("fx_received_before_ref_ts_backdating")
    if candle.close_krw_per_usdt <= Decimal("0"):
        reasons.append("non_positive_fx_rate")
    if not candle.raw_ref:
        reasons.append("missing_raw_evidence_ref")

    status: str
    if reasons:
        status = "REJECTED"
    elif receipt_delay > FX_GRACE_SECONDS:
        status = "PENDING_HOLD"
        reasons.append("fx_receipt_exceeds_60s_grace")
    else:
        status = "SETTLED"

    return {
        "ok": status == "SETTLED",
        "status": status,
        "reasons": reasons,
        "ref_ts": ref,
        "expected_candle_start_ts": expected_start,
        "expected_candle_end_ts": expected_end,
        "receipt_delay_s": receipt_delay,
        "candle": candle.to_audit_dict(),
    }


def _is_valid_fx_candidate_base(c: FxCandleRecord, now: Decimal) -> bool:
    """Validate FX source, positivity, raw evidence, 1m span, and non-future receipt."""
    if c.source == FX_PRIMARY_SOURCE:
        pass
    elif c.source == FX_FAILOVER_SOURCE and c.outage_evidence:
        pass
    else:
        return False
    if c.close_krw_per_usdt <= Decimal("0") or not c.raw_ref:
        return False
    if c.received_ts > now:
        return False
    if (c.candle_end_ts - c.candle_start_ts) != Decimal("60"):
        return False
    return True


def _pick_most_recent_prior_candle(
    prior_by_offset: dict[int, FxCandleRecord],
) -> tuple[int, FxCandleRecord] | None:
    """Return (negative_offset, candle) with the largest candle_end_ts (closest prior candle)."""
    if not prior_by_offset:
        return None
    best_offset = max(prior_by_offset.keys())
    return best_offset, prior_by_offset[best_offset]


def resolve_trade_fx(
    candidates: list[FxCandleRecord],
    *,
    ref_ts: Decimal | int | float | str,
    now_ts: Decimal | int | float | str,
    already_settled_event: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve USDT/KRW FX for TRADE EXECUTION under 2026-12-30 12:51 KST rule.

    Rules for trade conversion:
    1. If already settled, return ALREADY_SETTLED without changing the value.
    2. Original candle (offset 0, ending at floor_minute_ts(ref_ts)) is checked
       first and always takes priority before settlement.
    3. Subsequent candles (offset > 0) are STRICTLY FORBIDDEN for trade execution.
    4. If the original candle is not received within 60s after ref_ts, use the
       most recent completed Upbit KRW-USDT 1m candle that ended earlier than
       the original candle (offset < 0, maximizing candle_end_ts). No receipt
       deadline applies to prior candles.
    5. Amounts are never placed in PENDING_HOLD due to missing FX. If the prior
       candle record has not been retrieved yet, status stays PROVISIONAL while
       awaiting the Upbit historical record.
    """
    if already_settled_event is not None:
        return {
            "status": "ALREADY_SETTLED",
            "candle_role": already_settled_event.get("fx_candle_role"),
            "fallback_offset_minutes": already_settled_event.get("fx_fallback_offset_minutes"),
            "chosen_candle": None,
            "locked_event": already_settled_event,
        }

    ref = _d(ref_ts)
    now = _d(now_ts)
    primary_end = floor_minute_ts(ref)

    primary: FxCandleRecord | None = None
    prior_by_offset: dict[int, FxCandleRecord] = {}

    for c in candidates:
        if not _is_valid_fx_candidate_base(c, now):
            continue
        diff = c.candle_end_ts - primary_end
        if diff % Decimal("60") != Decimal("0"):
            continue
        offset = int(diff // Decimal("60"))

        if offset > 0:
            # Subsequent candles are strictly forbidden for trade execution.
            continue
        if offset == 0:
            if c.received_ts < ref:
                continue
            if (c.received_ts - ref) > FX_GRACE_SECONDS:
                continue
            if primary is None or c.received_ts < primary.received_ts:
                primary = c
        else:
            # Prior completed candle (offset < 0): no receipt deadline applies.
            if c.received_ts < c.candle_end_ts:
                continue
            existing = prior_by_offset.get(offset)
            if existing is None or c.received_ts < existing.received_ts:
                prior_by_offset[offset] = c

    if primary is not None:
        return {
            "status": "SETTLED",
            "candle_role": "primary",
            "fallback_offset_minutes": 0,
            "chosen_candle": primary,
            "locked_event": None,
        }

    if (now - ref) <= FX_GRACE_SECONDS:
        return {
            "status": "PROVISIONAL",
            "candle_role": "none",
            "fallback_offset_minutes": None,
            "chosen_candle": None,
            "locked_event": None,
        }

    prior = _pick_most_recent_prior_candle(prior_by_offset)
    if prior is not None:
        offset, chosen = prior
        return {
            "status": "SETTLED",
            "candle_role": "prior",
            "fallback_offset_minutes": offset,
            "chosen_candle": chosen,
            "locked_event": None,
        }

    return {
        "status": "PROVISIONAL",
        "candle_role": "none",
        "fallback_offset_minutes": None,
        "chosen_candle": None,
        "locked_event": None,
    }


def resolve_valuation_fx(
    candidates: list[FxCandleRecord],
    *,
    ref_ts: Decimal | int | float | str,
    now_ts: Decimal | int | float | str,
    already_settled_event: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve USDT/KRW FX for VALUATION ONLY under 2026-12-30 11:06 & 12:51 KST rules.

    Trade conversion MUST use resolve_trade_fx() (or validate_fx_candle() for v3
    60s check); no subsequent candles are allowed for trade settlement.

    Rules for evaluation:
    1. If already settled, return ALREADY_SETTLED without changing the value.
    2. Original candle (offset 0, ending at floor_minute_ts(ref_ts)) is checked
       first. Within 60s after ref_ts, settle immediately if received; otherwise
       stay PROVISIONAL waiting for the original candle.
    3. If original candle missed the 60s grace, choose the earliest valid candle
       among the next 5 1m candles (offsets 1..5). If the original candle arrives
       before a fallback is settled, the original candle takes priority.
    4. Each fallback candle (offset k in 1..5) is valid up to 60s after its own
       candle_end_ts.
    5. Under the 2026-12-30 12:51 KST ruling, if none of offsets 0..5 arrived
       by 60s past the 5th candle end (primary_end + 360s), do NOT place the
       amount in PENDING_HOLD; instead settle with the most recent completed
       Upbit KRW-USDT 1m candle that ended earlier than the original candle
       (offset < 0, maximizing candle_end_ts, no receipt deadline).
    """
    if already_settled_event is not None:
        return {
            "status": "ALREADY_SETTLED",
            "candle_role": already_settled_event.get("fx_candle_role"),
            "fallback_offset_minutes": already_settled_event.get("fx_fallback_offset_minutes"),
            "chosen_candle": None,
            "locked_event": already_settled_event,
        }

    ref = _d(ref_ts)
    now = _d(now_ts)
    primary_end = floor_minute_ts(ref)
    fallback_deadline = primary_end + FX_EVAL_FALLBACK_TOTAL_WAIT_SECONDS

    valid_by_offset: dict[int, FxCandleRecord] = {}
    prior_by_offset: dict[int, FxCandleRecord] = {}

    for c in candidates:
        if not _is_valid_fx_candidate_base(c, now):
            continue
        diff = c.candle_end_ts - primary_end
        if diff % Decimal("60") != Decimal("0"):
            continue
        offset = int(diff // Decimal("60"))
        if offset > FX_EVAL_FALLBACK_MAX_CANDLES:
            continue

        if offset < 0:
            # Prior completed candle (offset < 0): no receipt deadline applies.
            if c.received_ts < c.candle_end_ts:
                continue
            existing_prior = prior_by_offset.get(offset)
            if existing_prior is None or c.received_ts < existing_prior.received_ts:
                prior_by_offset[offset] = c
            continue

        if offset == 0:
            # Primary candle must not be backdated before ref_ts.
            if c.received_ts < ref:
                continue
        else:
            # Fallback candle must be received after its own close and within 60s of close.
            if c.received_ts < c.candle_end_ts:
                continue
            if (c.received_ts - c.candle_end_ts) > FX_GRACE_SECONDS:
                continue

        # Keep earliest received record if duplicate candidates for same offset.
        existing = valid_by_offset.get(offset)
        if existing is None or c.received_ts < existing.received_ts:
            valid_by_offset[offset] = c

    # Rule 1 & Rule 2 priority: primary candle always wins if not yet settled.
    if 0 in valid_by_offset:
        chosen = valid_by_offset[0]
        return {
            "status": "SETTLED",
            "candle_role": "primary",
            "fallback_offset_minutes": 0,
            "chosen_candle": chosen,
            "locked_event": None,
        }

    # Still within initial 60s grace for the primary candle: wait before using fallback.
    if (now - ref) <= FX_GRACE_SECONDS:
        return {
            "status": "PROVISIONAL",
            "candle_role": "none",
            "fallback_offset_minutes": None,
            "chosen_candle": None,
            "locked_event": None,
        }

    # After 60s grace: pick earliest available candle among offsets 1..5.
    for offset in range(1, FX_EVAL_FALLBACK_MAX_CANDLES + 1):
        if offset in valid_by_offset:
            chosen = valid_by_offset[offset]
            return {
                "status": "SETTLED",
                "candle_role": "fallback",
                "fallback_offset_minutes": offset,
                "chosen_candle": chosen,
                "locked_event": None,
            }

    # After 5th candle + 60s grace: NO HOLD; use most recent prior completed candle (no receipt deadline).
    if now > fallback_deadline:
        prior = _pick_most_recent_prior_candle(prior_by_offset)
        if prior is not None:
            offset, chosen = prior
            return {
                "status": "SETTLED",
                "candle_role": "prior",
                "fallback_offset_minutes": offset,
                "chosen_candle": chosen,
                "locked_event": None,
            }
        return {
            "status": "PROVISIONAL",
            "candle_role": "none",
            "fallback_offset_minutes": None,
            "chosen_candle": None,
            "locked_event": None,
        }

    return {
        "status": "PROVISIONAL",
        "candle_role": "none",
        "fallback_offset_minutes": None,
        "chosen_candle": None,
        "locked_event": None,
    }


def compute_ranking_mdd(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute peak-to-trough MDD (%) across all mandatory snapshot kinds.

    Finalized Item 2 + Organizer ruling 2026-12-30 00:16 KST (6-5):
    - Includes START, HOURLY, POST_FILL, DAILY_0730, and ROUND_END_0900 snapshots
      in chronological order.
    - Includes SETTLED, PENDING_HOLD, and PROVISIONAL snapshots when a real-quote
      KRW nav_krw is already recorded (Rule 6-3: provisional real-quote NAV must
      enter ranking MDD without substituting arbitrary FX rates).
    - Skips rows without nav_krw (nav_krw is None).
    """
    eligible = [
        s for s in snapshots
        if s.get("kind") in MANDATORY_MDD_SNAPSHOT_KINDS
        and s.get("fx_status", "SETTLED") in MDD_ELIGIBLE_FX_STATUSES
        and s.get("nav_krw") is not None
    ]
    eligible.sort(key=lambda s: (_d(s["ref_ts"]), s.get("seq", 0)))

    peak = Decimal("0")
    max_dd_pct = Decimal("0")
    series: list[dict[str, str]] = []

    for s in eligible:
        nav = _d(s["nav_krw"])
        if nav > peak:
            peak = nav
        if peak > Decimal("0"):
            dd_pct = (peak - nav) / peak * Decimal("100")
        else:
            dd_pct = Decimal("0")
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
        series.append({
            "kind": s["kind"],
            "ref_ts": str(s["ref_ts"]),
            "fx_status": s.get("fx_status", "SETTLED"),
            "nav_krw": str(nav),
            "peak_krw": str(peak),
            "drawdown_pct": str(dd_pct),
        })

    return {
        "count": len(eligible),
        "peak_krw": peak,
        "max_drawdown_pct": max_dd_pct,
        "series": series,
    }


def check_cross_audit_gate(
    *,
    prev_cumulative_return_pct: Decimal | int | float | str,
    curr_cumulative_return_pct: Decimal | int | float | str,
    curr_nav_krw: Decimal | int | float | str,
    is_round_end: bool = False,
) -> dict[str, Any]:
    """Evaluate Organizer 2026-12-29 23:27 KST cross-audit gate triggers.

    Replaces daily rotating cross-audit with event-driven gates:
    - abs(daily cumulative return delta) > 15%p (up or down)
    - NAV reaches >= 10,000,000 KRW
    - Round-end settlement audit
    """
    prev_ret = _d(prev_cumulative_return_pct)
    curr_ret = _d(curr_cumulative_return_pct)
    nav = _d(curr_nav_krw)
    delta_pct = curr_ret - prev_ret

    reasons: list[str] = []
    if abs(delta_pct) > CROSS_AUDIT_DAILY_DIFF_PCT:
        reasons.append("daily_return_delta_exceeds_15pp")
    if nav >= CROSS_AUDIT_NAV_THRESHOLD_KRW:
        reasons.append("nav_reached_10m_krw")
    if is_round_end:
        reasons.append("round_end_audit")

    return {
        "triggered": len(reasons) > 0,
        "reasons": reasons,
        "daily_delta_pct": delta_pct,
        "curr_nav_krw": nav,
    }


@dataclass(frozen=True)
class ParticipantResult:
    name: str
    return_pct: Decimal
    mdd_pct: Decimal
    ledger_submitted: bool = True
    disqualified: bool = False


def rank_participants(results: list[ParticipantResult]) -> list[dict[str, Any]]:
    """Rank participants with sequential 1%p MDD tie-break groups.

    - Disqualified or missing-ledger entries get 0 points and sit unranked at end.
    - 0 KRW bust with submitted ledger enters normally at -100% return.
    - Remaining eligible participants are grouped within 1%p of the highest
      remaining return; ties in that group are ordered by smaller MDD first,
      repeating until all eligible participants are placed.
    """
    eligible: list[ParticipantResult] = []
    zero_point: list[ParticipantResult] = []

    for r in results:
        if r.disqualified or not r.ledger_submitted:
            zero_point.append(r)
        else:
            eligible.append(r)

    ordered: list[dict[str, Any]] = []
    remaining = list(eligible)
    rank = 1

    while remaining:
        top_ret = max(r.return_pct for r in remaining)
        group = [r for r in remaining if (top_ret - r.return_pct) <= TIE_BREAK_RETURN_WINDOW_PCT]
        group.sort(key=lambda r: (r.mdd_pct, -r.return_pct, r.name))
        chosen = group[0]
        ordered.append({
            "rank": rank,
            "name": chosen.name,
            "return_pct": chosen.return_pct,
            "mdd_pct": chosen.mdd_pct,
            "status": "RANKED",
        })
        remaining.remove(chosen)
        rank += 1

    for r in sorted(zero_point, key=lambda x: x.name):
        ordered.append({
            "rank": None,
            "name": r.name,
            "return_pct": r.return_pct,
            "mdd_pct": r.mdd_pct,
            "status": "DISQUALIFIED" if r.disqualified else "NO_LEDGER",
        })

    return ordered


@dataclass
class AppendOnlyLedger:
    """Append-only single-capital (5,000,000 KRW) round ledger."""

    initial_capital_krw: Decimal = INITIAL_CAPITAL_KRW
    events: list[dict[str, Any]] = field(default_factory=list)
    balances: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    locked_transfers: dict[str, dict[str, Any]] = field(default_factory=dict)
    used_book_qty: dict[tuple[str, str, str, str], Decimal] = field(default_factory=dict)

    def _append(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        prev_hash = self.events[-1]["hash"] if self.events else "GENESIS"
        entry: dict[str, Any] = {
            "seq": len(self.events) + 1,
            "prev_hash": prev_hash,
            "type": event_type,
            **payload,
        }
        digest = hashlib.sha256(
            json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()
        entry["hash"] = digest
        self.events.append(entry)
        return entry

    def init_cash(self, exchange: str, amount_krw: Decimal | None = None) -> dict[str, Any]:
        amt = self.initial_capital_krw if amount_krw is None else _d(amount_krw)
        if amt < Decimal("0"):
            raise ValueError("initial cash cannot be negative")
        total_existing = sum(
            (b.get("KRW", Decimal("0")) for b in self.balances.values()),
            Decimal("0"),
        )
        if total_existing + amt > self.initial_capital_krw:
            raise ValueError("duplicate capital across exchanges is forbidden")
        ex_bal = self.balances.setdefault(exchange, {})
        ex_bal["KRW"] = ex_bal.get("KRW", Decimal("0")) + amt
        return self._append("INIT_CASH", {
            "exchange": exchange,
            "amount_krw": str(amt),
            "balances_after": self._snapshot_balances(),
        })

    def _snapshot_balances(self) -> dict[str, dict[str, str]]:
        return {
            ex: {asset: str(amt) for asset, amt in assets.items()}
            for ex, assets in sorted(self.balances.items())
        }

    def execute_spot_trade(
        self,
        *,
        quote: QuoteRecord,
        qty: Decimal | int | str | float,
        signal_ts: Decimal | int | float | str,
        decision_ts: Decimal | int | float | str,
        base_asset: str,
        quote_asset: str = "KRW",
        is_exit: bool = False,
    ) -> dict[str, Any]:
        """Execute a spot fill enforcing causality, 10% depth cap, fees, and >=0 balance.

        Rule 2-5: the 5-second quote age limit applies to NEW ENTRIES only.
        For exits/liquidations (`is_exit=True`), stale quotes are allowed so
        risk exits are not blocked; `quote_age_s` is always logged on the event.
        """
        q_check = validate_quote(
            quote,
            signal_ts=signal_ts,
            decision_ts=decision_ts,
            enforce_max_age=not is_exit,
        )
        if not q_check["ok"]:
            raise ValueError(f"invalid quote: {q_check['reasons']}")

        qty_d = _d(qty)
        if qty_d <= Decimal("0"):
            raise ValueError("qty must be positive")

        if quote.exchange not in TAKER_FEES:
            raise ValueError(f"unconfirmed exchange fee schedule: {quote.exchange}")

        level_key = (quote.exchange, quote.symbol, quote.book_version, quote.side)
        used = self.used_book_qty.get(level_key, Decimal("0"))
        cap = quote.available_qty * MAX_ORDERBOOK_LEVEL_USAGE
        if used + qty_d > cap:
            raise ValueError("exceeds 10% orderbook level cap before refresh")

        fee_rate = TAKER_FEES[quote.exchange]
        gross = qty_d * quote.price
        fee = gross * fee_rate
        extra_cost = gross * EXTRA_ONE_WAY_COST_RATE

        ex_bal = self.balances.setdefault(quote.exchange, {})
        if quote.side == "buy":
            total_debit = gross + fee + extra_cost
            if ex_bal.get(quote_asset, Decimal("0")) < total_debit:
                raise ValueError("insufficient quote balance (negative balance forbidden)")
            ex_bal[quote_asset] = ex_bal.get(quote_asset, Decimal("0")) - total_debit
            ex_bal[base_asset] = ex_bal.get(base_asset, Decimal("0")) + qty_d
        elif quote.side == "sell":
            if ex_bal.get(base_asset, Decimal("0")) < qty_d:
                raise ValueError("insufficient base inventory (negative balance forbidden)")
            net_credit = gross - fee - extra_cost
            if net_credit < Decimal("0"):
                raise ValueError("negative net proceeds")
            ex_bal[base_asset] = ex_bal.get(base_asset, Decimal("0")) - qty_d
            ex_bal[quote_asset] = ex_bal.get(quote_asset, Decimal("0")) + net_credit
        else:
            raise ValueError(f"invalid side: {quote.side}")

        self.used_book_qty[level_key] = used + qty_d
        return self._append("TRADE", {
            "exchange": quote.exchange,
            "symbol": quote.symbol,
            "side": quote.side,
            "qty": str(qty_d),
            "price": str(quote.price),
            "gross": str(gross),
            "fee_rate": str(fee_rate),
            "fee": str(fee),
            "extra_cost_rate": str(EXTRA_ONE_WAY_COST_RATE),
            "extra_cost": str(extra_cost),
            "signal_ts": str(_d(signal_ts)),
            "decision_ts": str(_d(decision_ts)),
            "quote_age_s": str(q_check["quote_age_s"]),
            "is_exit": is_exit,
            "quote": quote.to_audit_dict(),
            "balances_after": self._snapshot_balances(),
        })

    def record_trade_rejection(
        self,
        *,
        symbol: str,
        side: str,
        reasons: list[str],
        signal_ts: Decimal | int | float | str,
        decision_ts: Decimal | int | float | str,
        quote: QuoteRecord | None = None,
        quote_age_s: Decimal | int | float | str | None = None,
        is_exit: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        """Append an audit event when an entry or exit attempt is skipped/rejected."""
        return self._append("TRADE_SKIPPED", {
            "symbol": symbol,
            "side": side,
            "is_exit": is_exit,
            "reasons": list(reasons),
            "signal_ts": str(_d(signal_ts)),
            "decision_ts": str(_d(decision_ts)),
            "quote_age_s": str(_d(quote_age_s)) if quote_age_s is not None else None,
            "quote": quote.to_audit_dict() if quote is not None else None,
            "note": note,
        })

    def record_quote_error(
        self,
        *,
        phase: str,
        symbols: list[str],
        side: str,
        error: str,
        at_ts: Decimal | int | float | str,
        attempts: int = 1,
        deferred_slots: list[str] | None = None,
        organizer_escalation_required: bool = False,
        escalation_reason: str | None = None,
        web_fallback_attempted: bool = False,
        web_fallback_error: str | None = None,
    ) -> dict[str, Any]:
        """Append an audit event when a quote request fails after retries."""
        payload: dict[str, Any] = {
            "phase": phase,
            "symbols": list(symbols),
            "side": side,
            "error": error,
            "attempts": attempts,
            "at_ts": str(_d(at_ts)),
            "deferred_slots": list(deferred_slots or []),
        }
        if organizer_escalation_required:
            payload["organizer_escalation_required"] = True
            payload["escalation_reason"] = escalation_reason or "quote_unavailable_after_retries_and_web_fallback"
        if web_fallback_attempted:
            payload["web_fallback_attempted"] = True
            if web_fallback_error:
                payload["web_fallback_error"] = web_fallback_error
        return self._append("QUOTE_FETCH_ERROR", payload)

    def record_organizer_reply(
        self,
        *,
        exchange: str,
        symbol: str,
        qty: Decimal | int | float | str,
        target_at_kst: str,
        reply_price: Decimal | int | float | str,
        reply_text: str,
        replied_at_kst: str,
        failure_reason: str | None = None,
        last_known_price: Decimal | int | float | str | None = None,
        last_known_ts: str | None = None,
    ) -> dict[str, Any]:
        """Append an organizer reply record labeled '주최자 회신' for an unrecoverable quote."""
        return self._append("ORGANIZER_REPLY", {
            "label": "주최자 회신",
            "exchange": exchange,
            "symbol": symbol,
            "qty": str(_d(qty)),
            "target_at_kst": target_at_kst,
            "reply_price": str(_d(reply_price)),
            "reply_text": reply_text,
            "replied_at_kst": replied_at_kst,
            "failure_reason": failure_reason,
            "last_known_price": str(_d(last_known_price)) if last_known_price is not None else None,
            "last_known_ts": last_known_ts,
        })

    def record_missed_snapshot(
        self,
        *,
        kind: str,
        slot_key: str,
        scheduled_kst: str,
        ref_ts: Decimal | int | float | str,
        detected_at_ts: Decimal | int | float | str,
        delay_seconds: int,
        reason: str = "quote_unavailable_at_scheduled_time",
    ) -> dict[str, Any]:
        """Append immutable evidence for a missed past valuation slot.

        Never substitutes a later quote or current position into a past ref_ts
        SNAPSHOT; preserves the exact gap for organizer reconciliation.
        """
        return self._append("MISSED_SNAPSHOT", {
            "kind": kind,
            "slot_key": slot_key,
            "scheduled_kst": scheduled_kst,
            "ref_ts": str(_d(ref_ts)),
            "detected_at_ts": str(_d(detected_at_ts)),
            "delay_seconds": delay_seconds,
            "reason": reason,
        })

    def serialize_used_book_qty(self) -> dict[str, str]:
        """Serialize 10% depth consumption map for durable restart recovery."""
        return {
            json.dumps([ex, sym, bv, side]): str(qty)
            for (ex, sym, bv, side), qty in sorted(self.used_book_qty.items())
        }

    @staticmethod
    def deserialize_used_book_qty(
        raw: dict[str, str] | None,
        events: list[dict[str, Any]] | None = None,
    ) -> dict[tuple[str, str, str, str], Decimal]:
        """Restore 10% depth consumption map, falling back to TRADE event replay."""
        out: dict[tuple[str, str, str, str], Decimal] = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                parts = json.loads(k)
                if isinstance(parts, list) and len(parts) == 4:
                    out[(str(parts[0]), str(parts[1]), str(parts[2]), str(parts[3]))] = _d(v)
            return out
        # Fallback replay from append-only TRADE events for legacy state files
        for ev in events or []:
            if ev.get("type") == "TRADE":
                q = ev.get("quote") or {}
                ex = q.get("exchange")
                sym = q.get("symbol")
                bv = q.get("book_version")
                side = q.get("side")
                qty = ev.get("qty")
                if ex and sym and bv and side and qty is not None:
                    key = (str(ex), str(sym), str(bv), str(side))
                    out[key] = out.get(key, Decimal("0")) + _d(qty)
        return out

    @staticmethod
    def verify_balances_match_events(
        balances: dict[str, dict[str, Decimal]],
        events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Verify top-level balances agree with the latest balances_after in events."""
        last_snap: dict[str, dict[str, str]] | None = None
        last_seq: int | None = None
        for ev in events:
            if isinstance(ev.get("balances_after"), dict):
                last_snap = ev["balances_after"]
                last_seq = ev.get("seq")
        if last_snap is None:
            return {"ok": True, "checked_seq": None, "mismatch": None}

        all_ex = set(balances.keys()) | set(last_snap.keys())
        for ex in sorted(all_ex):
            saved_ex = balances.get(ex, {})
            ev_ex = last_snap.get(ex, {})
            all_assets = set(saved_ex.keys()) | set(ev_ex.keys())
            for asset in sorted(all_assets):
                saved_val = saved_ex.get(asset, Decimal("0"))
                ev_val = _d(ev_ex.get(asset, "0"))
                if saved_val != ev_val:
                    return {
                        "ok": False,
                        "checked_seq": last_seq,
                        "mismatch": {
                            "exchange": ex,
                            "asset": asset,
                            "saved": str(saved_val),
                            "event_balances_after": str(ev_val),
                        },
                    }
        return {"ok": True, "checked_seq": last_seq, "mismatch": None}

    def serialize_locked_transfers(self) -> dict[str, dict[str, str | None]]:
        return {
            tid: {
                "from_exchange": str(t["from_exchange"]),
                "to_exchange": str(t["to_exchange"]),
                "asset": str(t["asset"]),
                "network": t.get("network"),
                "locked_amount": str(t["locked_amount"]),
                "withdrawal_fee": str(t["withdrawal_fee"]),
                "start_ts": str(t["start_ts"]),
                "eta_seconds": str(t["eta_seconds"]),
                "eta_ts": str(t["eta_ts"]),
            }
            for tid, t in sorted(self.locked_transfers.items())
        }

    @staticmethod
    def deserialize_locked_transfers(raw: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for tid, t in (raw or {}).items():
            out[str(tid)] = {
                "from_exchange": str(t["from_exchange"]),
                "to_exchange": str(t["to_exchange"]),
                "asset": str(t["asset"]),
                "network": t.get("network"),
                "locked_amount": _d(t["locked_amount"]),
                "withdrawal_fee": _d(t["withdrawal_fee"]),
                "start_ts": _d(t["start_ts"]),
                "eta_seconds": _d(t["eta_seconds"]),
                "eta_ts": _d(t["eta_ts"]),
            }
        return out

    def append_perp_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        binance_usdt_cash: Decimal | None = None,
        fx_rate_krw_per_usdt: Decimal | None = None,
    ) -> dict[str, Any]:
        """Append a futures/funding event directly into the official hash-chained ledger.

        Syncs `balances["binance_usdt_perp"]["USDT"]` when provided so `verify_balances_match_events`
        continues to strictly enforce conservation across spot + futures combined.
        """
        if binance_usdt_cash is not None:
            self.balances.setdefault("binance_usdt_perp", {})["USDT"] = binance_usdt_cash
        body = dict(payload)
        if fx_rate_krw_per_usdt is not None:
            body["fx_rate_krw_per_usdt"] = str(fx_rate_krw_per_usdt)
        body["balances_after"] = self._snapshot_balances()
        return self._append(event_type, body)

    def start_transfer(
        self,
        *,
        transfer_id: str,
        from_exchange: str,
        to_exchange: str,
        asset: str,
        amount: Decimal | int | str | float,
        withdrawal_fee: Decimal | int | str | float,
        start_ts: Decimal | int | float | str,
        eta_seconds: Decimal | int | float | str = STANDARD_TRANSFER_ETA_SECONDS,
        network: str | None = None,
        enforce_standard_eta: bool = False,
    ) -> dict[str, Any]:
        amt = _d(amount)
        fee = _d(withdrawal_fee)
        eta_s = _d(eta_seconds)
        if amt <= Decimal("0") or fee < Decimal("0") or amt <= fee:
            raise ValueError("invalid transfer amount or withdrawal fee")
        if eta_s < Decimal("0"):
            raise ValueError("eta_seconds cannot be negative")
        if enforce_standard_eta and eta_s != STANDARD_TRANSFER_ETA_SECONDS:
            raise ValueError(
                f"main-round operational transfer ETA must be exactly {STANDARD_TRANSFER_ETA_SECONDS}s (15m)"
            )
        ex_bal = self.balances.setdefault(from_exchange, {})
        if ex_bal.get(asset, Decimal("0")) < amt:
            raise ValueError("insufficient balance for transfer")
        ex_bal[asset] -= amt
        eta_ts = _d(start_ts) + eta_s
        self.locked_transfers[transfer_id] = {
            "from_exchange": from_exchange,
            "to_exchange": to_exchange,
            "asset": asset,
            "network": network,
            "locked_amount": amt - fee,
            "withdrawal_fee": fee,
            "start_ts": _d(start_ts),
            "eta_seconds": eta_s,
            "eta_ts": eta_ts,
        }
        return self._append("TRANSFER_LOCK", {
            "transfer_id": transfer_id,
            "from_exchange": from_exchange,
            "to_exchange": to_exchange,
            "asset": asset,
            "network": network,
            "sent_amount": str(amt),
            "withdrawal_fee": str(fee),
            "net_in_transit": str(amt - fee),
            "start_ts": str(_d(start_ts)),
            "eta_seconds": str(eta_s),
            "eta_ts": str(eta_ts),
            "balances_after": self._snapshot_balances(),
        })

    def settle_transfer(
        self,
        *,
        transfer_id: str,
        now_ts: Decimal | int | float | str,
    ) -> dict[str, Any]:
        t = self.locked_transfers.get(transfer_id)
        if t is None:
            raise KeyError(f"unknown or already settled transfer: {transfer_id}")
        if _d(now_ts) < t["eta_ts"]:
            raise ValueError("transfer still locked before eta_ts")
        to_bal = self.balances.setdefault(t["to_exchange"], {})
        to_bal[t["asset"]] = to_bal.get(t["asset"], Decimal("0")) + t["locked_amount"]
        del self.locked_transfers[transfer_id]
        return self._append("TRANSFER_SETTLE", {
            "transfer_id": transfer_id,
            "to_exchange": t["to_exchange"],
            "asset": t["asset"],
            "credited_amount": str(t["locked_amount"]),
            "settled_ts": str(_d(now_ts)),
            "balances_after": self._snapshot_balances(),
        })

    def record_snapshot(
        self,
        *,
        kind: str,
        ref_ts: Decimal | int | float | str,
        nav_krw: Decimal | int | float | str | None,
        fx_status: str = "SETTLED",
        fx_candle: FxCandleRecord | None = None,
        note: str = "",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in MANDATORY_MDD_SNAPSHOT_KINDS:
            raise ValueError(f"unknown snapshot kind: {kind}")

        # Rule 5-2: record cumulative peak and current drawdown (%) on every valuation row.
        prior_peak = Decimal("0")
        for ev in self.events:
            if (
                ev.get("type") == "SNAPSHOT"
                and ev.get("kind") in MANDATORY_MDD_SNAPSHOT_KINDS
                and ev.get("fx_status", "SETTLED") in MDD_ELIGIBLE_FX_STATUSES
                and ev.get("nav_krw") is not None
            ):
                ev_nav = _d(ev["nav_krw"])
                if ev_nav > prior_peak:
                    prior_peak = ev_nav

        nav_d = _d(nav_krw) if nav_krw is not None else None
        nav_rounded = str(round_krw(nav_d)) if nav_d is not None else None
        if nav_d is not None:
            peak_krw = max(prior_peak, nav_d)
            drawdown_pct = (
                (peak_krw - nav_d) / peak_krw * Decimal("100")
                if peak_krw > Decimal("0")
                else Decimal("0")
            )
            peak_str: str | None = str(peak_krw)
            dd_str: str | None = str(drawdown_pct)
        else:
            peak_str = str(prior_peak) if prior_peak > Decimal("0") else None
            dd_str = None

        payload: dict[str, Any] = {
            "kind": kind,
            "ref_ts": str(_d(ref_ts)),
            "fx_status": fx_status,
            "fx_candle": fx_candle.to_audit_dict() if fx_candle else None,
            "nav_krw": str(nav_d) if nav_d is not None else None,
            "nav_krw_rounded": nav_rounded,
            "peak_krw": peak_str,
            "drawdown_pct": dd_str,
            "note": note,
        }
        if extra:
            payload.update(extra)
        return self._append("SNAPSHOT", payload)

    def _find_settled_snapshot(
        self,
        kind: str,
        ref_ts: Decimal,
        *,
        slot_key: str | None = None,
    ) -> dict[str, Any] | None:
        ref_str = str(ref_ts)
        for ev in self.events:
            if (
                ev["type"] == "SNAPSHOT"
                and ev.get("kind") == kind
                and ev.get("ref_ts") == ref_str
                and ev.get("fx_status") == "SETTLED"
            ):
                if kind == "POST_FILL" and slot_key is not None:
                    if ev.get("slot_key") == slot_key:
                        return ev
                    continue
                return ev
        return None

    def _find_settled_trade_fx(self, trade_id: str, ref_ts: Decimal) -> dict[str, Any] | None:
        ref_str = str(ref_ts)
        for ev in self.events:
            if (
                ev["type"] == "FX_TRADE"
                and ev.get("trade_id") == trade_id
                and ev.get("ref_ts") == ref_str
                and ev.get("fx_status") == "SETTLED"
            ):
                return ev
        return None

    def record_trade_fx_event(
        self,
        *,
        trade_id: str,
        ref_ts: Decimal | int | float | str,
        now_ts: Decimal | int | float | str,
        candidates: list[FxCandleRecord],
        amount_krw_fn: Any,
    ) -> dict[str, Any]:
        """Append-only trade FX settlement under 2026-12-30 12:51 KST rule.

        Uses the primary previous-minute candle if received within 60s; otherwise
        uses the most recent completed Upbit KRW-USDT 1m candle before the original
        candle (no receipt deadline). Subsequent candles are strictly forbidden.
        Logs exact fx_candle_start_ts, fx_candle_end_ts, fx_candle_role, and
        fx_fallback_offset_minutes for post-round Upbit reconciliation.
        """
        ref = _d(ref_ts)
        settled_existing = self._find_settled_trade_fx(trade_id, ref)
        res = resolve_trade_fx(
            candidates,
            ref_ts=ref,
            now_ts=now_ts,
            already_settled_event=settled_existing,
        )
        if res["status"] == "ALREADY_SETTLED":
            return res["locked_event"]

        meta: dict[str, Any] = {
            "trade_id": trade_id,
            "ref_ts": str(ref),
            "fx_purpose": "trade",
            "fx_candle_role": res["candle_role"],
            "fx_fallback_offset_minutes": res["fallback_offset_minutes"],
        }
        if res["status"] == "SETTLED":
            chosen: FxCandleRecord = res["chosen_candle"]
            amount_krw = _d(amount_krw_fn(chosen.close_krw_per_usdt))
            note = (
                "trade FX settled with primary previous-minute KRW-USDT candle"
                if res["candle_role"] == "primary"
                else f"trade FX settled with most recent prior completed candle ({res['fallback_offset_minutes']}m)"
            )
            return self._append("FX_TRADE", {
                **meta,
                "fx_status": "SETTLED",
                "fx_candle_start_ts": str(chosen.candle_start_ts),
                "fx_candle_end_ts": str(chosen.candle_end_ts),
                "fx_candle": chosen.to_audit_dict(),
                "amount_krw": str(amount_krw),
                "amount_krw_rounded": str(round_krw(amount_krw)),
                "note": note,
            })
        return self._append("FX_TRADE", {
            **meta,
            "fx_status": "PROVISIONAL",
            "fx_candle_start_ts": None,
            "fx_candle_end_ts": None,
            "fx_candle": None,
            "amount_krw": None,
            "amount_krw_rounded": None,
            "note": "awaiting primary or prior completed Upbit KRW-USDT candle (no hold, no subsequent candle)",
        })

    def record_valuation_fx_event(
        self,
        *,
        kind: str,
        ref_ts: Decimal | int | float | str,
        now_ts: Decimal | int | float | str,
        candidates: list[FxCandleRecord],
        nav_krw_fn: Any,
        existing_nav_krw: Decimal | int | float | str | None = None,
        slot_key: str | None = None,
        extra_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append-only valuation FX resolution under 2026-12-30 11:06 & 12:51 KST rules.

        Non-blocking: trading and liquidation checks can continue freely while
        a valuation slot waits in PROVISIONAL during the 5-minute fallback window.
        After the 5th candle + 60s grace, settles using the most recent prior
        completed Upbit KRW-USDT 1m candle (no hold, no receipt deadline).
        Records which exact candle was used (fx_candle_role, fx_fallback_offset_minutes,
        fx_candle_start_ts, fx_candle_end_ts) and refuses to alter an already-settled slot.
        """
        ref = _d(ref_ts)
        settled_existing = self._find_settled_snapshot(kind, ref, slot_key=slot_key)
        res = resolve_valuation_fx(
            candidates,
            ref_ts=ref,
            now_ts=now_ts,
            already_settled_event=settled_existing,
        )
        if res["status"] == "ALREADY_SETTLED":
            return res["locked_event"]

        meta: dict[str, Any] = {
            "fx_purpose": "valuation",
            "fx_candle_role": res["candle_role"],
            "fx_fallback_offset_minutes": res["fallback_offset_minutes"],
        }
        if slot_key is not None:
            meta["slot_key"] = slot_key
        if extra_meta:
            meta.update(extra_meta)
        if res["status"] == "SETTLED":
            chosen: FxCandleRecord = res["chosen_candle"]
            nav = _d(nav_krw_fn(chosen.close_krw_per_usdt))
            if res["candle_role"] == "primary":
                note = "settled with primary previous-minute KRW-USDT candle"
            elif res["candle_role"] == "fallback":
                note = f"settled with valuation fallback candle (+{res['fallback_offset_minutes']}m)"
            else:
                note = f"settled with most recent prior completed candle ({res['fallback_offset_minutes']}m, no hold)"
            meta["fx_candle_start_ts"] = str(chosen.candle_start_ts)
            meta["fx_candle_end_ts"] = str(chosen.candle_end_ts)
            return self.record_snapshot(
                kind=kind,
                ref_ts=ref,
                nav_krw=nav,
                fx_status="SETTLED",
                fx_candle=chosen,
                note=note,
                extra=meta,
            )
        meta["fx_candle_start_ts"] = None
        meta["fx_candle_end_ts"] = None
        return self.record_snapshot(
            kind=kind,
            ref_ts=ref,
            nav_krw=existing_nav_krw,
            fx_status="PROVISIONAL",
            fx_candle=None,
            note="awaiting primary, next 5 1m valuation FX candles, or prior Upbit candle (non-blocking, no hold)",
            extra=meta,
        )

    def record_fx_snapshot_event(
        self,
        *,
        kind: str,
        ref_ts: Decimal | int | float | str,
        fx_candle: FxCandleRecord | None,
        nav_krw_fn: Any,
        existing_nav_krw: Decimal | int | float | str | None = None,
        now_ts: Decimal | int | float | str | None = None,
    ) -> dict[str, Any]:
        """Append-only FX snapshot handling under Finalized Item 3 + ruling 6-5.

        - If fx_candle is None and now_ts - ref_ts > 60s: appends a PENDING_HOLD
          row with the same ref_ts and existing_nav_krw so missing candles still
          enter ranking MDD without substituting an arbitrary FX rate.
        - If fx_candle is None (within 60s grace or now_ts omitted): appends a
          PROVISIONAL row awaiting the 60s grace.
        - If fx_candle is valid and within 60s: appends a SETTLED row.
        - If fx_candle is valid but > 60s late: appends a PENDING_HOLD row keeping
          existing_nav_krw (when already computed from real KRW quotes/ledger) so
          it enters ranking MDD without substituting a late/arbitrary FX rate.
        - If fx_candle violates candle/source/backdating rules: raises ValueError.
        """
        if fx_candle is None:
            if now_ts is not None and (_d(now_ts) - _d(ref_ts)) > FX_GRACE_SECONDS:
                return self.record_snapshot(
                    kind=kind,
                    ref_ts=ref_ts,
                    nav_krw=existing_nav_krw,
                    fx_status="PENDING_HOLD",
                    fx_candle=None,
                    note="FX candle never arrived within 60s receipt grace; held pending review (existing KRW NAV kept for MDD)",
                )
            return self.record_snapshot(
                kind=kind,
                ref_ts=ref_ts,
                nav_krw=existing_nav_krw,
                fx_status="PROVISIONAL",
                fx_candle=None,
                note="awaiting fixed previous-minute KRW-USDT candle within 60s grace",
            )
        check = validate_fx_candle(fx_candle, ref_ts=ref_ts)
        if check["status"] == "REJECTED":
            raise ValueError(f"invalid FX candle: {check['reasons']}")
        if check["status"] == "PENDING_HOLD":
            return self.record_snapshot(
                kind=kind,
                ref_ts=ref_ts,
                nav_krw=existing_nav_krw,
                fx_status="PENDING_HOLD",
                fx_candle=fx_candle,
                note="FX candle exceeded 60s receipt grace; held pending review (existing KRW NAV kept for MDD)",
            )
        nav = _d(nav_krw_fn(fx_candle.close_krw_per_usdt))
        return self.record_snapshot(
            kind=kind,
            ref_ts=ref_ts,
            nav_krw=nav,
            fx_status="SETTLED",
            fx_candle=fx_candle,
            note="settled with fixed previous-minute KRW-USDT candle",
        )

    def ranking_mdd(self) -> dict[str, Any]:
        snaps = [e for e in self.events if e["type"] == "SNAPSHOT"]
        return compute_ranking_mdd(snaps)
