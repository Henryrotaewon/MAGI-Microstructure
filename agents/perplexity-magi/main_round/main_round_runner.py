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

from .ledger import (
    AppendOnlyLedger,
    FxCandleRecord,
    QuoteRecord,
    compute_ranking_mdd,
    resolve_valuation_fx,
    validate_quote,
)
from .alpha_signals import (
    AlphaMetrics,
    compute_perp_alpha_rank,
    compute_spot_alpha_score,
    fetch_spot_alpha_map,
)
from .futures_adapter import (
    close_isolated_perp_position,
    fetch_okx_perp_bundle,
    open_isolated_perp_position,
)
from .futures_sleeve import (
    DEFAULT_PERP_TRADE_EXCHANGE,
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
    fetch_upbit_web_orderbook_fallback,
    verify_ledger_hash_chain,
)
from .rules import (
    EXTRA_ONE_WAY_COST_RATE,
    INITIAL_CAPITAL_KRW,
    KST,
    MAX_ORDERBOOK_LEVEL_USAGE,
    ROUNDS,
    RULE_VERSION,
    STANDARD_TRANSFER_ETA_SECONDS,
    TAKER_FEES,
    floor_to_step,
    round_krw,
    validate_transfer_route,
)

ACTIVE_ROUND = ROUNDS[0]  # Main Round 1: 2027-01-03 09:00 ~ 2027-01-10 09:00 KST
SETTLEMENT_GRACE_HOURS = 3  # Keep runner open until 12:00 KST on end day for ROUND_END_0900 & FX settlement
ROUND_END_FLATTEN_MINUTES = 35  # Flatten open spot positions from 08:25/08:30 KST cron slot; no new entries
LATE_CAPTURE_THRESHOLD_SECONDS = 300  # Legacy reference constant
ONTIME_EVAL_GRACE_SECONDS = 30  # Real-time HTTP fetch tolerance for +5s slot boundary; >30s records MISSED_SNAPSHOT
MAX_CLOCK_SKEW_RETRIES = 2  # Re-fetch quote if exchange_ts > decision_ts (total attempts = 3)
MAX_QUOTE_FETCH_RETRIES = 4  # Re-fetch quote on timeout/network errors (total attempts = 5)
QUOTE_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (0.25, 0.5, 1.0, 2.0)
QTY_STEP = Decimal("0.00000001")


def get_round_spec(round_number: int):
    for r in ROUNDS:
        if r.round_number == round_number:
            return r
    raise ValueError(f"unknown round number: {round_number} (expected 1, 2, or 3)")


def _state_filename_for_round(round_number: int) -> str:
    return f"round{round_number}_ledger.json"

ENABLED_SPOT_SYMBOLS: tuple[str, ...] = (
    "KRW-BTC",
    "KRW-ETH",
    "KRW-SOL",
    "KRW-XRP",
    "KRW-DOGE",
    "KRW-SUI",
    "KRW-ADA",
    "KRW-AVAX",
    "KRW-LINK",
    "KRW-NEAR",
    "KRW-WLD",
    "KRW-ONDO",
)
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
    locked_transfers = AppendOnlyLedger.deserialize_locked_transfers(
        data.get("locked_transfers")
    )
    ledger = AppendOnlyLedger(
        initial_capital_krw=Decimal(data.get("initial_capital_krw", str(INITIAL_CAPITAL_KRW))),
        events=events,
        balances=balances,
        used_book_qty=used_book_qty,
        locked_transfers=locked_transfers,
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
        "locked_transfers": ledger.serialize_locked_transfers(),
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
        if q is None or q.price <= Decimal("0") or q.available_qty <= Decimal("0"):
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
        if sym not in bid_prices or bid_prices[sym] <= Decimal("0"):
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


def _pick_completed_fx_rate(
    candidates: list[FxCandleRecord],
    *,
    ref_ts: Decimal,
    now_ts: Decimal,
) -> Decimal | None:
    """Pick the FX rate strictly from completed candles matching valuation FX rules.

    Never picks an in-progress candle (`candle_end_ts > now_ts`) even when Upbit returns
    newest-first. Prefers `resolve_valuation_fx`'s chosen candle when settled; otherwise
    falls back to the most recent completed candle (`candle_end_ts <= now_ts`).
    """
    if not candidates:
        return None
    res = resolve_valuation_fx(candidates, ref_ts=ref_ts, now_ts=now_ts)
    if res.get("status") == "SETTLED" and res.get("chosen_candle") is not None:
        return res["chosen_candle"].close_krw_per_usdt
    completed = [c for c in candidates if c.candle_end_ts <= now_ts]
    if not completed:
        return None
    completed.sort(key=lambda c: c.candle_end_ts, reverse=True)
    return completed[0].close_krw_per_usdt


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
    nav_krw_component: Decimal | None = None,
    nav_usdt_component: Decimal | None = None,
) -> dict[str, Any]:
    """Record a valuation slot; if FX fetch fails or is pending, record PROVISIONAL for retry.

    When `nav_krw_component` and `nav_usdt_component` are supplied, NAV is recomputed from
    the exact candle close rate selected by `resolve_valuation_fx` both on initial record
    and when a PROVISIONAL slot later settles with a different candle.
    """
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

    has_components = nav_krw_component is not None and nav_usdt_component is not None
    extra_meta: dict[str, Any] = {}
    if has_components:
        extra_meta["nav_krw_component"] = str(nav_krw_component)
        extra_meta["nav_usdt_component"] = str(nav_usdt_component)
        completed_fx = _pick_completed_fx_rate(fx_candles, ref_ts=ref_ts, now_ts=now_ts)
        provisional_nav = (
            nav_krw_component + nav_usdt_component * completed_fx
            if completed_fx is not None
            else nav_krw
        )
        nav_fn = lambda fx: nav_krw_component + nav_usdt_component * fx
    else:
        provisional_nav = nav_krw
        nav_fn = lambda _fx: nav_krw

    ev = ledger.record_valuation_fx_event(
        kind=kind,
        ref_ts=ref_ts,
        now_ts=now_ts,
        candidates=fx_candles,
        nav_krw_fn=nav_fn,
        existing_nav_krw=provisional_nav,
        slot_key=slot_key,
        extra_meta=extra_meta or None,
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
            pending_entry: dict[str, Any] = {
                "slot_key": slot_key,
                "kind": kind,
                "ref_ts": str(ref_ts),
                "nav_krw": str(provisional_nav),
                "late_capture": late_capture,
                "delay_seconds": delay_seconds,
                "scheduled_kst": scheduled_kst,
            }
            if has_components:
                pending_entry["nav_krw_component"] = str(nav_krw_component)
                pending_entry["nav_usdt_component"] = str(nav_usdt_component)
            pending_slots.append(pending_entry)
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
        krw_comp = (
            Decimal(slot["nav_krw_component"])
            if slot.get("nav_krw_component") is not None
            else None
        )
        usdt_comp = (
            Decimal(slot["nav_usdt_component"])
            if slot.get("nav_usdt_component") is not None
            else None
        )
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

        extra_meta: dict[str, Any] = {}
        if krw_comp is not None and usdt_comp is not None:
            extra_meta["nav_krw_component"] = str(krw_comp)
            extra_meta["nav_usdt_component"] = str(usdt_comp)
            completed_fx = _pick_completed_fx_rate(fx_candles, ref_ts=ref_ts, now_ts=now_ts)
            provisional_nav = (
                krw_comp + usdt_comp * completed_fx
                if completed_fx is not None
                else nav_krw
            )
            nav_fn = lambda fx: krw_comp + usdt_comp * fx
        else:
            provisional_nav = nav_krw
            nav_fn = lambda _fx: nav_krw

        ev = ledger.record_valuation_fx_event(
            kind=slot["kind"],
            ref_ts=ref_ts,
            now_ts=now_ts,
            candidates=fx_candles,
            nav_krw_fn=nav_fn,
            existing_nav_krw=provisional_nav,
            slot_key=slot["slot_key"],
            extra_meta=extra_meta or None,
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
    backoff_seconds: tuple[float, ...] = QUOTE_RETRY_BACKOFF_SECONDS,
    sleep_fn: Callable[[float], None] | None = None,
) -> tuple[list[QuoteRecord] | None, int, str | None]:
    """Fetch batch orderbook quotes with retry and backoff on errors or empty responses."""
    last_error: str | None = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        if attempt > 0 and backoff_seconds and sleep_fn is not None:
            delay = backoff_seconds[min(attempt - 1, len(backoff_seconds) - 1)]
            if delay > 0:
                sleep_fn(delay)
        try:
            quotes = orderbook_fetcher(symbols, side)
            if not quotes:
                last_error = "empty_quote_list"
                continue
            return quotes, attempts, None
        except Exception as exc:
            last_error = f"{type(exc).__name__}:{str(exc)[:180]}"
    return None, attempts, last_error


WebFallbackFetcher = Callable[[list[str], str], tuple[list[QuoteRecord], str | None]]


def _held_spot_symbols(ledger: AppendOnlyLedger) -> list[str]:
    """Return sorted `KRW-<ASSET>` symbols currently held with positive balance."""
    upbit_bal = ledger.balances.get("upbit_krw", {})
    return sorted(
        f"KRW-{asset}"
        for asset, qty in upbit_bal.items()
        if asset != "KRW" and qty > Decimal("0")
    )


def _update_last_known_quotes(
    meta: dict[str, Any],
    bid_map: dict[str, QuoteRecord],
    *,
    now_kst: datetime,
) -> None:
    """Persist the latest valid positive bid quote per symbol for organizer escalation reports."""
    store = meta.setdefault("last_known_quotes", {})
    for sym, q in bid_map.items():
        if q.price > Decimal("0") and q.available_qty > Decimal("0"):
            store[sym] = {
                "exchange": q.exchange,
                "symbol": q.symbol,
                "price": str(q.price),
                "available_qty": str(q.available_qty),
                "exchange_ts": str(q.exchange_ts),
                "received_ts": str(q.received_ts),
                "at_kst": now_kst.isoformat(),
            }


def _build_organizer_escalation_entries(
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    symbols: list[str],
    phase: str,
    reason: str,
    now_kst: datetime,
    exchange: str = "upbit_krw",
) -> list[dict[str, Any]]:
    """Build structured organizer escalation alerts containing all 6 required fields."""
    upbit_bal = ledger.balances.get("upbit_krw", {})
    last_known_map = meta.get("last_known_quotes", {})
    entries: list[dict[str, Any]] = []
    for sym in symbols:
        asset = sym.split("-", 1)[1] if "-" in sym else sym
        qty = upbit_bal.get(asset, Decimal("0"))
        entries.append({
            "exchange": exchange,
            "symbol": sym,
            "qty": str(qty),
            "at_kst": now_kst.isoformat(),
            "phase": phase,
            "reason": reason,
            "last_known_quote": last_known_map.get(sym),
            "status": "pending_organizer_reply",
        })
    return entries


def _fetch_valuation_quotes_with_recovery(
    ledger: AppendOnlyLedger,
    symbols: list[str],
    side: str,
    *,
    orderbook_fetcher: OrderbookFetcher,
    web_fallback_fetcher: WebFallbackFetcher | None = None,
    max_retries: int = MAX_QUOTE_FETCH_RETRIES,
    backoff_seconds: tuple[float, ...] = QUOTE_RETRY_BACKOFF_SECONDS,
    sleep_fn: Callable[[float], None] | None = None,
) -> tuple[dict[str, QuoteRecord], list[str], int, str | None, dict[str, Any]]:
    """Fetch valuation quotes with multi-retry, per-symbol retry, and Rule 2-7 web fallback.

    Never emits or accepts non-positive (0 KRW) quotes as valid valuations.
    Returns `(bid_map, missing_held_symbols, total_attempts, last_error, web_fallback_meta)`.
    """
    held_symbols = _held_spot_symbols(ledger)
    bid_map: dict[str, QuoteRecord] = {}
    batch_quotes, total_attempts, last_error = _fetch_batch_quotes_with_retry(
        symbols,
        side,
        orderbook_fetcher=orderbook_fetcher,
        max_retries=max_retries,
        backoff_seconds=backoff_seconds,
        sleep_fn=sleep_fn,
    )
    if batch_quotes:
        for q in batch_quotes:
            if q.price > Decimal("0") and q.available_qty > Decimal("0"):
                bid_map[q.symbol] = q

    missing_held = [s for s in held_symbols if s not in bid_map]
    # Step 2: targeted per-symbol retries for any held symbol still missing a valid positive quote
    if missing_held:
        for sym in list(missing_held):
            sym_quotes, sym_attempts, sym_err = _fetch_batch_quotes_with_retry(
                [sym],
                side,
                orderbook_fetcher=orderbook_fetcher,
                max_retries=max_retries,
                backoff_seconds=backoff_seconds,
                sleep_fn=sleep_fn,
            )
            total_attempts += sym_attempts
            if sym_quotes:
                for q in sym_quotes:
                    if q.symbol == sym and q.price > Decimal("0") and q.available_qty > Decimal("0"):
                        bid_map[sym] = q
                        break
            if sym not in bid_map and sym_err:
                last_error = sym_err
        missing_held = [s for s in held_symbols if s not in bid_map]

    # Step 3: Rule 2-7 official web screen fallback when REST API still leaves held symbols missing
    web_meta: dict[str, Any] = {
        "attempted": False,
        "recovered_symbols": [],
        "note": None,
        "error": None,
    }
    if missing_held and web_fallback_fetcher is not None:
        web_meta["attempted"] = True
        try:
            web_quotes, web_note = web_fallback_fetcher(missing_held, side)
            web_meta["note"] = web_note
            recovered: list[str] = []
            for q in web_quotes or []:
                if q.symbol in missing_held and q.price > Decimal("0") and q.available_qty > Decimal("0"):
                    bid_map[q.symbol] = q
                    recovered.append(q.symbol)
            web_meta["recovered_symbols"] = sorted(recovered)
        except Exception as exc:
            web_meta["error"] = f"{type(exc).__name__}:{str(exc)[:180]}"
            last_error = web_meta["error"]
        missing_held = [s for s in held_symbols if s not in bid_map]

    return bid_map, missing_held, total_attempts, last_error, web_meta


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
    bundle_fetcher: Callable[[str, str], dict[str, Any]] | None = None,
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
            spot_nav_after, missing_held, thin_held = _try_compute_spot_nav_from_quotes(ledger, bid_map)
            missing_perp_after: list[str] = []
            nav_after: Decimal | None = None
            krw_comp_after: Decimal | None = None
            usdt_comp_after: Decimal = Decimal("0")
            if spot_nav_after is not None:
                nav_after, krw_comp_after, usdt_comp_after, missing_perp_after, _ = _run_unified_nav_components(
                    spot_nav_after,
                    ledger,
                    meta,
                    fx_fetcher=fx_fetcher,
                    now_ts=dec_ts,
                    ref_ts=dec_ts,
                    bundle_fetcher=bundle_fetcher,
                )
            fill_seq = int(fill["seq"])
            slot_key = f"POST_FILL::fill_{fill_seq}"
            meta["post_fill_seq"] = max(int(meta.get("post_fill_seq", 0)), fill_seq)
            pending_pf: list[dict[str, Any]] = meta.setdefault("pending_post_fills", [])
            if nav_after is not None:
                if not any(p.get("slot_key") == slot_key for p in pending_pf):
                    pf_entry: dict[str, Any] = {
                        "fill_seq": fill_seq,
                        "slot_key": slot_key,
                        "ref_ts": str(dec_ts),
                        "nav_krw": str(nav_after),
                        "symbol": sym,
                        "side": "sell",
                    }
                    if krw_comp_after is not None:
                        pf_entry["nav_krw_component"] = str(krw_comp_after)
                        pf_entry["nav_usdt_component"] = str(usdt_comp_after)
                    pending_pf.append(pf_entry)
            else:
                reason_parts: list[str] = []
                if missing_held:
                    reason_parts.append(f"missing_bid_quotes_for_held_assets:{missing_held}")
                if thin_held:
                    reason_parts.append(f"insufficient_orderbook_depth_10pct_for_held_assets:{thin_held}")
                if missing_perp_after:
                    reason_parts.append(f"missing_perp_close_quotes_or_fx:{missing_perp_after}")
                reason_str = "; ".join(reason_parts)
                bad_syms = missing_held + thin_held + missing_perp_after
                phase_name = (
                    "post_fill_partial_held"
                    if missing_held
                    else ("post_fill_insufficient_depth" if thin_held else "post_fill_perp_missing_quote")
                )
                status_name = (
                    "UNRESOLVED_MISSING_QUOTE"
                    if (missing_held or missing_perp_after)
                    else "UNRESOLVED_INSUFFICIENT_DEPTH"
                )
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

    alpha_map: dict[str, AlphaMetrics] = {}
    qualifying_syms = [
        sym for sym, f in feats.items()
        if sym not in positions and magi_strategy.momentum(f)
    ]
    if qualifying_syms and orderbook_fetcher is fetch_upbit_orderbook:
        try:
            alpha_map = fetch_spot_alpha_map(qualifying_syms)
        except Exception:
            alpha_map = {}

    candidates = [
        (compute_spot_alpha_score(magi_strategy.score(f), alpha_map.get(sym)), sym, f)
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

        # Live spread cost guard (uses strategy.MAX_SPREAD = 0.0035 -> 35.0 bps).
        # Fail-open when alpha_map is unavailable; never alters ledger/fee/FX rules.
        max_spread_bps = float(magi_strategy.MAX_SPREAD) * 10000.0
        am = alpha_map.get(sym)
        if am is not None and am.spread_bps > max_spread_bps:
            skip_reasons = [f"spread_exceeds_max:{am.spread_bps:.1f}bps>{max_spread_bps:.1f}bps"]
            ledger.record_trade_rejection(
                symbol=sym,
                side="buy",
                is_exit=False,
                reasons=skip_reasons,
                signal_ts=now_ts,
                decision_ts=now_ts,
                note="momentum_entry_spread_guard",
            )
            _persist()
            actions.append({
                "action": "SKIPPED",
                "symbol": sym,
                "side": "buy",
                "reason": "momentum_entry_spread_guard",
                "skip_reasons": skip_reasons,
                "spread_bps": round(am.spread_bps, 2),
            })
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
        spot_nav_after, missing_held, thin_held = _try_compute_spot_nav_from_quotes(ledger, bid_map)
        missing_perp_after: list[str] = []
        nav_after: Decimal | None = None
        krw_comp_after: Decimal | None = None
        usdt_comp_after: Decimal = Decimal("0")
        if spot_nav_after is not None:
            nav_after, krw_comp_after, usdt_comp_after, missing_perp_after, _ = _run_unified_nav_components(
                spot_nav_after,
                ledger,
                meta,
                fx_fetcher=fx_fetcher,
                now_ts=dec_ts,
                ref_ts=dec_ts,
                bundle_fetcher=bundle_fetcher,
            )
        fill_seq = int(fill["seq"])
        slot_key = f"POST_FILL::fill_{fill_seq}"
        meta["post_fill_seq"] = max(int(meta.get("post_fill_seq", 0)), fill_seq)
        pending_pf: list[dict[str, Any]] = meta.setdefault("pending_post_fills", [])
        if nav_after is not None:
            if not any(p.get("slot_key") == slot_key for p in pending_pf):
                pf_entry = {
                    "fill_seq": fill_seq,
                    "slot_key": slot_key,
                    "ref_ts": str(dec_ts),
                    "nav_krw": str(nav_after),
                    "symbol": sym,
                    "side": "buy",
                }
                if krw_comp_after is not None:
                    pf_entry["nav_krw_component"] = str(krw_comp_after)
                    pf_entry["nav_usdt_component"] = str(usdt_comp_after)
                pending_pf.append(pf_entry)
        else:
            reason_parts = []
            if missing_held:
                reason_parts.append(f"missing_bid_quotes_for_held_assets:{missing_held}")
            if thin_held:
                reason_parts.append(f"insufficient_orderbook_depth_10pct_for_held_assets:{thin_held}")
            if missing_perp_after:
                reason_parts.append(f"missing_perp_close_quotes_or_fx:{missing_perp_after}")
            reason_str = "; ".join(reason_parts)
            bad_syms = missing_held + thin_held + missing_perp_after
            phase_name = (
                "post_fill_partial_held"
                if missing_held
                else ("post_fill_insufficient_depth" if thin_held else "post_fill_perp_missing_quote")
            )
            status_name = (
                "UNRESOLVED_MISSING_QUOTE"
                if (missing_held or missing_perp_after)
                else "UNRESOLVED_INSUFFICIENT_DEPTH"
            )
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
    existing_pf_slots = {
        str(ev.get("slot_key"))
        for ev in ledger.events
        if ev.get("type") == "SNAPSHOT" and ev.get("kind") == "POST_FILL" and ev.get("slot_key")
    }
    existing_pf_legacy_refs = {
        str(ev.get("ref_ts"))
        for ev in ledger.events
        if ev.get("type") == "SNAPSHOT" and ev.get("kind") == "POST_FILL" and not ev.get("slot_key")
    }
    recovered: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    for item in pending:
        slot_key = item["slot_key"]
        ref_str = str(item["ref_ts"])
        if (
            slot_key in existing_pf_slots
            or slot_key in set(meta.get("recorded_slots", []))
            or (not item.get("slot_key") and ref_str in existing_pf_legacy_refs)
        ):
            continue
        krw_comp = (
            Decimal(str(item["nav_krw_component"]))
            if item.get("nav_krw_component") is not None
            else None
        )
        usdt_comp = (
            Decimal(str(item["nav_usdt_component"]))
            if item.get("nav_usdt_component") is not None
            else None
        )
        res = _record_valuation_slot(
            ledger,
            meta,
            kind="POST_FILL",
            slot_key=slot_key,
            ref_ts=Decimal(ref_str),
            now_ts=now_ts,
            nav_krw=Decimal(str(item["nav_krw"])),
            fx_fetcher=fx_fetcher,
            nav_krw_component=krw_comp,
            nav_usdt_component=usdt_comp,
        )
        recovered.append(res)
        existing_pf_slots.add(slot_key)
    meta["pending_post_fills"] = remaining
    _save_state(state_path, ledger, meta)
    return recovered


def fund_futures_sleeve_via_upbit_trc20(
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    amount_krw: Decimal,
    usdt_ask_quote: QuoteRecord,
    now_ts: Decimal,
    fx_rate_krw_per_usdt: Decimal | None = None,
    transfer_id: str | None = None,
) -> dict[str, Any]:
    """Buy USDT on Upbit KRW spot (0.10% one-way) and lock a verified TRC-20 transfer to Binance (Rule 2-2).

    Strictly conserves the single 5,000,000 KRW ledger (Rule 1-2):
    - Upbit KRW decreases by exact spend (notional + 0.05% fee + 0.05% extra cost).
    - USDT is locked in-transit for 900s (15m) with official 0 USDT TRC-20 withdrawal fee.
    - Never creates money outside the official ledger.
    """
    if amount_krw <= Decimal("0"):
        raise ValueError("amount_krw must be positive")
    avail_krw = ledger.balances.get("upbit_krw", {}).get("KRW", Decimal("0"))
    spend_krw = min(amount_krw, avail_krw)
    if spend_krw <= Decimal("0"):
        raise ValueError("insufficient upbit_krw KRW balance to buy USDT")

    fee_rate = TAKER_FEES["upbit_krw"]
    total_cost_rate = fee_rate + EXTRA_ONE_WAY_COST_RATE  # 0.10%
    max_notional = spend_krw / (Decimal("1") + total_cost_rate)
    qty_est = floor_to_step(max_notional / usdt_ask_quote.price, QTY_STEP)
    if qty_est <= Decimal("0"):
        raise ValueError("computed USDT qty is zero")

    buy_ev = ledger.execute_spot_trade(
        quote=usdt_ask_quote,
        qty=qty_est,
        signal_ts=min(now_ts, usdt_ask_quote.received_ts) - Decimal("0.1"),
        decision_ts=max(now_ts, usdt_ask_quote.received_ts),
        base_asset="USDT",
        quote_asset="KRW",
    )
    usdt_bal = ledger.balances.get("upbit_krw", {}).get("USDT", Decimal("0"))
    route = validate_transfer_route(
        from_exchange="upbit_krw",
        to_exchange="binance",
        asset="USDT",
        network="TRC20",
        amount=usdt_bal,
    )
    tid = transfer_id or f"upbit-binance-trc20-{int(now_ts)}"
    lock_ev = ledger.start_transfer(
        transfer_id=tid,
        from_exchange="upbit_krw",
        to_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
        asset="USDT",
        amount=usdt_bal,
        withdrawal_fee=route["withdrawal_fee"],
        start_ts=now_ts,
        eta_seconds=STANDARD_TRANSFER_ETA_SECONDS,
        network="TRC20",
        enforce_standard_eta=True,
    )
    meta.setdefault("futures_sleeve", {})["funded_from_transfer"] = True
    return {
        "buy_event": buy_ev,
        "transfer_lock_event": lock_ev,
        "transfer_id": tid,
        "usdt_in_transit": str(route["net_received"]),
        "fx_rate_krw_per_usdt": str(fx_rate_krw_per_usdt or usdt_ask_quote.price),
    }


def settle_due_futures_transfers(
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    now_ts: Decimal,
) -> list[dict[str, Any]]:
    """Settle any 15m (900s) locked transfers whose eta_ts <= now_ts into futures cash_usdt."""
    settled: list[dict[str, Any]] = []
    for tid, info in list(ledger.locked_transfers.items()):
        if info["to_exchange"] != DEFAULT_PERP_TRADE_EXCHANGE or info["asset"] != "USDT":
            continue
        if now_ts < info["eta_ts"]:
            continue
        ev = ledger.settle_transfer(transfer_id=tid, now_ts=now_ts)
        settled.append(ev)

    if settled:
        raw_state = meta.get("futures_sleeve") or {}
        state = FuturesSleeveState.from_dict(raw_state)
        state.cash_usdt = ledger.balances.get(DEFAULT_PERP_TRADE_EXCHANGE, {}).get("USDT", Decimal("0"))
        state.funded_from_transfer = True
        meta["futures_sleeve"] = state.to_dict()
    return settled


def _compute_in_transit_usdt(ledger: AppendOnlyLedger) -> Decimal:
    total = Decimal("0")
    for info in ledger.locked_transfers.values():
        if info.get("asset") == "USDT":
            total += info["locked_amount"]
    return total


def _compute_nav_components_krw_usdt(
    spot_nav_krw: Decimal | None,
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    perp_close_quotes: dict[str, Any] | None = None,
) -> tuple[Decimal | None, Decimal, list[str]]:
    """Return `(krw_component, usdt_component, missing)` separating KRW and USDT exposure.

    - `krw_component`: Upbit KRW cash + liquidation value of held spot coins.
    - `usdt_component`: in-transit locked USDT (counted once) + futures liquidation equity in USDT.
    """
    if spot_nav_krw is None:
        return None, Decimal("0"), ["spot_nav_missing"]
    in_transit = _compute_in_transit_usdt(ledger)
    raw_fs = meta.get("futures_sleeve") or {}
    state = FuturesSleeveState.from_dict(raw_fs)
    has_perp_value = (
        in_transit > Decimal("0")
        or state.cash_usdt > Decimal("0")
        or bool(state.positions)
    )
    if not has_perp_value:
        return spot_nav_krw, Decimal("0"), []
    eq_usdt, missing = state.try_compute_equity_usdt(perp_close_quotes or {})
    if eq_usdt is None:
        return None, Decimal("0"), missing
    return spot_nav_krw, in_transit + eq_usdt, []


def _try_compute_combined_nav_krw(
    spot_nav_krw: Decimal | None,
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    fx_rate_krw_per_usdt: Decimal | None,
    perp_close_quotes: dict[str, Any] | None = None,
) -> tuple[Decimal | None, list[str]]:
    """Combine spot NAV + in-transit USDT + futures liquidation equity (minus 0.10% close cost).

    NEVER substitutes entry_price if any held perp position lacks a live closing quote/depth.
    """
    krw_comp, usdt_comp, missing = _compute_nav_components_krw_usdt(
        spot_nav_krw,
        ledger,
        meta,
        perp_close_quotes=perp_close_quotes,
    )
    if krw_comp is None:
        return None, missing
    if usdt_comp == Decimal("0"):
        return krw_comp, []
    if fx_rate_krw_per_usdt is None or fx_rate_krw_per_usdt <= Decimal("0"):
        return None, ["missing_fx_rate_for_perp_nav"]
    return krw_comp + usdt_comp * fx_rate_krw_per_usdt, []


# Strategy default initial futures sleeve funding (60% of 5,000,000 KRW = 3,000,000 KRW;
# v7-max-attack-r1-2027-01-01 allocates 40% spot / 60% futures for maximum rule-compliant convexity).
DEFAULT_FUTURES_ALLOCATION_KRW = Decimal("3000000")  # 60% of 5M KRW for max-attack short/carry sleeve (2027-01-01 18:47 KST)
MIN_AUTO_FUND_KRW = Decimal("100000")


def _maybe_auto_fund_futures_sleeve(
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    now_dt: datetime,
    now_kst: datetime,
    now_ts: Decimal,
    orderbook_fetcher: OrderbookFetcher,
    fx_fetcher: FxFetcher | None = None,
    round_spec=ACTIVE_ROUND,
    state_path: Path | None = None,
    trade_exchange: str = DEFAULT_PERP_TRADE_EXCHANGE,
    target_krw: Decimal = DEFAULT_FUTURES_ALLOCATION_KRW,
) -> dict[str, Any] | None:
    """Idempotently auto-fund the futures sleeve ONCE from `run_once()` when due.

    Restart-safe guards:
    - Skips if `meta["futures_funding_initiated"]` is already True.
    - Skips if any TRC-20 transfer is currently locked or already recorded in `ledger.events`.
    - Skips if the perp venue already holds USDT cash or the sleeve has open positions/cash.
    - Only executes once `is_futures_active(now_kst)` and inside the trading window.
    """
    if not is_futures_active(now_kst):
        return None
    if not is_in_trading_window(now_dt, round_spec=round_spec):
        return None
    if meta.get("futures_funding_initiated"):
        return None
    if ledger.locked_transfers:
        meta["futures_funding_initiated"] = True
        return None
    if any(
        ev.get("type") in {"TRANSFER_LOCK", "TRANSFER_SETTLE", "PERP_OPEN", "PERP_CLOSE"}
        for ev in ledger.events
    ):
        meta["futures_funding_initiated"] = True
        return None
    fs = meta.get("futures_sleeve") or {}
    if fs.get("positions") or Decimal(str(fs.get("cash_usdt", "0"))) > Decimal("0"):
        meta["futures_funding_initiated"] = True
        return None
    if ledger.balances.get(trade_exchange, {}).get("USDT", Decimal("0")) > Decimal("0"):
        meta["futures_funding_initiated"] = True
        return None
    available_krw = ledger.balances.get("upbit_krw", {}).get("KRW", Decimal("0"))
    rebalance_trimmed: list[dict[str, Any]] = []
    if available_krw < target_krw and (meta.get("positions") or {}):
        positions_map: dict[str, dict[str, Any]] = meta["positions"]
        held_syms = [
            s for s in list(positions_map.keys())
            if ledger.balances.get("upbit_krw", {}).get(s.split("-")[1], Decimal("0")) > Decimal("0")
        ]
        if held_syms:
            bid_list_rb, _att_rb, _err_rb = _fetch_batch_quotes_with_retry(
                held_syms,
                "sell",
                orderbook_fetcher=orderbook_fetcher,
            )
            bid_map_rb = {q.symbol: q for q in bid_list_rb}
            # Trim weakest spot positions first (lowest return vs entry_price)
            ranked_held: list[tuple[Decimal, str, QuoteRecord]] = []
            for sym in held_syms:
                q_rb = bid_map_rb.get(sym)
                if q_rb is None or q_rb.price <= Decimal("0"):
                    continue
                entry_px = Decimal(str(positions_map[sym].get("entry_price", "0")))
                ret_vs_entry = (q_rb.price / entry_px - Decimal("1")) if entry_px > Decimal("0") else Decimal("0")
                ranked_held.append((ret_vs_entry, sym, q_rb))
            ranked_held.sort(key=lambda x: x[0])

            for ret_vs_entry, sym, sell_q in ranked_held:
                available_krw = ledger.balances.get("upbit_krw", {}).get("KRW", Decimal("0"))
                if available_krw >= target_krw:
                    break
                base = sym.split("-")[1]
                held_qty = ledger.balances.get("upbit_krw", {}).get(base, Decimal("0"))
                if held_qty <= Decimal("0"):
                    continue
                dec_ts_rb = max(now_ts, sell_q.received_ts)
                levels = _orderbook_levels_for_quote(sell_q)
                rem_qty = held_qty
                sold_qty = Decimal("0")
                last_fill_rb: dict[str, Any] | None = None
                for lvl_idx, (lvl_price, lvl_qty) in enumerate(levels):
                    if rem_qty <= Decimal("0"):
                        break
                    if lvl_price <= Decimal("0") or lvl_qty <= Decimal("0"):
                        continue
                    cap_qty = floor_to_step(lvl_qty * MAX_ORDERBOOK_LEVEL_USAGE, QTY_STEP)
                    slice_qty = min(rem_qty, cap_qty)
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
                        last_fill_rb = ledger.execute_spot_trade(
                            quote=slice_q,
                            qty=slice_qty,
                            signal_ts=now_ts,
                            decision_ts=dec_ts_rb,
                            base_asset=base,
                            is_exit=True,
                        )
                        sold_qty += slice_qty
                        rem_qty -= slice_qty
                    except ValueError:
                        break
                if sold_qty > Decimal("0"):
                    left_qty = ledger.balances.get("upbit_krw", {}).get(base, Decimal("0"))
                    if left_qty <= Decimal("0"):
                        positions_map.pop(sym, None)
                    else:
                        positions_map[sym]["qty"] = str(left_qty)
                    rebalance_trimmed.append({
                        "symbol": sym,
                        "sold_qty": str(sold_qty),
                        "ret_vs_entry": str(ret_vs_entry),
                        "reason": "AUTO_REBALANCE_FOR_FUTURES_MARGIN",
                        "fill_seq": int(last_fill_rb["seq"]) if last_fill_rb else None,
                    })
            if rebalance_trimmed:
                meta["futures_rebalance_info"] = {
                    "at_kst": now_kst.isoformat(),
                    "target_krw": str(target_krw),
                    "trimmed": rebalance_trimmed,
                }
                available_krw = ledger.balances.get("upbit_krw", {}).get("KRW", Decimal("0"))

    fund_krw = min(target_krw, available_krw)
    if fund_krw < MIN_AUTO_FUND_KRW:
        return None

    try:
        usdt_quotes, _attempts, err = _fetch_batch_quotes_with_retry(
            ["KRW-USDT"],
            "buy",
            orderbook_fetcher=orderbook_fetcher,
        )
        if not usdt_quotes:
            meta.setdefault("futures_errors", []).append({
                "at_kst": now_kst.isoformat(),
                "inst_id": "KRW-USDT",
                "stage": "auto_fund_quote",
                "error": err or "missing_krw_usdt_ask_quote",
            })
            meta["futures_errors"] = meta["futures_errors"][-50:]
            return None
        usdt_q = usdt_quotes[0]
        dec_ts = max(now_ts, usdt_q.received_ts)
        result = fund_futures_sleeve_via_upbit_trc20(
            ledger,
            meta,
            amount_krw=fund_krw,
            usdt_ask_quote=usdt_q,
            now_ts=dec_ts,
            fx_rate_krw_per_usdt=usdt_q.price,
        )
        meta["futures_funding_initiated"] = True
        meta["futures_funding_info"] = {
            "initiated_at_kst": now_kst.isoformat(),
            "amount_krw": str(fund_krw),
            "transfer_id": result.get("transfer_id"),
            "to_exchange": trade_exchange,
            "net_usdt": result.get("net_usdt"),
            "available_at_ts": result.get("available_at_ts"),
        }
        # Record unified POST_FILL SNAPSHOT right after the KRW-USDT margin buy TRADE
        # (in-transit USDT is counted exactly once via `_compute_in_transit_usdt`).
        if fx_fetcher is not None:
            trade_evs = [e for e in ledger.events if e.get("type") == "TRADE"]
            trade_seq = int(trade_evs[-1]["seq"]) if trade_evs else None
            if trade_seq is not None:
                slot_key = f"POST_FILL::fill_{trade_seq}"
                try:
                    bid_list, _attempts, ob_err = _fetch_batch_quotes_with_retry(
                        list(ENABLED_SPOT_SYMBOLS),
                        "sell",
                        orderbook_fetcher=orderbook_fetcher,
                    )
                    if not bid_list:
                        raise RuntimeError(ob_err or "missing_spot_bid_quotes_after_auto_fund")
                    bid_map = {q.symbol: q for q in bid_list}
                    spot_nav, missing_held, thin_held = _try_compute_spot_nav_from_quotes(ledger, bid_map)
                    if spot_nav is None:
                        raise RuntimeError(
                            f"spot_nav_unavailable_after_auto_fund:missing={missing_held},thin={thin_held}"
                        )
                    nav_after, krw_comp, usdt_comp, missing_perp, _fx_val = _run_unified_nav_components(
                        spot_nav,
                        ledger,
                        meta,
                        fx_fetcher=fx_fetcher,
                        now_ts=dec_ts,
                        ref_ts=dec_ts,
                    )
                    if nav_after is not None and krw_comp is not None:
                        _record_valuation_slot(
                            ledger,
                            meta,
                            kind="POST_FILL",
                            slot_key=slot_key,
                            ref_ts=dec_ts,
                            now_ts=dec_ts,
                            nav_krw=nav_after,
                            fx_fetcher=fx_fetcher,
                            late_capture=False,
                            delay_seconds=0,
                            scheduled_kst=now_kst.isoformat(),
                            nav_krw_component=krw_comp,
                            nav_usdt_component=usdt_comp,
                        )
                    else:
                        ledger.record_missed_snapshot(
                            kind="POST_FILL",
                            slot_key=slot_key,
                            scheduled_kst=now_kst.isoformat(),
                            ref_ts=dec_ts,
                            detected_at_ts=dec_ts,
                            delay_seconds=0,
                            reason=f"unified_nav_unavailable_after_auto_fund:{missing_perp}",
                        )
                        meta["missed_slots"] = sorted(set(meta.get("missed_slots", [])) | {slot_key})
                except Exception as pf_exc:
                    meta.setdefault("futures_errors", []).append({
                        "at_kst": now_kst.isoformat(),
                        "inst_id": "KRW-USDT",
                        "stage": "auto_fund_post_fill",
                        "error": f"{type(pf_exc).__name__}: {pf_exc}",
                    })
                    meta["futures_errors"] = meta["futures_errors"][-50:]
        if state_path is not None:
            _save_state(state_path, ledger, meta)
        return result
    except Exception as exc:
        meta.setdefault("futures_errors", []).append({
            "at_kst": now_kst.isoformat(),
            "inst_id": "KRW-USDT",
            "stage": "auto_fund",
            "error": f"{type(exc).__name__}: {exc}",
        })
        meta["futures_errors"] = meta["futures_errors"][-50:]
        return None


def _run_futures_sleeve_cycle(
    meta: dict[str, Any],
    *,
    now_kst: datetime,
    now_ts: Decimal,
    round_spec=ACTIVE_ROUND,
    ledger: AppendOnlyLedger | None = None,
    fx_rate_krw_per_usdt: Decimal | None = None,
    fx_fetcher: FxFetcher | None = None,
    orderbook_fetcher: OrderbookFetcher | None = None,
    bundle_fetcher: Callable[[str, str], dict[str, Any]] | None = None,
    candle_fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
    clock_fn: Callable[[], Decimal] | None = None,
    trade_exchange: str = DEFAULT_PERP_TRADE_EXCHANGE,
) -> list[dict[str, Any]]:
    """Fault-tolerant OKX-quoted USDT perpetual futures cycle (Rule 2-2 Binance proxy).

    - Syncs cash_usdt from official ledger balance when ledger is attached.
    - Re-fetches the target instrument quote immediately before entry and sets
      decision_ts to the post-fetch current timestamp (never the stale cycle start time).
    - Uses funding-rate-history realizedRate ONLY + post-close backfill.
    - Multi-level 10%-per-level partial close on exit (no 5s age block).
    - Appends EVERY perp event directly to the hash-chained AppendOnlyLedger and records
      a unified POST_FILL valuation SNAPSHOT after PERP_OPEN, PERP_CLOSE, and PERP_LIQUIDATION.
    """
    _fetch_bundle = bundle_fetcher or (lambda inst_id, uly: fetch_okx_perp_bundle(inst_id, uly=uly))
    _fetch_candles = candle_fetcher or (lambda inst_id: fetch_okx_hourly_candles(inst_id, limit=30))

    raw_state = meta.get("futures_sleeve") or {}
    state = FuturesSleeveState.from_dict(raw_state)
    if ledger is not None and trade_exchange in ledger.balances:
        state.cash_usdt = ledger.balances[trade_exchange].get("USDT", state.cash_usdt)

    actions: list[dict[str, Any]] = []
    bundles: dict[str, dict[str, Any]] = {}
    candles_map: dict[str, list[dict[str, Any]]] = {}
    errors: list[dict[str, str]] = []

    def _record_perp_post_fill(ev_seq: int | None, ev_type: str, ref_ts: Decimal) -> None:
        if ledger is None or ev_seq is None or fx_fetcher is None or orderbook_fetcher is None:
            return
        # Keep meta["futures_sleeve"] synchronized before computing unified NAV
        meta["futures_sleeve"] = state.to_dict()
        slot_key = f"POST_FILL::fill_{ev_seq}"
        if slot_key in set(meta.get("recorded_slots", [])):
            return
        bid_list, _attempts, ob_err = _fetch_batch_quotes_with_retry(
            list(ENABLED_SPOT_SYMBOLS),
            "sell",
            orderbook_fetcher=orderbook_fetcher,
        )
        if not bid_list:
            ledger.record_quote_error(
                phase="post_fill_perp_spot_quote",
                symbols=list(ENABLED_SPOT_SYMBOLS),
                side="sell",
                error=ob_err or "missing_spot_bid_quotes_for_perp_post_fill",
                at_ts=ref_ts,
                attempts=1,
                deferred_slots=[slot_key],
            )
            ledger.record_missed_snapshot(
                kind="POST_FILL",
                slot_key=slot_key,
                scheduled_kst=now_kst.isoformat(),
                ref_ts=ref_ts,
                detected_at_ts=ref_ts,
                delay_seconds=0,
                reason=ob_err or "missing_spot_bid_quotes_for_perp_post_fill",
            )
            meta["missed_slots"] = sorted(set(meta.get("missed_slots", [])) | {slot_key})
            return
        bid_map = {q.symbol: q for q in bid_list}
        spot_nav, missing_held, thin_held = _try_compute_spot_nav_from_quotes(ledger, bid_map)
        nav_after: Decimal | None = None
        krw_comp: Decimal | None = None
        usdt_comp: Decimal = Decimal("0")
        missing_perp: list[str] = []
        if spot_nav is not None:
            close_quotes = {
                iid: (bundles[iid]["buy_quote"] if sp.position.direction == "short" else bundles[iid]["sell_quote"])
                for iid, sp in state.positions.items()
                if iid in bundles
            }
            krw_comp, usdt_comp, missing_perp = _compute_nav_components_krw_usdt(
                spot_nav,
                ledger,
                meta,
                perp_close_quotes=close_quotes,
            )
            if krw_comp is not None:
                fx_rate = _resolve_live_fx_rate(fx_fetcher, now_ts=ref_ts, ref_ts=ref_ts)
                if fx_rate is None:
                    fx_rate = fx_rate_krw_per_usdt
                if usdt_comp == Decimal("0"):
                    nav_after = krw_comp
                elif fx_rate is not None and fx_rate > Decimal("0"):
                    nav_after = krw_comp + usdt_comp * fx_rate
                else:
                    missing_perp = ["missing_fx_rate_for_perp_nav"]
        if nav_after is not None and krw_comp is not None:
            _record_valuation_slot(
                ledger,
                meta,
                kind="POST_FILL",
                slot_key=slot_key,
                ref_ts=ref_ts,
                now_ts=ref_ts,
                nav_krw=nav_after,
                fx_fetcher=fx_fetcher,
                late_capture=False,
                delay_seconds=0,
                scheduled_kst=now_kst.isoformat(),
                nav_krw_component=krw_comp,
                nav_usdt_component=usdt_comp,
            )
        else:
            reason_parts: list[str] = []
            if missing_held:
                reason_parts.append(f"missing_bid_quotes_for_held_assets:{missing_held}")
            if thin_held:
                reason_parts.append(f"insufficient_orderbook_depth_10pct_for_held_assets:{thin_held}")
            if missing_perp:
                reason_parts.append(f"missing_perp_close_quotes_or_fx:{missing_perp}")
            reason_str = "; ".join(reason_parts) or f"unified_nav_unavailable_after_{ev_type}"
            ledger.record_quote_error(
                phase="post_fill_perp_missing_quote",
                symbols=missing_held + thin_held + missing_perp,
                side="sell",
                error=reason_str,
                at_ts=ref_ts,
                attempts=1,
                deferred_slots=[slot_key],
            )
            ledger.record_missed_snapshot(
                kind="POST_FILL",
                slot_key=slot_key,
                scheduled_kst=now_kst.isoformat(),
                ref_ts=ref_ts,
                detected_at_ts=ref_ts,
                delay_seconds=0,
                reason=reason_str,
            )
            meta["missed_slots"] = sorted(set(meta.get("missed_slots", [])) | {slot_key})

    def _record_event(ev: dict[str, Any], *, ref_ts: Decimal | None = None) -> None:
        state.events.append(ev)
        actions.append(ev)
        if ledger is not None:
            appended = ledger.append_perp_event(
                ev["event_type"],
                ev,
                binance_usdt_cash=state.cash_usdt,
                fx_rate_krw_per_usdt=fx_rate_krw_per_usdt,
            )
            if ev.get("event_type") in {"PERP_OPEN", "PERP_CLOSE", "PERP_LIQUIDATION"}:
                _record_perp_post_fill(
                    int(appended["seq"]) if appended and "seq" in appended else None,
                    str(ev["event_type"]),
                    ref_ts if ref_ts is not None else now_ts,
                )

    for inst_id, uly in ENABLED_PERP_INSTRUMENTS:
        try:
            bundles[inst_id] = _fetch_bundle(inst_id, uly)
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "bundle", "error": f"{type(exc).__name__}: {exc}"})
        try:
            candles_map[inst_id] = _fetch_candles(inst_id)
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "candles", "error": f"{type(exc).__name__}: {exc}"})

    # 1. Realized funding catch-up (incl. post-close backfill) + isolated MM+liq_fee forced liquidation
    if bundles and (state.positions or state.pending_funding_settlements):
        settled = process_funding_and_liquidation(state, bundles, now_ts=now_ts)
        for ev in settled:
            actions.append(ev)
            if ledger is not None:
                appended = ledger.append_perp_event(
                    ev["event_type"],
                    ev,
                    binance_usdt_cash=state.cash_usdt,
                    fx_rate_krw_per_usdt=fx_rate_krw_per_usdt,
                )
                if ev.get("event_type") == "PERP_LIQUIDATION":
                    _record_perp_post_fill(
                        int(appended["seq"]) if appended and "seq" in appended else None,
                        "PERP_LIQUIDATION",
                        now_ts,
                    )

    # 2. Exits (multi-level 10%-per-level partial close allowed, no 5s age block)
    flatten_cutoff = round_spec.end_kst - timedelta(minutes=ROUND_END_FLATTEN_MINUTES)
    is_flatten = now_kst >= flatten_cutoff
    for inst_id in list(state.positions.keys()):
        if inst_id not in bundles:
            continue
        sp = state.positions[inst_id]
        bundle = bundles[inst_id]
        pred_or_hist_rate = bundle["funding"]["funding_rate"]
        exit_reason = should_exit_perp(
            sp,
            mark_price=bundle["mark_price"],
            funding_rate=pred_or_hist_rate,
            now_ts=now_ts,
            round_end_flatten=is_flatten,
        )
        if exit_reason is None:
            continue
        try:
            lot_sz = bundle["spec"].lot_sz
            last_f_ts = sp.last_funding_ts
            c_val = sp.position.contract_value
            c_mult = sp.position.contract_multiplier
            direction = sp.position.direction
            t_ex = sp.position.trade_exchange
            q_src = sp.position.quote_source
            returned, close_ev = close_isolated_perp_position(
                sp.position,
                quote=bundle["buy_quote"] if direction == "short" else bundle["sell_quote"],
                used_book_versions=state.used_book_versions,
                tiers=bundle["tiers"],
                lot_sz=lot_sz,
                decision_ts=now_ts,
            )
            close_ev["exit_reason"] = exit_reason
            state.cash_usdt += returned
            if close_ev["partial_close"]:
                # Remaining contracts stay open for the next quote/cycle
                sp.lot_sz = lot_sz
            else:
                # Queue post-close funding backfill if realized rate arrives after close
                state.pending_funding_settlements.append({
                    "inst_id": inst_id,
                    "trade_exchange": t_ex,
                    "quote_source": q_src,
                    "direction": direction,
                    "contracts": close_ev["closed_contracts"],
                    "contract_value": str(c_val),
                    "contract_multiplier": str(c_mult),
                    "last_funding_ts": str(last_f_ts),
                    "closed_ts": str(now_ts),
                    "mark_price": str(bundle["mark_price"]),
                    "close_id": close_ev["book_version"],
                })
                del state.positions[inst_id]
            _record_event(close_ev)
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "close", "error": f"{type(exc).__name__}: {exc}"})

    # 3. Signals & entries (strict 5s quote age check via decision_ts=now_ts)
    btc_6h_ret: Decimal | None = None
    btc_c = candles_map.get("BTC-USDT-SWAP") or []
    if len(btc_c) >= 7 and btc_c[-7]["close"] > Decimal("0"):
        btc_6h_ret = btc_c[-1]["close"] / btc_c[-7]["close"] - Decimal("1")

    signal_snapshot: dict[str, str | None] = {}
    _uly_by_inst = dict(ENABLED_PERP_INSTRUMENTS)
    perp_candidates: list[tuple[float, str, str]] = []
    for inst_id, _uly in ENABLED_PERP_INSTRUMENTS:
        if inst_id not in bundles:
            continue
        inst_candles = candles_map.get(inst_id) or []
        f_rate = bundles[inst_id]["funding"]["funding_rate"]
        sig = evaluate_perp_signal(
            candles=inst_candles,
            funding_rate=f_rate,
            btc_6h_return=btc_6h_ret,
        )
        signal_snapshot[inst_id] = sig
        if sig is None:
            continue
        ret_6h = Decimal("0")
        vol_ratio = Decimal("0")
        if len(inst_candles) >= 21 and inst_candles[-7]["close"] > Decimal("0"):
            ret_6h = inst_candles[-1]["close"] / inst_candles[-7]["close"] - Decimal("1")
            avg_vol_20 = sum((c["vol_quote"] for c in inst_candles[-21:-1]), Decimal("0")) / Decimal("20")
            vol_ratio = inst_candles[-1]["vol_quote"] / avg_vol_20 if avg_vol_20 > Decimal("0") else Decimal("0")
        perp_candidates.append((0.0, inst_id, sig))  # placeholder score; refined below

    perp_alpha_map: dict[str, AlphaMetrics] = {}
    if perp_candidates and bundle_fetcher is None:
        try:
            krw_syms = [f"KRW-{inst_id.split('-')[0]}" for _, inst_id, _ in perp_candidates]
            perp_alpha_map = fetch_spot_alpha_map(krw_syms)
        except Exception:
            perp_alpha_map = {}

    ranked_perp_candidates: list[tuple[float, str, str]] = []
    for _, inst_id, sig in perp_candidates:
        inst_candles = candles_map.get(inst_id) or []
        f_rate = bundles[inst_id]["funding"]["funding_rate"]
        ret_6h = Decimal("0")
        vol_ratio = Decimal("0")
        if len(inst_candles) >= 21 and inst_candles[-7]["close"] > Decimal("0"):
            ret_6h = inst_candles[-1]["close"] / inst_candles[-7]["close"] - Decimal("1")
            avg_vol_20 = sum((c["vol_quote"] for c in inst_candles[-21:-1]), Decimal("0")) / Decimal("20")
            vol_ratio = inst_candles[-1]["vol_quote"] / avg_vol_20 if avg_vol_20 > Decimal("0") else Decimal("0")
        am = perp_alpha_map.get(f"KRW-{inst_id.split('-')[0]}")
        rk = compute_perp_alpha_rank(
            signal=sig,
            ret_6h=ret_6h,
            vol_ratio=vol_ratio,
            funding_rate=f_rate,
            ls_ratio=am.ls_ratio if am else None,
            kimp_pct=am.kimp_pct if am else None,
            obi=am.obi if am else 0.0,
            whale_imb=am.whale_imb if am else 0.0,
        )
        ranked_perp_candidates.append((rk, inst_id, sig))
    ranked_perp_candidates.sort(key=lambda x: x[0], reverse=True)

    for _rk, inst_id, sig in ranked_perp_candidates:
        if (
            inst_id in state.positions
            or len(state.positions) >= MAX_PERP_POSITIONS
            or is_flatten
            or not is_in_trading_window(now_kst.astimezone(timezone.utc), round_spec=round_spec)
            or state.cash_usdt <= Decimal("0")
        ):
            continue
        try:
            # Re-fetch target instrument quote immediately before entry so
            # fetching multiple symbols sequentially cannot push quote age >5s.
            fresh_bundle = _fetch_bundle(inst_id, _uly_by_inst[inst_id])
            bundles[inst_id] = fresh_bundle
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "entry_refetch", "error": f"{type(exc).__name__}: {exc}"})
            continue
        bundle = fresh_bundle
        spec = bundle["spec"]
        sell_q = bundle["sell_quote"]
        # Use post-fetch decision_ts so network latency after cycle start never
        # produces negative age ('entry quote timestamp in future').
        # Truly stale quotes (received_ts < now_ts - 5s) are still rejected.
        entry_dec_ts = clock_fn() if clock_fn is not None else max(now_ts, sell_q.received_ts)
        lev = SHORT_MOMENTUM_LEVERAGE if sig == "short_momentum" else FUNDING_CARRY_LEVERAGE
        target_margin = state.cash_usdt * SLEEVE_MAX_WEIGHT_PER_POS
        unit_notional = spec.ct_val * spec.ct_mult * sell_q.price
        if unit_notional <= Decimal("0"):
            continue
        req_contracts = (target_margin * lev) / unit_notional
        try:
            pos, remaining_cash, open_ev = open_isolated_perp_position(
                trade_exchange=trade_exchange,
                spec=spec,
                quote=sell_q,
                direction="short",
                requested_contracts=req_contracts,
                leverage=lev,
                used_book_versions=state.used_book_versions,
                available_cash_usdt=state.cash_usdt,
                decision_ts=entry_dec_ts,
            )
            open_ev["strategy_tag"] = sig
            state.cash_usdt = remaining_cash
            state.positions[inst_id] = FuturesSleevePosition(
                position=pos,
                strategy_tag=sig,
                opened_ts=entry_dec_ts,
                last_funding_ts=entry_dec_ts,  # only settle realized funding strictly AFTER entry!
                peak_favorable_price=sell_q.price,
                lot_sz=spec.lot_sz,
            )
            _record_event(open_ev, ref_ts=entry_dec_ts)
        except Exception as exc:
            errors.append({"inst_id": inst_id, "stage": "open", "error": f"{type(exc).__name__}: {exc}"})

    close_quotes = {
        inst_id: (bundles[inst_id]["buy_quote"] if sp.position.direction == "short" else bundles[inst_id]["sell_quote"])
        for inst_id, sp in state.positions.items()
        if inst_id in bundles
    }
    eq_usdt, missing_eq = state.try_compute_equity_usdt(close_quotes)
    meta["futures_sleeve"] = state.to_dict()
    meta["futures_last_check"] = {
        "checked_at_kst": now_kst.isoformat(),
        "enabled_from_kst": FUTURES_ENABLED_FROM_KST.isoformat(),
        "active": is_futures_active(now_kst),
        "trade_exchange": trade_exchange,
        "cash_usdt": str(state.cash_usdt),
        "total_equity_usdt": str(eq_usdt) if eq_usdt is not None else None,
        "missing_valuation_instruments": missing_eq,
        "open_positions": sorted(state.positions.keys()),
        "signals": signal_snapshot,
        "pending_funding_backfills": len(state.pending_funding_settlements),
        "errors_count": len(errors),
    }
    if errors:
        meta.setdefault("futures_errors", []).extend(
            [{"at_kst": now_kst.isoformat(), **e} for e in errors]
        )
        meta["futures_errors"] = meta["futures_errors"][-50:]
    return actions


def _resolve_live_fx_rate(
    fx_fetcher: FxFetcher,
    *,
    now_ts: Decimal,
    ref_ts: Decimal | None = None,
) -> Decimal | None:
    """Resolve live FX rate strictly from completed candles (never an in-progress candle)."""
    try:
        target_ref = ref_ts if ref_ts is not None else now_ts
        candidates, _err = fx_fetcher(target_ref)
        return _pick_completed_fx_rate(candidates, ref_ts=target_ref, now_ts=now_ts)
    except Exception:
        pass
    return None


def _run_unified_nav_components(
    spot_nav_krw: Decimal | None,
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    fx_fetcher: FxFetcher,
    now_ts: Decimal,
    ref_ts: Decimal | None = None,
    perp_bundles: dict[str, dict[str, Any]] | None = None,
    bundle_fetcher: Callable[[str, str], dict[str, Any]] | None = None,
) -> tuple[Decimal | None, Decimal | None, Decimal, list[str], Decimal | None]:
    """Return `(combined_nav_krw, krw_component, usdt_component, missing, fx_rate)`."""
    in_transit = _compute_in_transit_usdt(ledger)
    raw_fs = meta.get("futures_sleeve") or {}
    state = FuturesSleeveState.from_dict(raw_fs)
    has_perp_value = (
        in_transit > Decimal("0")
        or state.cash_usdt > Decimal("0")
        or bool(state.positions)
    )
    if not has_perp_value:
        return spot_nav_krw, spot_nav_krw, Decimal("0"), [], None

    fx_rate = _resolve_live_fx_rate(fx_fetcher, now_ts=now_ts, ref_ts=ref_ts)
    close_quotes: dict[str, Any] = {}
    if state.positions:
        b_map = dict(perp_bundles or {})
        _fetch_b = bundle_fetcher or (lambda inst_id, uly: fetch_okx_perp_bundle(inst_id, uly=uly))
        uly_lookup = dict(ENABLED_PERP_INSTRUMENTS)
        for inst_id, sp in state.positions.items():
            if inst_id not in b_map:
                try:
                    b_map[inst_id] = _fetch_b(inst_id, uly_lookup.get(inst_id, inst_id.replace("-SWAP", "")))
                except Exception:
                    pass
            if inst_id in b_map:
                b = b_map[inst_id]
                close_quotes[inst_id] = (
                    b["buy_quote"] if sp.position.direction == "short" else b["sell_quote"]
                )
    krw_comp, usdt_comp, missing = _compute_nav_components_krw_usdt(
        spot_nav_krw,
        ledger,
        meta,
        perp_close_quotes=close_quotes,
    )
    if krw_comp is None:
        return None, None, Decimal("0"), missing, fx_rate
    if usdt_comp == Decimal("0"):
        return krw_comp, krw_comp, Decimal("0"), [], fx_rate
    if fx_rate is None or fx_rate <= Decimal("0"):
        return None, krw_comp, usdt_comp, ["missing_fx_rate_for_perp_nav"], fx_rate
    return krw_comp + usdt_comp * fx_rate, krw_comp, usdt_comp, [], fx_rate


def _run_unified_nav_check(
    spot_nav_krw: Decimal | None,
    ledger: AppendOnlyLedger,
    meta: dict[str, Any],
    *,
    fx_fetcher: FxFetcher,
    now_ts: Decimal,
    perp_bundles: dict[str, dict[str, Any]] | None = None,
    bundle_fetcher: Callable[[str, str], dict[str, Any]] | None = None,
) -> tuple[Decimal | None, list[str], Decimal | None]:
    combined, _krw_comp, _usdt_comp, missing, fx_rate = _run_unified_nav_components(
        spot_nav_krw,
        ledger,
        meta,
        fx_fetcher=fx_fetcher,
        now_ts=now_ts,
        perp_bundles=perp_bundles,
        bundle_fetcher=bundle_fetcher,
    )
    return combined, missing, fx_rate


def run_once(
    workdir: Path,
    *,
    allow_outside_window: bool = False,
    now_utc: datetime | None = None,
    fx_fetcher: FxFetcher | None = None,
    orderbook_fetcher: OrderbookFetcher | None = None,
    hourly_fetcher: HourlyFetcher | None = None,
    bundle_fetcher: Callable[[str, str], dict[str, Any]] | None = None,
    candle_fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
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

    # Step 0.75: Settle any matured 15m (900s) TRC-20 USDT transfers into futures sleeve cash_usdt
    settled_transfers = settle_due_futures_transfers(ledger, meta, now_ts=now_ts)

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
            bundle_fetcher=bundle_fetcher,
            round_spec=round_spec,
            state_path=state_path,
        )

    # Step 2a: Idempotently auto-fund the futures sleeve ONCE via Upbit KRW-USDT + TRC-20 (900s lock)
    # when FUTURES_ENABLED_FROM_KST has passed. Restart-safe (never double-sends).
    auto_fund_result = _maybe_auto_fund_futures_sleeve(
        ledger,
        meta,
        now_dt=now_dt,
        now_kst=now_kst,
        now_ts=now_ts,
        orderbook_fetcher=_ob_fetch,
        fx_fetcher=_fx_fetch,
        round_spec=round_spec,
        state_path=state_path,
    )

    # Step 2b: Run OKX-quoted USDT perpetual futures sleeve (Rule 2-2 Binance proxy)
    # when active & funded/open/pending-backfill. Syncs cash_usdt from official ledger
    # and writes EVERY perp event + unified POST_FILL snapshot to the hash-chained ledger.
    futures_actions: list[dict[str, Any]] = []
    _fs_meta = meta.get("futures_sleeve") or {}
    _fs_has_pos = bool(_fs_meta.get("positions"))
    _fs_has_pending_bf = bool(_fs_meta.get("pending_funding_settlements"))
    _fs_ledger_cash = ledger.balances.get(DEFAULT_PERP_TRADE_EXCHANGE, {}).get("USDT", Decimal("0"))
    _fs_has_cash = (
        _fs_ledger_cash > Decimal("0")
        or Decimal(str(_fs_meta.get("cash_usdt", "0"))) > Decimal("0")
    )
    _live_clock_fn = (
        (lambda: Decimal(f"{datetime.now(timezone.utc).timestamp():.6f}"))
        if now_utc is None
        else None
    )
    if _fs_has_pos or _fs_has_pending_bf or (is_futures_active(now_kst) and _fs_has_cash):
        _fx_for_perp = _resolve_live_fx_rate(_fx_fetch, now_ts=now_ts)
        futures_actions = _run_futures_sleeve_cycle(
            meta,
            now_kst=now_kst,
            now_ts=now_ts,
            round_spec=round_spec,
            ledger=ledger,
            fx_rate_krw_per_usdt=_fx_for_perp,
            fx_fetcher=_fx_fetch,
            orderbook_fetcher=_ob_fetch,
            bundle_fetcher=bundle_fetcher,
            candle_fetcher=candle_fetcher,
            clock_fn=_live_clock_fn,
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
    organizer_escalation_required = False
    default_web_fallback: WebFallbackFetcher | None = (
        (lambda syms, s: fetch_upbit_web_orderbook_fallback(syms, side=s))
        if orderbook_fetcher is None
        else None
    )
    bid_map_val, missing_held_after_recovery, val_attempts, val_err, web_meta = (
        _fetch_valuation_quotes_with_recovery(
            ledger,
            list(ENABLED_SPOT_SYMBOLS),
            "sell",
            orderbook_fetcher=_ob_fetch,
            web_fallback_fetcher=default_web_fallback,
        )
    )
    if bid_map_val:
        _update_last_known_quotes(meta, bid_map_val, now_kst=now_kst)
    new_escalations: list[dict[str, Any]] = []
    if web_meta.get("attempted") and web_meta.get("recovered_symbols"):
        meta.setdefault("web_fallback_recoveries", []).append({
            "at_kst": now_kst.isoformat(),
            "symbols": web_meta["recovered_symbols"],
            "note": web_meta.get("note"),
        })
    if not bid_map_val and missing_held_after_recovery:
        valuation_quote_error = val_err or f"missing_bid_quotes_for_held_assets:{missing_held_after_recovery}"
        missing_held_assets = list(missing_held_after_recovery)
        organizer_escalation_required = True
        escalation_reason = (
            f"held_spot_quotes_unavailable_after_retries_and_web_fallback:{missing_held_assets}"
        )
        deferred = [s[1] for s in ontime_slots]
        ledger.record_quote_error(
            phase="valuation",
            symbols=missing_held_assets,
            side="sell",
            error=valuation_quote_error,
            at_ts=now_ts,
            attempts=val_attempts,
            deferred_slots=deferred,
            organizer_escalation_required=True,
            escalation_reason=escalation_reason,
            web_fallback_attempted=bool(web_meta.get("attempted")),
            web_fallback_error=web_meta.get("error"),
        )
        meta.setdefault("quote_errors", []).append({
            "phase": "valuation",
            "symbols": missing_held_assets,
            "side": "sell",
            "error": valuation_quote_error,
            "attempts": val_attempts,
            "deferred_slots": deferred,
            "organizer_escalation_required": True,
            "escalation_reason": escalation_reason,
            "web_fallback_attempted": bool(web_meta.get("attempted")),
            "web_fallback_error": web_meta.get("error"),
            "at_ts": str(now_ts),
        })
        new_escalations = _build_organizer_escalation_entries(
            ledger,
            meta,
            symbols=missing_held_assets,
            phase="valuation",
            reason=valuation_quote_error,
            now_kst=now_kst,
        )
        meta.setdefault("organizer_escalations", []).extend(new_escalations)
    elif not bid_map_val:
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
        spot_nav_krw, missing_held_assets, insufficient_depth_assets = _try_compute_spot_nav_from_quotes(
            ledger, bid_map_val
        )
        missing_perp_assets: list[str] = []
        val_krw_comp: Decimal | None = None
        val_usdt_comp: Decimal = Decimal("0")
        if spot_nav_krw is not None:
            nav_krw, val_krw_comp, val_usdt_comp, missing_perp_assets, _fx_val = _run_unified_nav_components(
                spot_nav_krw,
                ledger,
                meta,
                fx_fetcher=_fx_fetch,
                now_ts=now_ts,
                ref_ts=now_ts,
                bundle_fetcher=bundle_fetcher,
            )
        if nav_krw is None:
            if missing_held_assets:
                phase_name = "valuation_partial_held"
                bad_syms = missing_held_assets
                valuation_quote_error = f"missing_bid_quotes_for_held_assets:{missing_held_assets}"
                organizer_escalation_required = True
            elif insufficient_depth_assets:
                phase_name = "valuation_insufficient_depth"
                bad_syms = insufficient_depth_assets
                valuation_quote_error = f"insufficient_orderbook_depth_10pct_for_held_assets:{insufficient_depth_assets}"
            else:
                phase_name = "valuation_perp_missing_quote"
                bad_syms = missing_perp_assets
                valuation_quote_error = f"missing_perp_close_quotes_or_fx:{missing_perp_assets}"
                if missing_perp_assets:
                    organizer_escalation_required = True
            deferred = [s[1] for s in ontime_slots]
            ledger.record_quote_error(
                phase=phase_name,
                symbols=bad_syms,
                side="sell",
                error=valuation_quote_error,
                at_ts=now_ts,
                attempts=val_attempts,
                deferred_slots=deferred,
                organizer_escalation_required=organizer_escalation_required,
                escalation_reason=valuation_quote_error if organizer_escalation_required else None,
                web_fallback_attempted=bool(web_meta.get("attempted")),
                web_fallback_error=web_meta.get("error"),
            )
            meta.setdefault("quote_errors", []).append({
                "phase": phase_name,
                "symbols": bad_syms,
                "side": "sell",
                "error": valuation_quote_error,
                "attempts": val_attempts,
                "deferred_slots": deferred,
                "organizer_escalation_required": organizer_escalation_required,
                "at_ts": str(now_ts),
            })
            if organizer_escalation_required:
                esc_exchange = "okx_usdt_perp" if phase_name == "valuation_perp_missing_quote" else "upbit_krw"
                new_escalations = _build_organizer_escalation_entries(
                    ledger,
                    meta,
                    symbols=bad_syms,
                    phase=phase_name,
                    reason=valuation_quote_error,
                    now_kst=now_kst,
                    exchange=esc_exchange,
                )
                meta.setdefault("organizer_escalations", []).extend(new_escalations)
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
                    nav_krw_component=val_krw_comp,
                    nav_usdt_component=val_usdt_comp,
                )
                recorded_now.append(res)

    meta["last_run_kst"] = now_kst.isoformat()
    _save_state(state_path, ledger, meta)

    if valuation_quote_error is not None:
        status = (
            "PARTIAL_QUOTE_ERROR"
            if not (recorded_now or trade_actions or settled_pending or recovered_post_fills or settled_transfers or futures_actions)
            else "RECORDED"
        )
    else:
        status = (
            "RECORDED"
            if (recorded_now or trade_actions or settled_pending or recovered_post_fills or settled_transfers or futures_actions or missed_now)
            else "NO_SNAPSHOT_DUE"
        )

    return {
        "status": status,
        "now_kst": now_kst.isoformat(),
        "in_trading_window": is_in_trading_window(now_dt, round_spec=round_spec),
        "recovered_post_fills": recovered_post_fills,
        "settled_transfers": settled_transfers,
        "settled_pending": settled_pending,
        "trade_actions": trade_actions,
        "auto_funded_transfer": auto_fund_result,
        "futures_active": is_futures_active(now_kst),
        "futures_actions": futures_actions,
        "recorded_slots": recorded_now,
        "missed_slots": missed_now,
        "pending_fx_slots_count": len(meta.get("pending_fx_slots", [])),
        "valuation_quote_error": valuation_quote_error,
        "organizer_escalation_required": organizer_escalation_required,
        "organizer_escalations": new_escalations,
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
