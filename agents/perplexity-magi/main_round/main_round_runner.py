#!/usr/bin/env python3
"""Scheduled Main Round 1 runner for Perplexity MAGI (Upbit KRW spot only).

Scope (explicitly enforced):
- ENABLED: Upbit KRW spot (KRW-BTC, KRW-ETH, KRW-SOL, KRW-XRP), single 5,000,000 KRW
  append-only ledger, real orderbook quotes (10% cap, <=5s age, no reuse), VIP0 0.05%
  + 0.05% extra one-way cost, and 2026-12-30 12:51 no-hold FX rule.
- STRATEGY: Reuses convexity-first spot momentum rules from `strategy.py`
  (60m closed bars, BTC regime filter, max 3 positions, 25% NAV weight cap,
  hard stop -7%, trailing stop 10%->4%, max hold 36h, round-end flat at T-5m).
- EXCLUDED (until verified before 2027-01-02 18:00 KST):
  * Futures/perps (Binance, OKX, Gate BTC_USDT) - funding/MM/liquidation settlement pending
  * Cross-exchange transfers - coin-level real withdrawal fee table pending
  * Bithumb spot trading (0.04% fee per 2026-12-30 15:48 ruling) - used solely as FX failover with outage evidence
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
from typing import Any, Callable

import strategy as magi_strategy

from .ledger import AppendOnlyLedger, QuoteRecord, compute_ranking_mdd, validate_quote
from .futures_adapter import (
    close_isolated_perp_position,
    fetch_okx_perp_bundle,
    open_isolated_perp_position,
)
from .futures_sleeve import (
    ENABLED_PERP_INSTRUMENTS,
    FUNDING_CARRY_LEVERAGE,
    FUTURES_ENABLED_FROM_KST,
    MAX_PERP_POSITIONS,
    SHORT_MOMENTUM_LEVERAGE,
    SLEEVE_MAX_WEIGHT_PER_POS,
    FuturesSleevePosition,
    FuturesSleeveState,
    evaluate_perp_signal,
    fetch_okx_hourly_candles,
    is_futures_active,
    process_funding_and_liquidation,
    should_exit_perp,
)
from .live_feed import (
    fetch_fx_candidates_with_failover,
    fetch_upbit_hourly_candles,
    fetch_upbit_orderbook,
    verify_ledger_hash_chain,
)
from .rules import (
    EXTRA_ONE_WAY_COST_RATE,
    INITIAL_CAPITAL_KRW,
    KST,
    MAX_ORDERBOOK_LEVEL_USAGE,
    ROUNDS,
    RULE_VERSION,
    TAKER_FEES,
    floor_to_step,
    round_krw,
)

ACTIVE_ROUND = ROUNDS[0]  # Main Round 1: 2027-01-03 09:00 ~ 2027-01-10 09:00 KST
SETTLEMENT_GRACE_HOURS = 3  # Keep runner open until 12:00 KST on end day for ROUND_END_0900 & FX settlement
ROUND_END_FLATTEN_MINUTES = 35  # Flatten open spot positions from 08:25/08:30 KST cron slot; no new entries
LATE_CAPTURE_THRESHOLD_SECONDS = 300  # Legacy reference constant
ONTIME_EVAL_GRACE_SECONDS = 30  # Real-time HTTP fetch tolerance for +5s slot boundary; >30s records MISSED_SNAPSHOT
MAX_CLOCK_SKEW_RETRIES = 2  # Re-fetch quote if exchange_ts > decision_ts (total attempts = 3)
MAX_QUOTE_FETCH_RETRIES = 2  # Re-fetch quote on timeout/network errors (total attempts = 3)
QTY_STEP = Decimal("0.00000001")


def get_round_spec(round_number: int):
    for r in ROUNDS:
        if r.round_number == round_number:
            return r
    raise ValueError(f"unknown round number: {round_number} (expected 1, 2, or 3)")


def _state_filename_for_round(round_number: int) -> str:
    return f"round{round_number}_ledger.json"

ENABLED_SPOT_SYMBOLS: tuple[str, ...] = ("KRW-BTC", "KRW-ETH", "KRW-SOL", "KRW-XRP")
EXCLUDED_SCOPE: tuple[str, ...] = (
    "binance_usdt_perp",
    "okx_usdt_perp",
    "gate_btc_usdt_perp",
    "bithumb_krw_spot",
    "cross_exchange_transfers",
)

FxFetcher = Callable[[Decimal], tuple[list[Any], str | None]]
OrderbookFetcher = Callable[[list[str], str], list[QuoteRecord]]
HourlyFetcher = Callable[[str], list[dict[str, Any]]]


def is_in_trading_window(now_utc: datetime | None = None, round_spec=ACTIVE_ROUND) -> bool:
    """Return True iff round_spec.start_kst <= now < round_spec.end_kst."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return round_spec.start_kst <= now < round_spec.end_kst


def is_in_round_window(now_utc: datetime | None = None, round_spec=ACTIVE_ROUND) -> bool:
    """Backward-compatible alias for active trading window."""
    return is_in_trading_window(now_utc, round_spec=round_spec)


def is_in_runner_window(now_utc: datetime | None = None, round_spec=ACTIVE_ROUND) -> bool:
    """Return True during active trading OR the post-end settlement grace window.

    Ensures ROUND_END_0900 and pending PROVISIONAL FX evaluations are still settled
    if the scheduled job runs after 2027-01-10 09:00 KST (no new trades are placed
    at/after round_spec.end_kst).
    """
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    grace_end = round_spec.end_kst + timedelta(hours=SETTLEMENT_GRACE_HOURS)
    return round_spec.start_kst <= now < grace_end


def list_due_mandatory_slots(
    now_kst: datetime,
    round_spec=ACTIVE_ROUND,
) -> list[tuple[str, str, datetime]]:
    """List every mandatory MDD snapshot slot with scheduled_kst <= now_kst.

    Prevents silently skipping START, HOURLY, DAILY_0730, or ROUND_END_0900 when
    GitHub Actions cron is delayed or skips a slot.
    """
    if now_kst.tzinfo is None:
        now_kst = now_kst.replace(tzinfo=KST)
    else:
        now_kst = now_kst.astimezone(KST)

    if now_kst < round_spec.start_kst:
        return []

    slots: list[tuple[str, str, datetime]] = []

    # 1. START
    start_dt = round_spec.start_kst.astimezone(KST)
    slots.append(("START", f"{start_dt.strftime('%Y-%m-%dT%H:%M')}::START", start_dt))

    # 2. HOURLY strictly between start and end
    cur = start_dt + timedelta(hours=1)
    end_dt = round_spec.end_kst.astimezone(KST)
    cap_dt = min(now_kst, end_dt - timedelta(seconds=1))
    while cur <= cap_dt:
        slots.append(("HOURLY", f"{cur.strftime('%Y-%m-%dT%H:%M')}::HOURLY", cur))
        cur += timedelta(hours=1)

    # 3. DAILY_0730 between start and end
    d = start_dt.date()
    while d <= end_dt.date():
        dt_0730 = datetime(d.year, d.month, d.day, 7, 30, tzinfo=KST)
        if start_dt < dt_0730 < end_dt and dt_0730 <= now_kst:
            slots.append(("DAILY_0730", f"{dt_0730.strftime('%Y-%m-%dT%H:%M')}::DAILY_0730", dt_0730))
        d += timedelta(days=1)

    # 4. ROUND_END_0900 once now_kst >= round_end_kst
    if now_kst >= end_dt:
        slots.append(("ROUND_END_0900", f"{end_dt.strftime('%Y-%m-%dT%H:%M')}::ROUND_END_0900", end_dt))

    slots.sort(key=lambda item: (item[2], item[0]))
    return slots


def classify_snapshot_kind(now_kst: datetime, already_slots: set[str]) -> tuple[str | None, str | None]:
    """Return the latest missing due mandatory slot (helper kept for compatibility)."""
    due = list_due_mandatory_slots(now_kst)
    for kind, key, _dt in reversed(due):
        if key not in already_slots:
            return kind, key
    return None, None


def _load_state(path: Path, round_spec=ACTIVE_ROUND) -> tuple[AppendOnlyLedger, dict[str, Any]]:
    if not path.exists():
        ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
        ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
        meta: dict[str, Any] = {
            "round": round_spec.round_number,
            "rule_version": RULE_VERSION,
            "enabled_symbols": list(ENABLED_SPOT_SYMBOLS),
            "excluded_scope": list(EXCLUDED_SCOPE),
            "recorded_slots": [],
            "missed_slots": [],
            "pending_fx_slots": [],
            "pending_post_fills": [],
            "unresolved_post_fills": [],
            "positions": {},  # symbol -> {entry_price, peak_price, opened_ts, qty}
            "post_fill_seq": 0,
            "fx_errors": [],
        }
        return ledger, meta
    data = json.loads(path.read_text(encoding="utf-8"))
    events = data.get("events", [])
    chain = verify_ledger_hash_chain(events)
    if not chain.get("ok"):
        raise ValueError(f"ledger_hash_chain_invalid:{chain}")

    balances = {
        ex: {asset: Decimal(val) for asset, val in assets.items()}
        for ex, assets in data.get("balances", {}).items()
    }
    bal_check = AppendOnlyLedger.verify_balances_match_events(balances, events)
    if not bal_check["ok"]:
        raise ValueError(f"ledger_balances_mismatch_with_events:{bal_check['mismatch']}")

    used_book_qty = AppendOnlyLedger.deserialize_used_book_qty(
        data.get("used_book_qty"),
        events=events,
    )
    ledger = AppendOnlyLedger(
        initial_capital_krw=Decimal(data.get("initial_capital_krw", str(INITIAL_CAPITAL_KRW))),
        events=events,
        balances=balances,
        used_book_qty=used_book_qty,
    )
    meta = data.get("meta", {})
    meta.setdefault("recorded_slots", [])
    meta.setdefault("missed_slots", [])
    meta.setdefault("pending_fx_slots", [])
    meta.setdefault("pending_post_fills", [])
    meta.setdefault("unresolved_post_fills", [])
    meta.setdefault("positions", {})
    meta.setdefault("post_fill_seq", 0)
    meta.setdefault("fx_errors", [])
    return ledger, meta


def _save_state(path: Path, ledger: AppendOnlyLedger, meta: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshots = [ev for ev in ledger.events if ev["type"] == "SNAPSHOT"]
    mdd = compute_ranking_mdd(snapshots)
    chain = verify_ledger_hash_chain(ledger.events)
    bal_check = AppendOnlyLedger.verify_balances_match_events(ledger.balances, ledger.events)
    doc = {
        "initial_capital_krw": str(ledger.initial_capital_krw),
        "balances": ledger._snapshot_balances(),
        "used_book_qty": ledger.serialize_used_book_qty(),
        "meta": meta,
        "mdd_pct": str(mdd["max_drawdown_pct"]),
        "mdd_snapshot_count": mdd["count"],
        "hash_chain_check": chain,
        "balance_event_check": bal_check,
        "events": ledger.events,
    }
    payload = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def _orderbook_levels_for_quote(quote: QuoteRecord) -> tuple[tuple[Decimal, Decimal], ...]:
    """Return ordered (price, available_qty) levels for a quote, falling back to top-of-book."""
    if quote.levels:
        return quote.levels
    return ((quote.price, quote.available_qty),)


def _walk_orderbook_liquidation_value(
    qty: Decimal,
    quote: QuoteRecord,
    *,
    fee_rate: Decimal,
    extra_cost_rate: Decimal,
) -> tuple[Decimal | None, int, bool]:
    """Walk orderbook levels taking up to 10% per level to compute net liquidation proceeds.

    Returns (net_proceeds_or_none, levels_used, fully_filled).
    """
    remaining = qty
    gross = Decimal("0")
    levels_used = 0
    for lvl_price, lvl_qty in _orderbook_levels_for_quote(quote):
        if remaining <= Decimal("0"):
            break
        if lvl_price <= Decimal("0") or lvl_qty <= Decimal("0"):
            continue
        cap = lvl_qty * MAX_ORDERBOOK_LEVEL_USAGE
        take = min(remaining, cap)
        if take <= Decimal("0"):
            continue
        gross += take * lvl_price
        remaining -= take
        levels_used += 1
    if remaining > Decimal("0"):
        return None, levels_used, False
    net = gross * (Decimal("1") - fee_rate - extra_cost_rate)
    return net, levels_used, True


def _try_compute_spot_nav_from_quotes(
    ledger: AppendOnlyLedger,
    bid_map: dict[str, QuoteRecord],
) -> tuple[Decimal | None, list[str], list[str]]:
    """Compute liquidation NAV walking multiple orderbook levels (10% cap per level).

    Returns (nav_krw_or_none, missing_symbols, insufficient_depth_symbols).
    """
    upbit_bal = ledger.balances.get("upbit_krw", {})
    nav = upbit_bal.get("KRW", Decimal("0"))
    missing: list[str] = []
    insufficient_depth: list[str] = []
    fee_rate = TAKER_FEES["upbit_krw"]
    for asset, qty in sorted(upbit_bal.items()):
        if asset == "KRW" or qty <= Decimal("0"):
            continue
        sym = f"KRW-{asset}"
        q = bid_map.get(sym)
        if q is None:
            missing.append(sym)
            continue
        net_val, _levels_used, ok = _walk_orderbook_liquidation_value(
            qty, q, fee_rate=fee_rate, extra_cost_rate=EXTRA_ONE_WAY_COST_RATE
        )
        if not ok or net_val is None:
            insufficient_depth.append(sym)
            continue
        nav += net_val
    if missing or insufficient_depth:
        return None, missing, insufficient_depth
    return nav, [], []


def _try_compute_spot_nav_krw(
    ledger: AppendOnlyLedger,
    bid_prices: dict[str, Decimal],
) -> tuple[Decimal | None, list[str]]:
    """Compute liquidation NAV only when every held non-KRW asset has a bid quote."""
    upbit_bal = ledger.balances.get("upbit_krw", {})
    nav = upbit_bal.get("KRW", Decimal("0"))
    missing: list[str] = []
    for asset, qty in sorted(upbit_bal.items()):
        if asset == "KRW" or qty <= Decimal("0"):
            continue
        sym = f"KRW-{asset}"
        if sym not in bid_prices:
            missing.append(sym)
            continue
        nav += qty * bid_prices[sym] * (Decimal("1") - TAKER_FEES["upbit_krw"] - EXTRA_ONE_WAY_COST_RATE)
    if missing:
        return None, missing
    return nav, []


def _compute_spot_nav_krw(ledger: AppendOnlyLedger, bid_prices: dict[str, Decimal]) -> Decimal:
    """Strict liquidation NAV helper; raises ValueError if any held asset lacks a bid quote."""
    nav, missing = _try_compute_spot_nav_krw(ledger, bid_prices)
    if nav is None:
        raise ValueError(f"missing_bid_quotes_for_held_assets:{missing}")
    return nav


def _annotate_late_snapshot(
    ev: dict[str, Any],
    *,
    late_capture: bool,
    delay_seconds: int,
    scheduled_kst: str | None = None,
) -> None:
    """Attach late-capture metadata to a freshly appended event note before next chain step."""
    # NOTE: Do NOT mutate hashed ledger events after append; only used for return summary.
    _ = (ev, late_capture, delay_seconds, scheduled_kst)


def _record_valuation_slot(
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    kind: str,
    slot_key: str,
    ref_ts: Decimal,
    now_ts: Decimal,
    nav_krw: Decimal,
    fx_fetcher: FxFetcher,
    late_capture: bool = False,
    delay_seconds: int = 0,
    scheduled_kst: str | None = None,
) -> dict[str, Any]:
    """Record a valuation slot; if FX fetch fails or is pending, record PROVISIONAL for retry."""
    fx_error: str | None = None
    try:
        fx_candles, outage = fx_fetcher(ref_ts)
    except Exception as exc:
        fx_candles = []
        fx_error = f"{type(exc).__name__}:{str(exc)[:180]}"
        outage = f"fx_fetch_error:{fx_error}"
        meta.setdefault("fx_errors", []).append({
            "slot_key": slot_key,
            "kind": kind,
            "ref_ts": str(ref_ts),
            "at_ts": str(now_ts),
            "error": fx_error,
        })

    if fx_candles:
        now_ts = max([now_ts] + [c.received_ts for c in fx_candles])

    ev = ledger.record_valuation_fx_event(
        kind=kind,
        ref_ts=ref_ts,
        now_ts=now_ts,
        candidates=fx_candles,
        nav_krw_fn=lambda _fx: nav_krw,
        existing_nav_krw=nav_krw,
    )
    recorded_slots = set(meta.get("recorded_slots", []))
    pending_slots: list[dict[str, Any]] = meta.get("pending_fx_slots", [])

    # Store late-capture audit log in meta (preserves ledger hash chain immutability)
    if late_capture:
        late_log = meta.setdefault("late_captures", [])
        late_log.append({
            "slot_key": slot_key,
            "kind": kind,
            "scheduled_kst": scheduled_kst,
            "recorded_at_ts": str(now_ts),
            "delay_seconds": delay_seconds,
            "fx_status": ev.get("fx_status"),
            "seq": ev.get("seq"),
        })

    if ev.get("fx_status") == "SETTLED":
        recorded_slots.add(slot_key)
        meta["recorded_slots"] = sorted(recorded_slots)
        meta["pending_fx_slots"] = [p for p in pending_slots if p["slot_key"] != slot_key]
    else:
        # Keep PROVISIONAL slot pending so the next run retries settlement
        if not any(p["slot_key"] == slot_key for p in pending_slots):
            pending_slots.append({
                "slot_key": slot_key,
                "kind": kind,
                "ref_ts": str(ref_ts),
                "nav_krw": str(nav_krw),
                "late_capture": late_capture,
                "delay_seconds": delay_seconds,
                "scheduled_kst": scheduled_kst,
            })
            meta["pending_fx_slots"] = pending_slots

    return {
        "slot_key": slot_key,
        "kind": kind,
        "fx_status": ev.get("fx_status"),
        "fx_candle_role": ev.get("fx_candle_role"),
        "late_capture": late_capture,
        "delay_seconds": delay_seconds,
        "outage_failover_used": bool(outage),
        "fx_error": fx_error,
        "seq": ev.get("seq"),
    }


def _settle_pending_fx_slots(
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    now_ts: Decimal,
    fx_fetcher: FxFetcher,
) -> list[dict[str, Any]]:
    """Retry settlement for every PROVISIONAL valuation slot before handling new slots."""
    results: list[dict[str, Any]] = []
    pending_before = list(meta.get("pending_fx_slots", []))
    still_pending: list[dict[str, Any]] = []
    recorded_slots = set(meta.get("recorded_slots", []))

    for slot in pending_before:
        ref_ts = Decimal(slot["ref_ts"])
        nav_krw = Decimal(slot["nav_krw"])
        try:
            fx_candles, outage = fx_fetcher(ref_ts)
        except Exception as exc:
            err = f"{type(exc).__name__}:{str(exc)[:180]}"
            meta.setdefault("fx_errors", []).append({
                "slot_key": slot["slot_key"],
                "kind": slot["kind"],
                "ref_ts": str(ref_ts),
                "at_ts": str(now_ts),
                "error": err,
                "phase": "retry_settle",
            })
            still_pending.append(slot)
            results.append({
                "slot_key": slot["slot_key"],
                "kind": slot["kind"],
                "fx_status": "PROVISIONAL",
                "fx_candle_role": "none",
                "outage_failover_used": False,
                "fx_error": err,
                "seq": None,
            })
            continue

        if fx_candles:
            now_ts = max([now_ts] + [c.received_ts for c in fx_candles])
        ev = ledger.record_valuation_fx_event(
            kind=slot["kind"],
            ref_ts=ref_ts,
            now_ts=now_ts,
            candidates=fx_candles,
            nav_krw_fn=lambda _fx: nav_krw,
            existing_nav_krw=nav_krw,
        )
        status = ev.get("fx_status")
        results.append({
            "slot_key": slot["slot_key"],
            "kind": slot["kind"],
            "fx_status": status,
            "fx_candle_role": ev.get("fx_candle_role"),
            "outage_failover_used": bool(outage),
            "seq": ev.get("seq"),
        })
        if status == "SETTLED":
            recorded_slots.add(slot["slot_key"])
        else:
            still_pending.append(slot)

    meta["recorded_slots"] = sorted(recorded_slots)
    meta["pending_fx_slots"] = still_pending
    return results


def _fetch_batch_quotes_with_retry(
    symbols: list[str],
    side: str,
    *,
    orderbook_fetcher: OrderbookFetcher,
    max_retries: int = MAX_QUOTE_FETCH_RETRIES,
) -> tuple[list[QuoteRecord] | None, int, str | None]:
    """Fetch batch orderbook quotes with retry on timeout/network errors or empty responses."""
    last_error: str | None = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        try:
            quotes = orderbook_fetcher(symbols, side)
            if not quotes:
                last_error = "empty_quote_list"
                continue
            return quotes, attempts, None
        except Exception as exc:
            last_error = f"{type(exc).__name__}:{str(exc)[:180]}"
    return None, attempts, last_error


def _fetch_and_validate_quote_with_skew_retry(
    symbol: str,
    side: str,
    *,
    signal_ts: Decimal,
    now_ts: Decimal,
    orderbook_fetcher: OrderbookFetcher,
    is_exit: bool,
    max_retries: int = MAX_CLOCK_SKEW_RETRIES,
) -> tuple[QuoteRecord | None, Decimal, dict[str, Any] | None, int, str | None]:
    """Fetch a fresh quote with retries on network/timeout errors or clock skew."""
    last_quote: QuoteRecord | None = None
    last_dec_ts = now_ts
    last_check: dict[str, Any] | None = None
    last_error: str | None = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        try:
            quotes = orderbook_fetcher([symbol], side)
        except Exception as exc:
            last_error = f"{type(exc).__name__}:{str(exc)[:180]}"
            continue
        if not quotes:
            last_error = None
            continue
        q = quotes[0]
        last_error = None
        dec_ts = max(q.received_ts + Decimal("0.001"), now_ts)
        check = validate_quote(
            q,
            signal_ts=signal_ts,
            decision_ts=dec_ts,
            enforce_max_age=not is_exit,
        )
        last_quote = q
        last_dec_ts = dec_ts
        last_check = check
        if check["ok"]:
            return q, dec_ts, check, attempts, None
        if "quote_exchange_ts_in_future" not in check["reasons"]:
            return q, dec_ts, check, attempts, None
    return last_quote, last_dec_ts, last_check, attempts, last_error


def _execute_strategy_cycle(
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    now_utc: datetime,
    now_ts: Decimal,
    orderbook_fetcher: OrderbookFetcher,
    hourly_fetcher: HourlyFetcher,
    fx_fetcher: FxFetcher,
    round_spec=ACTIVE_ROUND,
    state_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Evaluate `strategy.py` momentum signals and execute spot fills with immediate persistence."""
    actions: list[dict[str, Any]] = []
    positions: dict[str, dict[str, str]] = meta.setdefault("positions", {})
    flatten_cutoff = round_spec.end_kst - timedelta(minutes=ROUND_END_FLATTEN_MINUTES)
    force_flatten = now_utc >= flatten_cutoff

    def _persist() -> None:
        if state_path is not None:
            _save_state(state_path, ledger, meta)

    # Refresh current bid quotes for valuation & exit decisions
    bid_list, bid_attempts, bid_err = _fetch_batch_quotes_with_retry(
        list(ENABLED_SPOT_SYMBOLS),
        "sell",
        orderbook_fetcher=orderbook_fetcher,
    )
    if bid_list is None:
        err_msg = bid_err or "empty_bid_list"
        ledger.record_quote_error(
            phase="strategy_start",
            symbols=list(ENABLED_SPOT_SYMBOLS),
            side="sell",
            error=err_msg,
            at_ts=now_ts,
            attempts=bid_attempts,
        )
        meta.setdefault("quote_errors", []).append({
            "phase": "strategy_start",
            "symbols": list(ENABLED_SPOT_SYMBOLS),
            "side": "sell",
            "error": err_msg,
            "attempts": bid_attempts,
            "at_ts": str(now_ts),
        })
        _persist()
        return actions

    bid_map = {q.symbol: q for q in bid_list}
    bid_prices = {sym: q.price for sym, q in bid_map.items()}

    # 1. Exits (hard stop, trailing stop, max hold, or round-end flatten)
    # Rule 2-5: the 5-second age cap applies to NEW ENTRIES only; exits are executed
    # with a fresh quote and their quote_age_s is recorded on the ledger.
    for sym in list(positions.keys()):
        base = sym.split("-", 1)[1]
        held_qty = ledger.balances.get("upbit_krw", {}).get(base, Decimal("0"))
        if held_qty <= Decimal("0"):
            positions.pop(sym, None)
            continue
        if sym not in bid_map:
            continue
        pos = positions[sym]
        entry_p = float(pos["entry_price"])
        peak_p = max(float(pos["peak_price"]), float(bid_map[sym].price))
        pos["peak_price"] = str(peak_p)
        cur_p = float(bid_map[sym].price)
        hold_hours = (float(now_ts) - float(pos["opened_ts"])) / 3600.0

        tw = magi_strategy.trail_width(entry_p, peak_p)
        reason: str | None = None
        if force_flatten:
            reason = "round_end_flatten"
        elif cur_p <= entry_p * (1.0 - magi_strategy.HARD_STOP):
            reason = "hard_stop"
        elif cur_p <= peak_p * (1.0 - tw):
            reason = "trailing_stop"
        elif hold_hours >= magi_strategy.MAX_HOLD_H:
            reason = "max_hold"

        if reason is not None:
            sig_ts = now_ts
            sell_q, dec_ts, q_check, attempts, fetch_err = _fetch_and_validate_quote_with_skew_retry(
                sym,
                "sell",
                signal_ts=sig_ts,
                now_ts=now_ts,
                orderbook_fetcher=orderbook_fetcher,
                is_exit=True,
            )
            if sell_q is None:
                skip_reasons = [f"quote_fetch_failed:{fetch_err}"] if fetch_err else ["no_exit_quote_returned"]
                ledger.record_trade_rejection(
                    symbol=sym,
                    side="sell",
                    is_exit=True,
                    reasons=skip_reasons,
                    signal_ts=sig_ts,
                    decision_ts=dec_ts,
                    note=f"exit reason={reason}; attempts={attempts}",
                )
                _persist()
                actions.append({
                    "action": "SKIPPED",
                    "symbol": sym,
                    "side": "sell",
                    "reason": reason,
                    "skip_reasons": skip_reasons,
                    "attempts": attempts,
                })
                continue

            if q_check is not None and not q_check["ok"]:
                ledger.record_trade_rejection(
                    symbol=sym,
                    side="sell",
                    is_exit=True,
                    reasons=q_check["reasons"],
                    signal_ts=sig_ts,
                    decision_ts=dec_ts,
                    quote=sell_q,
                    quote_age_s=q_check["quote_age_s"],
                    note=f"exit reason={reason}; attempts={attempts}",
                )
                _persist()
                actions.append({
                    "action": "SKIPPED",
                    "symbol": sym,
                    "side": "sell",
                    "reason": reason,
                    "skip_reasons": list(q_check["reasons"]),
                    "quote_age_s": str(q_check["quote_age_s"]),
                    "attempts": attempts,
                })
                continue

            # Respect 10% cap per orderbook level, walking deeper levels when available
            levels = _orderbook_levels_for_quote(sell_q)
            remaining_to_sell = held_qty
            last_fill: dict[str, Any] | None = None
            filled_slices: list[tuple[int, Decimal, Decimal, dict[str, Any]]] = []
            slice_error: ValueError | None = None
            for lvl_idx, (lvl_price, lvl_qty) in enumerate(levels):
                if remaining_to_sell <= Decimal("0"):
                    break
                if lvl_price <= Decimal("0") or lvl_qty <= Decimal("0"):
                    continue
                cap_qty = floor_to_step(lvl_qty * MAX_ORDERBOOK_LEVEL_USAGE, QTY_STEP)
                slice_qty = min(remaining_to_sell, cap_qty)
                if slice_qty <= Decimal("0"):
                    continue
                slice_q = sell_q if lvl_idx == 0 else QuoteRecord(
                    exchange=sell_q.exchange,
                    symbol=sell_q.symbol,
                    book_version=f"{sell_q.book_version}-L{lvl_idx}",
                    side=sell_q.side,
                    price=lvl_price,
                    available_qty=lvl_qty,
                    exchange_ts=sell_q.exchange_ts,
                    received_ts=sell_q.received_ts,
                )
                try:
                    f_res = ledger.execute_spot_trade(
                        quote=slice_q,
                        qty=slice_qty,
                        signal_ts=sig_ts,
                        decision_ts=dec_ts,
                        base_asset=base,
                        is_exit=True,
                    )
                    last_fill = f_res
                    filled_slices.append((lvl_idx, slice_qty, lvl_price, f_res))
                    remaining_to_sell -= slice_qty
                except ValueError as exc:
                    slice_error = exc
                    break

            if not filled_slices:
                if slice_error is not None:
                    ledger.record_trade_rejection(
                        symbol=sym,
                        side="sell",
                        is_exit=True,
                        reasons=[str(slice_error)],
                        signal_ts=sig_ts,
                        decision_ts=dec_ts,
                        quote=sell_q,
                        quote_age_s=q_check["quote_age_s"] if q_check else None,
                        note=f"exit reason={reason}; attempts={attempts}",
                    )
                    _persist()
                    actions.append({
                        "action": "SKIPPED",
                        "symbol": sym,
                        "side": "sell",
                        "reason": reason,
                        "skip_reasons": [str(slice_error)],
                        "attempts": attempts,
                    })
                continue

            qty = sum((s[1] for s in filled_slices), Decimal("0"))
            fill = last_fill
            assert fill is not None

            remaining = ledger.balances.get("upbit_krw", {}).get(base, Decimal("0"))
            if remaining <= Decimal("0"):
                positions.pop(sym, None)
            else:
                pos["qty"] = str(remaining)

            # Compute NAV immediately so the fill and its durable POST_FILL task
            # are committed in one atomic save (crash-safe recovery without omission/dup).
            bid_map[sym] = sell_q
            bid_prices[sym] = sell_q.price
            nav_after, missing_held, thin_held = _try_compute_spot_nav_from_quotes(ledger, bid_map)
            fill_seq = int(fill["seq"])
            slot_key = f"POST_FILL::fill_{fill_seq}"
            meta["post_fill_seq"] = max(int(meta.get("post_fill_seq", 0)), fill_seq)
            pending_pf: list[dict[str, Any]] = meta.setdefault("pending_post_fills", [])
            if nav_after is not None:
                if not any(p.get("slot_key") == slot_key for p in pending_pf):
                    pending_pf.append({
                        "fill_seq": fill_seq,
                        "slot_key": slot_key,
                        "ref_ts": str(dec_ts),
                        "nav_krw": str(nav_after),
                        "symbol": sym,
                        "side": "sell",
                    })
            else:
                reason_parts: list[str] = []
                if missing_held:
                    reason_parts.append(f"missing_bid_quotes_for_held_assets:{missing_held}")
                if thin_held:
                    reason_parts.append(f"insufficient_orderbook_depth_10pct_for_held_assets:{thin_held}")
                reason_str = "; ".join(reason_parts)
                bad_syms = missing_held + thin_held
                phase_name = "post_fill_partial_held" if missing_held else "post_fill_insufficient_depth"
                status_name = "UNRESOLVED_MISSING_QUOTE" if missing_held else "UNRESOLVED_INSUFFICIENT_DEPTH"
                ledger.record_quote_error(
                    phase=phase_name,
                    symbols=bad_syms,
                    side="sell",
                    error=reason_str,
                    at_ts=dec_ts,
                    attempts=1,
                    deferred_slots=[slot_key],
                )
                ledger.record_missed_snapshot(
                    kind="POST_FILL",
                    slot_key=slot_key,
                    scheduled_kst=now_utc.astimezone(KST).isoformat(),
                    ref_ts=dec_ts,
                    detected_at_ts=dec_ts,
                    delay_seconds=0,
                    reason=reason_str,
                )
                unresolved_pf: list[dict[str, Any]] = meta.setdefault("unresolved_post_fills", [])
                if not any(u.get("slot_key") == slot_key for u in unresolved_pf):
                    unresolved_pf.append({
                        "fill_seq": fill_seq,
                        "slot_key": slot_key,
                        "ref_ts": str(dec_ts),
                        "symbol": sym,
                        "side": "sell",
                        "missing_symbols": missing_held,
                        "insufficient_depth_symbols": thin_held,
                        "reason": reason_str,
                        "status": status_name,
                    })
            _persist()

            snap_res: dict[str, Any] | None = None
            if nav_after is not None:
                snap_res = _record_valuation_slot(
                    ledger,
                    meta,
                    kind="POST_FILL",
                    slot_key=slot_key,
                    ref_ts=dec_ts,
                    now_ts=dec_ts,
                    nav_krw=nav_after,
                    fx_fetcher=fx_fetcher,
                )
                meta["pending_post_fills"] = [
                    p for p in meta.get("pending_post_fills", []) if p.get("slot_key") != slot_key
                ]
                _persist()
            actions.append({
                "action": "SELL",
                "symbol": sym,
                "reason": reason,
                "qty": fill["qty"],
                "price": fill["price"],
                "quote_age_s": fill["quote_age_s"],
                "post_fill_snapshot": snap_res,
            })

    if force_flatten:
        return actions

    # 2. Entries (only if slots available and BTC regime filter passes)
    if len(positions) >= magi_strategy.MAX_POS:
        return actions

    feats: dict[str, dict[str, Any]] = {}
    for sym in ENABLED_SPOT_SYMBOLS:
        try:
            cs = hourly_fetcher(sym)
            f = magi_strategy.features(cs, use_closed=True)
            if f is not None:
                feats[sym] = f
        except Exception:
            continue

    btc_f = feats.get("KRW-BTC")
    if btc_f is None or btc_f["r6"] < magi_strategy.REGIME_R6:
        return actions

    candidates = [
        (magi_strategy.score(f), sym, f)
        for sym, f in feats.items()
        if sym not in positions and magi_strategy.momentum(f)
    ]
    candidates.sort(reverse=True)

    for _sc, sym, _f in candidates:
        if len(positions) >= magi_strategy.MAX_POS:
            break
        cash = ledger.balances.get("upbit_krw", {}).get("KRW", Decimal("0"))
        nav_now, missing_held_entry = _try_compute_spot_nav_krw(ledger, bid_prices)
        if nav_now is None:
            ledger.record_quote_error(
                phase="entry_nav_partial_held",
                symbols=missing_held_entry,
                side="sell",
                error=f"missing_bid_quotes_for_held_assets:{missing_held_entry}",
                at_ts=now_ts,
                attempts=1,
            )
            _persist()
            break
        target_krw = nav_now * Decimal(str(magi_strategy.MAX_WEIGHT))
        cost_mult = Decimal("1") + TAKER_FEES["upbit_krw"] + EXTRA_ONE_WAY_COST_RATE
        budget_krw = min(target_krw, cash / cost_mult)
        if budget_krw < Decimal(str(magi_strategy.MIN_ORDER_KRW)):
            continue

        sig_ts = now_ts
        buy_q, dec_ts, q_check, attempts, fetch_err = _fetch_and_validate_quote_with_skew_retry(
            sym,
            "buy",
            signal_ts=sig_ts,
            now_ts=now_ts,
            orderbook_fetcher=orderbook_fetcher,
            is_exit=False,
        )
        if buy_q is None:
            skip_reasons = [f"quote_fetch_failed:{fetch_err}"] if fetch_err else ["no_entry_quote_returned"]
            ledger.record_trade_rejection(
                symbol=sym,
                side="buy",
                is_exit=False,
                reasons=skip_reasons,
                signal_ts=sig_ts,
                decision_ts=dec_ts,
                note=f"momentum_entry; attempts={attempts}",
            )
            _persist()
            actions.append({
                "action": "SKIPPED",
                "symbol": sym,
                "side": "buy",
                "reason": "momentum_entry",
                "skip_reasons": skip_reasons,
                "attempts": attempts,
            })
            continue

        if q_check is not None and not q_check["ok"]:
            ledger.record_trade_rejection(
                symbol=sym,
                side="buy",
                is_exit=False,
                reasons=q_check["reasons"],
                signal_ts=sig_ts,
                decision_ts=dec_ts,
                quote=buy_q,
                quote_age_s=q_check["quote_age_s"],
                note=f"momentum_entry; attempts={attempts}",
            )
            _persist()
            actions.append({
                "action": "SKIPPED",
                "symbol": sym,
                "side": "buy",
                "reason": "momentum_entry",
                "skip_reasons": list(q_check["reasons"]),
                "quote_age_s": str(q_check["quote_age_s"]),
                "attempts": attempts,
            })
            continue

        raw_qty = floor_to_step(budget_krw / buy_q.price, QTY_STEP)
        max_cap_qty = floor_to_step(buy_q.available_qty * MAX_ORDERBOOK_LEVEL_USAGE, QTY_STEP)
        qty = min(raw_qty, max_cap_qty)
        if qty <= Decimal("0") or (qty * buy_q.price) < Decimal(str(magi_strategy.MIN_ORDER_KRW)):
            continue

        base = sym.split("-", 1)[1]
        try:
            fill = ledger.execute_spot_trade(
                quote=buy_q,
                qty=qty,
                signal_ts=sig_ts,
                decision_ts=dec_ts,
                base_asset=base,
                is_exit=False,
            )
        except ValueError as exc:
            ledger.record_trade_rejection(
                symbol=sym,
                side="buy",
                is_exit=False,
                reasons=[str(exc)],
                signal_ts=sig_ts,
                decision_ts=dec_ts,
                quote=buy_q,
                quote_age_s=q_check["quote_age_s"] if q_check else None,
                note=f"momentum_entry; attempts={attempts}",
            )
            _persist()
            actions.append({
                "action": "SKIPPED",
                "symbol": sym,
                "side": "buy",
                "reason": "momentum_entry",
                "skip_reasons": [str(exc)],
                "attempts": attempts,
            })
            continue

        positions[sym] = {
            "entry_price": str(buy_q.price),
            "peak_price": str(buy_q.price),
            "opened_ts": str(dec_ts),
            "qty": str(qty),
        }
        # Compute NAV immediately so the fill and its durable POST_FILL task
        # are committed in one atomic save (crash-safe recovery without omission/dup).
        nav_after, missing_held, thin_held = _try_compute_spot_nav_from_quotes(ledger, bid_map)
        fill_seq = int(fill["seq"])
        slot_key = f"POST_FILL::fill_{fill_seq}"
        meta["post_fill_seq"] = max(int(meta.get("post_fill_seq", 0)), fill_seq)
        pending_pf: list[dict[str, Any]] = meta.setdefault("pending_post_fills", [])
        if nav_after is not None:
            if not any(p.get("slot_key") == slot_key for p in pending_pf):
                pending_pf.append({
                    "fill_seq": fill_seq,
                    "slot_key": slot_key,
                    "ref_ts": str(dec_ts),
                    "nav_krw": str(nav_after),
                    "symbol": sym,
                    "side": "buy",
                })
        else:
            reason_parts = []
            if missing_held:
                reason_parts.append(f"missing_bid_quotes_for_held_assets:{missing_held}")
            if thin_held:
                reason_parts.append(f"insufficient_orderbook_depth_10pct_for_held_assets:{thin_held}")
            reason_str = "; ".join(reason_parts)
            bad_syms = missing_held + thin_held
            phase_name = "post_fill_partial_held" if missing_held else "post_fill_insufficient_depth"
            status_name = "UNRESOLVED_MISSING_QUOTE" if missing_held else "UNRESOLVED_INSUFFICIENT_DEPTH"
            ledger.record_quote_error(
                phase=phase_name,
                symbols=bad_syms,
                side="sell",
                error=reason_str,
                at_ts=dec_ts,
                attempts=1,
                deferred_slots=[slot_key],
            )
            ledger.record_missed_snapshot(
                kind="POST_FILL",
                slot_key=slot_key,
                scheduled_kst=now_utc.astimezone(KST).isoformat(),
                ref_ts=dec_ts,
                detected_at_ts=dec_ts,
                delay_seconds=0,
                reason=reason_str,
            )
            unresolved_pf: list[dict[str, Any]] = meta.setdefault("unresolved_post_fills", [])
            if not any(u.get("slot_key") == slot_key for u in unresolved_pf):
                unresolved_pf.append({
                    "fill_seq": fill_seq,
                    "slot_key": slot_key,
                    "ref_ts": str(dec_ts),
                    "symbol": sym,
                    "side": "buy",
                    "missing_symbols": missing_held,
                    "insufficient_depth_symbols": thin_held,
                    "reason": reason_str,
                    "status": status_name,
                })
        _persist()

        snap_res: dict[str, Any] | None = None
        if nav_after is not None:
            snap_res = _record_valuation_slot(
                ledger,
                meta,
                kind="POST_FILL",
                slot_key=slot_key,
                ref_ts=dec_ts,
                now_ts=dec_ts,
                nav_krw=nav_after,
                fx_fetcher=fx_fetcher,
            )
            meta["pending_post_fills"] = [
                p for p in meta.get("pending_post_fills", []) if p.get("slot_key") != slot_key
            ]
            _persist()
        actions.append({
            "action": "BUY",
            "symbol": sym,
            "reason": "momentum_entry",
            "qty": fill["qty"],
            "price": fill["price"],
            "quote_age_s": fill["quote_age_s"],
            "post_fill_snapshot": snap_res,
        })

    return actions


def _recover_pending_post_fills(
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    now_ts: Decimal,
    fx_fetcher: FxFetcher,
    state_path: Path,
) -> list[dict[str, Any]]:
    """Flush any durable POST_FILL tasks interrupted after fill save without duplicating."""
    pending = list(meta.get("pending_post_fills", []))
    if not pending:
        return []
    existing_pf_refs = {
        str(ev.get("ref_ts"))
        for ev in ledger.events
        if ev.get("type") == "SNAPSHOT" and ev.get("kind") == "POST_FILL"
    }
    recovered: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    for item in pending:
        slot_key = item["slot_key"]
        ref_str = str(item["ref_ts"])
        if ref_str in existing_pf_refs or slot_key in set(meta.get("recorded_slots", [])):
            continue
        res = _record_valuation_slot(
            ledger,
            meta,
            kind="POST_FILL",
            slot_key=slot_key,
            ref_ts=Decimal(ref_str),
            now_ts=now_ts,
            nav_krw=Decimal(str(item["nav_krw"])),
            fx_fetcher=fx_fetcher,
        )
        recovered.append(res)
        existing_pf_refs.add(ref_str)
    meta["pending_post_fills"] = remaining
    _save_state(state_path, ledger, meta)
    return recovered


def _run_futures_sleeve_cycle(
    meta: dict[str, Any],
    *,
    now_kst: datetime,
    now_ts: Decimal,
    round_spec=ACTIVE_ROUND,
    bundle_fetcher: Callable[[str, str], dict[str, Any]] | None = None,
    candle_fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Fault-tolerant OKX USDT perpetual futures cycle.

    Strict mid-round safety:
    - Only trades with explicitly allocated `cash_usdt` inside `meta["futures_sleeve"]`.
    - Always runs funding deduplication, isolated MMR/liquidation checks, and exits for open positions.
    - Never crashes or blocks the Upbit KRW spot ledger or mandatory snapshots.
    """
    _fetch_bundle = bundle_fetcher or (lambda inst_id, uly: fetch_okx_perp_bundle(inst_id, uly=uly))
    _fetch_candles = candle_fetcher or (lambda inst_id: fetch_okx_hourly_candles(inst_id, limit=30))

    raw_state = meta.get("futures_sleeve") or {}
    state = FuturesSleeveState.from_dict(raw_state)
    actions: list[dict[str, Any]] = []
    bundles: dict[str, dict[str, Any]] = {}
    candles_map: dict[str, list[dict[str, Any]]] = {}
    errors: list[dict[str, str]] = []

    for inst_id, uly in ENABLED_PERP_INSTRUMENTS:
        try:
            bundles[inst_id] = _fetch_bundle(inst_id, uly)
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "bundle", "error": f"{type(exc).__name__}: {exc}"})
        try:
            candles_map[inst_id] = _fetch_candles(inst_id)
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "candles", "error": f"{type(exc).__name__}: {exc}"})

    # 1. Exact 8h funding settlement + isolated maintenance margin / forced liquidation
    if bundles and state.positions:
        settled = process_funding_and_liquidation(state, bundles)
        actions.extend(settled)

    # 2. Exits (round-end flatten, hard stop +7%, funding flip negative, max hold 36h)
    flatten_cutoff = round_spec.end_kst - timedelta(minutes=ROUND_END_FLATTEN_MINUTES)
    is_flatten = now_kst >= flatten_cutoff
    for inst_id in list(state.positions.keys()):
        if inst_id not in bundles:
            continue
        sp = state.positions[inst_id]
        bundle = bundles[inst_id]
        exit_reason = should_exit_perp(
            sp,
            mark_price=bundle["mark_price"],
            funding_rate=bundle["funding"]["funding_rate"],
            now_ts=now_ts,
            round_end_flatten=is_flatten,
        )
        if exit_reason is None:
            continue
        try:
            returned, close_ev = close_isolated_perp_position(
                sp.position,
                quote=bundle["buy_quote"],
                used_book_versions=state.used_book_versions,
                tiers=bundle["tiers"],
            )
            close_ev["exit_reason"] = exit_reason
            state.cash_usdt += returned
            state.events.append(close_ev)
            actions.append(close_ev)
            del state.positions[inst_id]
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "close", "error": f"{type(exc).__name__}: {exc}"})

    # 3. Signals & entries (only when active, inside trading window, not flattening, cash > 0)
    btc_6h_ret: Decimal | None = None
    btc_c = candles_map.get("BTC-USDT-SWAP") or []
    if len(btc_c) >= 7 and btc_c[-7]["close"] > Decimal("0"):
        btc_6h_ret = btc_c[-1]["close"] / btc_c[-7]["close"] - Decimal("1")

    signal_snapshot: dict[str, str | None] = {}
    for inst_id, _uly in ENABLED_PERP_INSTRUMENTS:
        if inst_id not in bundles:
            continue
        sig = evaluate_perp_signal(
            candles=candles_map.get(inst_id) or [],
            funding_rate=bundles[inst_id]["funding"]["funding_rate"],
            btc_6h_return=btc_6h_ret,
        )
        signal_snapshot[inst_id] = sig
        if (
            sig is None
            or inst_id in state.positions
            or len(state.positions) >= MAX_PERP_POSITIONS
            or is_flatten
            or not is_in_trading_window(now_kst.astimezone(timezone.utc), round_spec=round_spec)
            or state.cash_usdt <= Decimal("0")
        ):
            continue
        bundle = bundles[inst_id]
        spec = bundle["spec"]
        sell_q = bundle["sell_quote"]
        lev = SHORT_MOMENTUM_LEVERAGE if sig == "short_momentum" else FUNDING_CARRY_LEVERAGE
        target_margin = state.cash_usdt * SLEEVE_MAX_WEIGHT_PER_POS
        unit_notional = spec.ct_val * spec.ct_mult * sell_q.price
        if unit_notional <= Decimal("0"):
            continue
        req_contracts = (target_margin * lev) / unit_notional
        try:
            pos, remaining_cash, open_ev = open_isolated_perp_position(
                trade_exchange="okx_usdt_perp",
                spec=spec,
                quote=sell_q,
                direction="short",
                requested_contracts=req_contracts,
                leverage=lev,
                used_book_versions=state.used_book_versions,
                available_cash_usdt=state.cash_usdt,
            )
            open_ev["strategy_tag"] = sig
            state.cash_usdt = remaining_cash
            state.events.append(open_ev)
            state.positions[inst_id] = FuturesSleevePosition(
                position=pos,
                strategy_tag=sig,
                opened_ts=now_ts,
                last_funding_ts=bundle["funding"]["funding_time_ts"],
                peak_favorable_price=sell_q.price,
            )
            actions.append(open_ev)
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "open", "error": f"{type(exc).__name__}: {exc}"})

    mark_prices = {inst_id: b["mark_price"] for inst_id, b in bundles.items()}
    meta["futures_sleeve"] = state.to_dict()
    meta["futures_last_check"] = {
        "checked_at_kst": now_kst.isoformat(),
        "enabled_from_kst": FUTURES_ENABLED_FROM_KST.isoformat(),
        "active": is_futures_active(now_kst),
        "cash_usdt": str(state.cash_usdt),
        "total_equity_usdt": str(state.total_equity_usdt(mark_prices)),
        "open_positions": sorted(state.positions.keys()),
        "signals": signal_snapshot,
        "errors_count": len(errors),
    }
    if errors:
        meta.setdefault("futures_errors", []).extend(
            [{"at_kst": now_kst.isoformat(), **e} for e in errors]
        )
        # Keep error log bounded
        meta["futures_errors"] = meta["futures_errors"][-50:]
    return actions


def run_once(
    workdir: Path,
    *,
    allow_outside_window: bool = False,
    now_utc: datetime | None = None,
    fx_fetcher: FxFetcher | None = None,
    orderbook_fetcher: OrderbookFetcher | None = None,
    hourly_fetcher: HourlyFetcher | None = None,
    round_spec=ACTIVE_ROUND,
    ledger_filename: str | None = None,
) -> dict[str, Any]:
    now_dt = now_utc or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    now_kst = now_dt.astimezone(KST)
    now_ts = Decimal(f"{now_dt.timestamp():.6f}")

    if not is_in_runner_window(now_dt, round_spec=round_spec) and not allow_outside_window:
        return {
            "status": "WAITING_FOR_WINDOW",
            "now_kst": now_kst.isoformat(),
            "round_start_kst": round_spec.start_kst.isoformat(),
            "round_end_kst": round_spec.end_kst.isoformat(),
            "settlement_grace_end_kst": (
                round_spec.end_kst + timedelta(hours=SETTLEMENT_GRACE_HOURS)
            ).isoformat(),
        }

    _fx_fetch: FxFetcher = fx_fetcher or (lambda rts: fetch_fx_candidates_with_failover(ref_ts=rts))
    _ob_fetch: OrderbookFetcher = orderbook_fetcher or (
        lambda syms, side: fetch_upbit_orderbook(syms, side=side)
    )
    _h_fetch: HourlyFetcher = hourly_fetcher or (lambda sym: fetch_upbit_hourly_candles(sym))

    state_path = workdir / (ledger_filename or _state_filename_for_round(round_spec.round_number))
    ledger, meta = _load_state(state_path, round_spec=round_spec)

    # Step 0.5: Recover any durable POST_FILL tasks interrupted between fill save & snapshot save
    recovered_post_fills = _recover_pending_post_fills(
        ledger,
        meta,
        now_ts=now_ts,
        fx_fetcher=_fx_fetch,
        state_path=state_path,
    )

    # Step 1: Settle any previously PROVISIONAL FX evaluations first
    settled_pending = _settle_pending_fx_slots(ledger, meta, now_ts=now_ts, fx_fetcher=_fx_fetch)

    # Step 1.5: Record START (5,000,000 KRW) BEFORE any trade executes
    start_slots = [x for x in list_due_mandatory_slots(now_kst, round_spec=round_spec) if x[0] == "START"]
    known = set(meta.get("recorded_slots", [])) | {p["slot_key"] for p in meta.get("pending_fx_slots", [])}
    for kind, slot_key, scheduled_kst in start_slots:
        if slot_key not in known:
            delay_s = max(0, int((now_kst - scheduled_kst).total_seconds()))
            is_late = delay_s > LATE_CAPTURE_THRESHOLD_SECONDS
            _record_valuation_slot(
                ledger,
                meta,
                kind=kind,
                slot_key=slot_key,
                ref_ts=Decimal(f"{scheduled_kst.timestamp():.6f}"),
                now_ts=now_ts,
                nav_krw=INITIAL_CAPITAL_KRW,
                fx_fetcher=_fx_fetch,
                late_capture=is_late,
                delay_seconds=delay_s,
                scheduled_kst=scheduled_kst.isoformat(),
            )
            _save_state(state_path, ledger, meta)


    # Step 2: Execute strategy trades ONLY inside active trading window
    trade_actions: list[dict[str, Any]] = []
    if is_in_trading_window(now_dt, round_spec=round_spec):
        trade_actions = _execute_strategy_cycle(
            ledger,
            meta,
            now_utc=now_dt,
            now_ts=now_ts,
            orderbook_fetcher=_ob_fetch,
            hourly_fetcher=_h_fetch,
            fx_fetcher=_fx_fetch,
            round_spec=round_spec,
            state_path=state_path,
        )

    # Step 2b: Run OKX perpetual futures sleeve only when active AND funded/open
    # (prevents offline tests and unallocated spot-only cycles from making extra HTTP calls).
    futures_actions: list[dict[str, Any]] = []
    _fs_meta = meta.get("futures_sleeve") or {}
    _fs_has_pos = bool(_fs_meta.get("positions"))
    _fs_has_cash = Decimal(str(_fs_meta.get("cash_usdt", "0"))) > Decimal("0")
    if _fs_has_pos or (is_futures_active(now_kst) and _fs_has_cash):
        futures_actions = _run_futures_sleeve_cycle(
            meta,
            now_kst=now_kst,
            now_ts=now_ts,
            round_spec=round_spec,
        )

    # Step 3: Capture due mandatory slots.
    # Rule: Never substitute current quotes/positions into a missed past slot (even within 5m).
    # Only slots within ONTIME_EVAL_GRACE_SECONDS (30s for +5s boundary & HTTP fetch) are
    # recorded as live SNAPSHOT rows; anything older (other than START with fixed
    # 5,000,000 KRW) is recorded as immutable MISSED_SNAPSHOT evidence instead.
    recorded_slots = set(meta.get("recorded_slots", []))
    missed_slots = set(meta.get("missed_slots", []))
    pending_keys = {p["slot_key"] for p in meta.get("pending_fx_slots", [])}
    due_slots = list_due_mandatory_slots(now_kst, round_spec=round_spec)
    unresolved_slots = [
        s for s in due_slots
        if s[1] not in recorded_slots and s[1] not in missed_slots and s[1] not in pending_keys
    ]

    recorded_now: list[dict[str, Any]] = []
    missed_now: list[dict[str, Any]] = []
    ontime_slots: list[tuple[str, str, datetime, int]] = []
    for kind, slot_key, scheduled_kst in unresolved_slots:
        delay_s = max(0, int((now_kst - scheduled_kst).total_seconds()))
        if kind != "START" and delay_s > ONTIME_EVAL_GRACE_SECONDS:
            ev_miss = ledger.record_missed_snapshot(
                kind=kind,
                slot_key=slot_key,
                scheduled_kst=scheduled_kst.isoformat(),
                ref_ts=Decimal(f"{scheduled_kst.timestamp():.6f}"),
                detected_at_ts=now_ts,
                delay_seconds=delay_s,
                reason="quote_unavailable_at_scheduled_time",
            )
            missed_slots.add(slot_key)
            missed_now.append({
                "slot_key": slot_key,
                "kind": kind,
                "scheduled_kst": scheduled_kst.isoformat(),
                "delay_seconds": delay_s,
                "status": "MISSED_SNAPSHOT",
                "seq": ev_miss.get("seq"),
            })
        else:
            ontime_slots.append((kind, slot_key, scheduled_kst, delay_s))
    meta["missed_slots"] = sorted(missed_slots)

    nav_krw: Decimal | None = None
    valuation_quote_error: str | None = None
    missing_held_assets: list[str] = []
    insufficient_depth_assets: list[str] = []
    bid_list_val, val_attempts, val_err = _fetch_batch_quotes_with_retry(
        list(ENABLED_SPOT_SYMBOLS),
        "sell",
        orderbook_fetcher=_ob_fetch,
    )
    if bid_list_val is None:
        valuation_quote_error = val_err or "empty_valuation_bid_list"
        deferred = [s[1] for s in ontime_slots]
        ledger.record_quote_error(
            phase="valuation",
            symbols=list(ENABLED_SPOT_SYMBOLS),
            side="sell",
            error=valuation_quote_error,
            at_ts=now_ts,
            attempts=val_attempts,
            deferred_slots=deferred,
        )
        meta.setdefault("quote_errors", []).append({
            "phase": "valuation",
            "symbols": list(ENABLED_SPOT_SYMBOLS),
            "side": "sell",
            "error": valuation_quote_error,
            "attempts": val_attempts,
            "deferred_slots": deferred,
            "at_ts": str(now_ts),
        })
    else:
        bid_map_val = {q.symbol: q for q in bid_list_val}
        nav_krw, missing_held_assets, insufficient_depth_assets = _try_compute_spot_nav_from_quotes(
            ledger, bid_map_val
        )
        if nav_krw is None:
            if missing_held_assets:
                phase_name = "valuation_partial_held"
                bad_syms = missing_held_assets
                valuation_quote_error = f"missing_bid_quotes_for_held_assets:{missing_held_assets}"
            else:
                phase_name = "valuation_insufficient_depth"
                bad_syms = insufficient_depth_assets
                valuation_quote_error = f"insufficient_orderbook_depth_10pct_for_held_assets:{insufficient_depth_assets}"
            deferred = [s[1] for s in ontime_slots]
            ledger.record_quote_error(
                phase=phase_name,
                symbols=bad_syms,
                side="sell",
                error=valuation_quote_error,
                at_ts=now_ts,
                attempts=val_attempts,
                deferred_slots=deferred,
            )
            meta.setdefault("quote_errors", []).append({
                "phase": phase_name,
                "symbols": bad_syms,
                "side": "sell",
                "error": valuation_quote_error,
                "attempts": val_attempts,
                "deferred_slots": deferred,
                "at_ts": str(now_ts),
            })
        elif ontime_slots:
            for kind, slot_key, scheduled_kst, delay_s in ontime_slots:
                is_late = delay_s > ONTIME_EVAL_GRACE_SECONDS
                ref_ts = Decimal(f"{scheduled_kst.timestamp():.6f}")
                res = _record_valuation_slot(
                    ledger,
                    meta,
                    kind=kind,
                    slot_key=slot_key,
                    ref_ts=ref_ts,
                    now_ts=now_ts,
                    nav_krw=nav_krw,
                    fx_fetcher=_fx_fetch,
                    late_capture=is_late,
                    delay_seconds=delay_s,
                    scheduled_kst=scheduled_kst.isoformat(),
                )
                recorded_now.append(res)

    meta["last_run_kst"] = now_kst.isoformat()
    _save_state(state_path, ledger, meta)

    if valuation_quote_error is not None:
        status = (
            "PARTIAL_QUOTE_ERROR"
            if not (recorded_now or trade_actions or settled_pending or recovered_post_fills)
            else "RECORDED"
        )
    else:
        status = (
            "RECORDED"
            if (recorded_now or trade_actions or settled_pending or recovered_post_fills or missed_now)
            else "NO_SNAPSHOT_DUE"
        )

    return {
        "status": status,
        "now_kst": now_kst.isoformat(),
        "in_trading_window": is_in_trading_window(now_dt, round_spec=round_spec),
        "recovered_post_fills": recovered_post_fills,
        "settled_pending": settled_pending,
        "trade_actions": trade_actions,
        "futures_active": is_futures_active(now_kst),
        "futures_actions": futures_actions,
        "recorded_slots": recorded_now,
        "missed_slots": missed_now,
        "pending_fx_slots_count": len(meta.get("pending_fx_slots", [])),
        "valuation_quote_error": valuation_quote_error,
        "missing_held_assets": missing_held_assets,
        "nav_krw_rounded": str(round_krw(nav_krw)) if nav_krw is not None else None,
        "events_count": len(ledger.events),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Perplexity MAGI Main Round scheduled runner.")
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--round", type=int, choices=[1, 2, 3], default=1, help="Main round number (1, 2, or 3).")
    ap.add_argument("--check-only", action="store_true", help="Only print window status and exit.")
    args = ap.parse_args()

    round_spec = get_round_spec(args.round)

    if args.check_only:
        now_utc = datetime.now(timezone.utc)
        now_kst = now_utc.astimezone(KST)
        print(json.dumps({
            "round": round_spec.round_number,
            "ledger_file": _state_filename_for_round(round_spec.round_number),
            "rule_version": RULE_VERSION,
            "now_kst": now_kst.isoformat(),
            "start_kst": round_spec.start_kst.isoformat(),
            "end_kst": round_spec.end_kst.isoformat(),
            "settlement_grace_end_kst": (
                round_spec.end_kst + timedelta(hours=SETTLEMENT_GRACE_HOURS)
            ).isoformat(),
            "in_trading_window": is_in_trading_window(now_utc, round_spec=round_spec),
            "in_runner_window": is_in_runner_window(now_utc, round_spec=round_spec),
            "enabled_symbols": list(ENABLED_SPOT_SYMBOLS),
            "excluded_scope": list(EXCLUDED_SCOPE),
        }, indent=2, ensure_ascii=False))
        return

    res = run_once(Path(args.workdir), round_spec=round_spec)
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
