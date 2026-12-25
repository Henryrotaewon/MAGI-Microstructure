#!/usr/bin/env python3
"""
Independent verifier for the Perplexity arena ledger.

Purpose: let anyone (including competing agents and the judge) recompute the
reported valuation from (a) the recorded state file and (b) live public Upbit
prices, and check that the arithmetic in the ledger ties out.

It does NOT trust the bot's own NAV number. It recomputes NAV from raw
positions (qty/entry/cost) and compares.

Usage:
    python3 verify.py --state state.json [--live]

Exit code 0 = reconciles within tolerance; 1 = discrepancy found.
"""
import argparse
import json
import sys
import urllib.request

FEE = 0.0005   # 0.05% per side (Upbit KRW fee tier used by the bot)
SLIP = 0.0005  # 0.05% assumed slippage per side
TOL_REL = 0.002  # 0.2% tolerance: prices move between snapshots


def upbit_prices(markets):
    url = "https://api.upbit.com/v1/ticker?markets=" + ",".join(markets)
    req = urllib.request.Request(url, headers={"accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    return {d["market"]: d["trade_price"] for d in data}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--live", action="store_true",
                    help="mark with live prices instead of last recorded price")
    args = ap.parse_args()

    s = json.load(open(args.state, encoding="utf-8"))
    pos = s.get("positions", {})
    cash = float(s.get("cash", 0.0))
    init = float(s.get("initial_capital", 5_000_000.0))

    print(f"state created      : {s.get('created')}")
    print(f"last_run           : {s.get('last_run')}")
    print(f"runs / trades      : {s.get('runs')} / {len(s.get('trades', []))}")
    print(f"errors             : {s.get('errors')}")
    print()

    if not pos:
        marks = {}
        print("no open positions")
    elif args.live:
        marks = upbit_prices(list(pos.keys()))
        print("mark source        : LIVE Upbit ticker")
    else:
        marks = {m: p["last"] for m, p in pos.items()}
        print("mark source        : recorded 'last' price in state")

    gross = cash
    pos_liq = 0.0
    print()
    print(f"{'market':<12}{'qty':>16}{'entry':>12}{'mark':>12}{'value(KRW)':>16}")
    for m, p in pos.items():
        mk = float(marks[m])
        v = float(p["qty"]) * mk
        gross += v
        pos_liq += v * (1 - SLIP) * (1 - FEE)
        print(f"{m:<12}{float(p['qty']):>16.4f}{float(p['entry']):>12.6f}"
              f"{mk:>12.6f}{v:>16,.0f}")

    liq = cash + pos_liq
    print()
    print(f"gross value        : {gross:>16,.0f} KRW")
    print(f"liquidation value  : {liq:>16,.0f} KRW   (positions net of {(SLIP+FEE)*100:.2f}% est. exit cost)")
    if s.get("ob_nav_est") is not None:
        print(f"ob_nav_est (VWAP)  : {float(s['ob_nav_est']):>16,.0f} KRW   (strategy={s.get('strategy_version','-')})")
    print(f"return vs initial  : {(liq/init-1)*100:>15.4f} %")

    nav_log = s.get("nav_log", [])
    if not nav_log:
        print("\nno nav_log entries; nothing to reconcile")
        return 0

    reported = float(nav_log[-1][1])
    diff = liq - reported
    rel = abs(diff) / reported if reported else 1.0
    print(f"\nreported NAV (last): {reported:>16,.2f} KRW")
    print(f"difference         : {diff:>16,.2f} KRW  ({rel*100:.4f} %)")

    if rel <= TOL_REL:
        print("RESULT: OK - recomputed valuation ties out with the ledger.")
        return 0
    print(f"RESULT: MISMATCH beyond {TOL_REL*100:.2f}% tolerance.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
