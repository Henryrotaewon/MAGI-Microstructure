#!/usr/bin/env python3
"""Scheduled Main Round 1 runner for Perplexity MAGI (Upbit KRW spot only).

Scope (explicitly enforced):
- ENABLED: Upbit KRW spot (KRW-BTC, KRW-ETH, KRW-SOL, KRW-XRP), single 5,000,000 KRW
  append-only ledger, real orderbook quotes (10% cap, <=5s age, no reuse), VIP0 0.05%
  + 0.05% extra one-way cost, and 2026-12-30 12:51 no-hold FX rule.
- EXCLUDED (until verified before 2027-01-02 18:00 KST):
  * Futures/perps (Binance, OKX, Gate BTC_USDT) - funding/MM/liquidation settlement pending
  * Cross-exchange transfers - coin-level real withdrawal fee table pending
  * Bithumb spot trading (0.25% fee) - used solely as FX failover with outage evidence
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import time
from typing import Any

from .ledger import AppendOnlyLedger, compute_ranking_mdd
from .live_feed import (
    fetch_fx_candidates_with_failover,
    fetch_upbit_orderbook,
    verify_ledger_hash_chain,
)
from .rules import INITIAL_CAPITAL_KRW, KST, ROUNDS, RULE_VERSION, round_krw

ACTIVE_ROUND = ROUNDS[0]  # Main Round 1: 2027-01-03 09:00 ~ 2027-01-10 09:00 KST
ENABLED_SPOT_SYMBOLS: tuple[str, ...] = ("KRW-BTC", "KRW-ETH", "KRW-SOL", "KRW-XRP")
EXCLUDED_SCOPE: tuple[str, ...] = (
    "binance_usdt_perp",
    "okx_usdt_perp",
    "gate_btc_usdt_perp",
    "bithumb_krw_spot",
    "cross_exchange_transfers",
)


def is_in_round_window(now_utc: datetime | None = None, round_spec=ACTIVE_ROUND) -> bool:
    """Return True iff round_spec.start_kst <= now < round_spec.end_kst."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return round_spec.start_kst <= now < round_spec.end_kst


def classify_snapshot_kind(now_kst: datetime, already_slots: set[str]) -> tuple[str | None, str | None]:
    """Determine mandatory MDD snapshot kind with tolerance for GitHub cron drift."""
    day = now_kst.strftime("%Y-%m-%d")
    if now_kst.hour == 9 and now_kst.minute < 25 and now_kst.date() == ACTIVE_ROUND.start_kst.date():
        key = f"{day}T09:00::START"
        return (None, None) if key in already_slots else ("START", key)
    if now_kst.hour == 9 and now_kst.minute < 25 and now_kst.date() == ACTIVE_ROUND.end_kst.date():
        key = f"{day}T09:00::ROUND_END_0900"
        return (None, None) if key in already_slots else ("ROUND_END_0900", key)
    if now_kst.hour == 7 and 30 <= now_kst.minute < 55:
        key = f"{day}T07:30::DAILY_0730"
        return (None, None) if key in already_slots else ("DAILY_0730", key)
    if now_kst.minute < 25:
        key = f"{day}T{now_kst.hour:02d}:00::HOURLY"
        return (None, None) if key in already_slots else ("HOURLY", key)
    return None, None


def _load_state(path: Path) -> tuple[AppendOnlyLedger, dict[str, Any]]:
    if not path.exists():
        ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
        ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
        meta = {
            "round": ACTIVE_ROUND.round_number,
            "rule_version": RULE_VERSION,
            "enabled_symbols": list(ENABLED_SPOT_SYMBOLS),
            "excluded_scope": list(EXCLUDED_SCOPE),
            "recorded_slots": [],
        }
        return ledger, meta
    data = json.loads(path.read_text(encoding="utf-8"))
    balances = {
        ex: {asset: Decimal(val) for asset, val in assets.items()}
        for ex, assets in data.get("balances", {}).items()
    }
    ledger = AppendOnlyLedger(
        initial_capital_krw=Decimal(data.get("initial_capital_krw", str(INITIAL_CAPITAL_KRW))),
        events=data.get("events", []),
        balances=balances,
    )
    return ledger, data.get("meta", {})


def _save_state(path: Path, ledger: AppendOnlyLedger, meta: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshots = [ev for ev in ledger.events if ev["type"] == "SNAPSHOT"]
    mdd = compute_ranking_mdd(snapshots)
    chain = verify_ledger_hash_chain(ledger.events)
    doc = {
        "initial_capital_krw": str(ledger.initial_capital_krw),
        "balances": ledger._snapshot_balances(),
        "meta": meta,
        "mdd_pct": str(mdd["max_drawdown_pct"]),
        "mdd_snapshot_count": mdd["count"],
        "hash_chain_check": chain,
        "events": ledger.events,
    }
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def run_once(workdir: Path, *, allow_outside_window: bool = False) -> dict[str, Any]:
    now_utc = datetime.now(timezone.utc)
    now_kst = now_utc.astimezone(KST)
    in_window = is_in_round_window(now_utc)
    if not in_window and not allow_outside_window:
        return {
            "status": "WAITING_FOR_WINDOW",
            "now_kst": now_kst.isoformat(),
            "round_start_kst": ACTIVE_ROUND.start_kst.isoformat(),
            "round_end_kst": ACTIVE_ROUND.end_kst.isoformat(),
        }

    state_path = workdir / "round1_ledger.json"
    ledger, meta = _load_state(state_path)
    recorded_slots = set(meta.get("recorded_slots", []))

    kind, slot_key = classify_snapshot_kind(now_kst, recorded_slots)
    if allow_outside_window and kind is None:
        kind = "HOURLY"
        slot_key = f"{now_kst.strftime('%Y-%m-%dT%H:%M')}::HOURLY"

    ref_ts = Decimal(f"{time.time():.6f}")
    fx_candles, outage = fetch_fx_candidates_with_failover(ref_ts=ref_ts)

    # Liquidatable spot NAV (bid quotes for any held spot inventory)
    bid_quotes = {
        q.symbol: q.price
        for q in fetch_upbit_orderbook(list(ENABLED_SPOT_SYMBOLS), side="sell")
    }
    nav_krw = ledger.balances.get("upbit_krw", {}).get("KRW", Decimal("0"))
    for sym in ENABLED_SPOT_SYMBOLS:
        base = sym.split("-", 1)[1]
        qty = ledger.balances.get("upbit_krw", {}).get(base, Decimal("0"))
        if qty > 0 and sym in bid_quotes:
            nav_krw += qty * bid_quotes[sym]

    snap_event = None
    if kind is not None and slot_key is not None:
        snap_event = ledger.record_valuation_fx_event(
            kind=kind,
            ref_ts=ref_ts,
            now_ts=Decimal(f"{time.time():.6f}"),
            candidates=fx_candles,
            nav_krw_fn=lambda _fx: nav_krw,
        )
        recorded_slots.add(slot_key)
        meta["recorded_slots"] = sorted(recorded_slots)

    meta["last_run_kst"] = now_kst.isoformat()
    meta["last_outage_evidence"] = outage
    _save_state(state_path, ledger, meta)

    return {
        "status": "RECORDED" if snap_event else "NO_SNAPSHOT_DUE",
        "now_kst": now_kst.isoformat(),
        "snapshot_kind": kind,
        "nav_krw_rounded": str(round_krw(nav_krw)),
        "outage_failover_used": bool(outage),
        "events_count": len(ledger.events),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Perplexity MAGI Main Round 1 scheduled runner.")
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--check-only", action="store_true", help="Only print window status and exit.")
    args = ap.parse_args()

    if args.check_only:
        now_utc = datetime.now(timezone.utc)
        now_kst = now_utc.astimezone(KST)
        print(json.dumps({
            "round": ACTIVE_ROUND.round_number,
            "rule_version": RULE_VERSION,
            "now_kst": now_kst.isoformat(),
            "start_kst": ACTIVE_ROUND.start_kst.isoformat(),
            "end_kst": ACTIVE_ROUND.end_kst.isoformat(),
            "in_window": is_in_round_window(now_utc),
            "enabled_symbols": list(ENABLED_SPOT_SYMBOLS),
            "excluded_scope": list(EXCLUDED_SCOPE),
        }, indent=2, ensure_ascii=False))
        return

    res = run_once(Path(args.workdir))
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
