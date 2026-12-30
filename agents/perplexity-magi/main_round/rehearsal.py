#!/usr/bin/env python3
"""Non-scoring live-quote rehearsal for Perplexity MAGI main round.

Verifies end-to-end execution using real public Upbit orderbook and KRW-USDT 1m FX
candles (no real orders, no API keys, does NOT touch arena-state-perplexity or
Main Round 1 scoring ledgers).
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
from .rules import (
    INITIAL_CAPITAL_KRW,
    KST,
    MAX_ORDERBOOK_LEVEL_USAGE,
    RULE_VERSION,
    floor_to_step,
    round_krw,
)

DEFAULT_SYMBOL = "KRW-BTC"
DEFAULT_BASE = "BTC"
DEFAULT_QTY_STEP = Decimal("0.00000001")
DEFAULT_TARGET_BUY_KRW = Decimal("10000")


def _now_d() -> Decimal:
    return Decimal(f"{time.time():.6f}")


def _iso_kst(ts: Decimal) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).astimezone(KST).isoformat()


def run_rehearsal(
    *,
    symbol: str = DEFAULT_SYMBOL,
    base_asset: str = DEFAULT_BASE,
    target_buy_krw: Decimal = DEFAULT_TARGET_BUY_KRW,
    wait_refresh_s: float = 2.0,
) -> dict[str, Any]:
    ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
    ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)

    start_ref = _now_d()
    start_fx_candles, start_outage = fetch_fx_candidates_with_failover(ref_ts=start_ref)
    start_snap = ledger.record_valuation_fx_event(
        kind="START",
        ref_ts=start_ref,
        now_ts=_now_d(),
        candidates=start_fx_candles,
        nav_krw_fn=lambda _fx: ledger.balances["upbit_krw"].get("KRW", Decimal("0")),
    )

    # 1. Buy leg: signal -> fresh orderbook received after signal -> cap at 10% level
    buy_signal_ts = _now_d()
    buy_quotes = fetch_upbit_orderbook([symbol], side="buy")
    if not buy_quotes:
        raise RuntimeError(f"no Upbit ask quote returned for {symbol}")
    buy_q = buy_quotes[0]
    buy_decision_ts = _now_d()

    desired_qty = floor_to_step(target_buy_krw / buy_q.price, DEFAULT_QTY_STEP)
    max_cap_qty = floor_to_step(buy_q.available_qty * MAX_ORDERBOOK_LEVEL_USAGE, DEFAULT_QTY_STEP)
    qty = min(desired_qty, max_cap_qty)
    if qty <= Decimal("0"):
        raise RuntimeError("computed rehearsal buy qty is zero")

    buy_fill = ledger.execute_spot_trade(
        quote=buy_q,
        qty=qty,
        signal_ts=buy_signal_ts,
        decision_ts=buy_decision_ts,
        base_asset=base_asset,
    )

    # Value post-buy inventory using real bid quote
    post_buy_ref = _now_d()
    post_buy_bid = fetch_upbit_orderbook([symbol], side="sell")[0]
    post_buy_nav = (
        ledger.balances["upbit_krw"].get("KRW", Decimal("0"))
        + ledger.balances["upbit_krw"].get(base_asset, Decimal("0")) * post_buy_bid.price
    )
    post_buy_fx, _ = fetch_fx_candidates_with_failover(ref_ts=post_buy_ref)
    post_buy_snap = ledger.record_valuation_fx_event(
        kind="POST_FILL",
        ref_ts=post_buy_ref,
        now_ts=_now_d(),
        candidates=post_buy_fx,
        nav_krw_fn=lambda _fx: post_buy_nav,
    )

    # Wait briefly for refreshed orderbook snapshot before sell leg
    time.sleep(wait_refresh_s)

    # 2. Sell leg: close entire rehearsal position back to KRW
    sell_signal_ts = _now_d()
    sell_quotes = fetch_upbit_orderbook([symbol], side="sell")
    if not sell_quotes:
        raise RuntimeError(f"no Upbit bid quote returned for {symbol}")
    sell_q = sell_quotes[0]
    if sell_q.book_version == buy_q.book_version:
        # Ensure we respect no-reuse-before-refresh rule
        time.sleep(1.5)
        sell_q = fetch_upbit_orderbook([symbol], side="sell")[0]
    sell_decision_ts = _now_d()

    sell_qty = ledger.balances["upbit_krw"].get(base_asset, Decimal("0"))
    sell_fill = ledger.execute_spot_trade(
        quote=sell_q,
        qty=sell_qty,
        signal_ts=sell_signal_ts,
        decision_ts=sell_decision_ts,
        base_asset=base_asset,
    )

    post_sell_ref = _now_d()
    post_sell_nav = ledger.balances["upbit_krw"].get("KRW", Decimal("0"))
    post_sell_fx, _ = fetch_fx_candidates_with_failover(ref_ts=post_sell_ref)
    post_sell_snap = ledger.record_valuation_fx_event(
        kind="POST_FILL",
        ref_ts=post_sell_ref,
        now_ts=_now_d(),
        candidates=post_sell_fx,
        nav_krw_fn=lambda _fx: post_sell_nav,
    )

    # 3. Closing snapshot
    end_ref = _now_d()
    end_fx, end_outage = fetch_fx_candidates_with_failover(ref_ts=end_ref)
    end_snap = ledger.record_valuation_fx_event(
        kind="ROUND_END_0900",
        ref_ts=end_ref,
        now_ts=_now_d(),
        candidates=end_fx,
        nav_krw_fn=lambda _fx: ledger.balances["upbit_krw"].get("KRW", Decimal("0")),
    )

    snapshots = [ev for ev in ledger.events if ev["type"] == "SNAPSHOT"]
    mdd = compute_ranking_mdd(snapshots)
    chain_check = verify_ledger_hash_chain(ledger.events)

    final_cash = ledger.balances["upbit_krw"].get("KRW", Decimal("0"))
    final_base = ledger.balances["upbit_krw"].get(base_asset, Decimal("0"))
    pnl_krw = final_cash - INITIAL_CAPITAL_KRW

    return {
        "mode": "NON_SCORING_LIVE_QUOTE_REHEARSAL",
        "scoring": False,
        "real_orders": False,
        "rule_version": RULE_VERSION,
        "executed_at_kst": _iso_kst(start_ref),
        "finished_at_kst": _iso_kst(end_ref),
        "symbol": symbol,
        "outage_failover_used": bool(start_outage or end_outage),
        "start_fx_status": start_snap["fx_status"],
        "start_fx_role": start_snap.get("fx_candle_role"),
        "start_fx_rate": (start_snap.get("fx_candle") or {}).get("close_krw_per_usdt"),
        "end_fx_status": end_snap["fx_status"],
        "end_fx_role": end_snap.get("fx_candle_role"),
        "end_fx_rate": (end_snap.get("fx_candle") or {}).get("close_krw_per_usdt"),
        "buy_fill": {
            "price": buy_fill["price"],
            "qty": buy_fill["qty"],
            "gross": buy_fill["gross"],
            "fee": buy_fill["fee"],
            "extra_cost": buy_fill["extra_cost"],
            "exchange_ts": buy_fill["quote"]["exchange_ts"],
            "received_ts": buy_fill["quote"]["received_ts"],
        },
        "sell_fill": {
            "price": sell_fill["price"],
            "qty": sell_fill["qty"],
            "gross": sell_fill["gross"],
            "fee": sell_fill["fee"],
            "extra_cost": sell_fill["extra_cost"],
            "exchange_ts": sell_fill["quote"]["exchange_ts"],
            "received_ts": sell_fill["quote"]["received_ts"],
        },
        "post_buy_snapshot_nav_krw": post_buy_snap["nav_krw"],
        "post_sell_snapshot_nav_krw": post_sell_snap["nav_krw"],
        "final_cash_krw": str(final_cash),
        "final_cash_krw_rounded": str(round_krw(final_cash)),
        "final_base_qty": str(final_base),
        "pnl_krw": str(pnl_krw),
        "pnl_krw_rounded": str(round_krw(pnl_krw)),
        "mdd_pct": str(mdd["max_drawdown_pct"]),
        "mdd_snapshot_count": mdd["count"],
        "hash_chain_check": chain_check,
        "events": ledger.events,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Run non-scoring live-quote rehearsal.")
    ap.add_argument("--out", default="", help="Optional path to write JSON result.")
    ap.add_argument("--symbol", default=DEFAULT_SYMBOL)
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--krw", default=str(DEFAULT_TARGET_BUY_KRW))
    ap.add_argument("--wait", type=float, default=2.0)
    args = ap.parse_args()

    result = run_rehearsal(
        symbol=args.symbol,
        base_asset=args.base,
        target_buy_krw=Decimal(args.krw),
        wait_refresh_s=args.wait,
    )
    rendered = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
        print(f"Wrote rehearsal report to {out_path}")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
