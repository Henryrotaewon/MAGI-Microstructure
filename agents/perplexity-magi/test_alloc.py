"""Allocation test for the v2 entry logic. Runs the real run.cycle() with fake market data."""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import strategy as S
import run as R

PRICES = {"KRW-BTC": 100000.0, "KRW-A": 1000.0, "KRW-B": 2000.0, "KRW-C": 3000.0}
# r6 within [0.03, 0.20], r24 in (0, 0.50], vr >= 1.5  => qualifies
QUAL = {"r6": 0.08, "r24": 0.20, "vr": 4.0}
BTC = {"r6": 0.01, "r24": 0.05, "vr": 1.0}


def make_fakes(n_qual):
    markets = list(PRICES)
    sig = {"KRW-BTC": BTC}
    for i, m in enumerate(["KRW-A", "KRW-B", "KRW-C"]):
        sig[m] = dict(QUAL) if i < n_qual else {"r6": 0.001, "r24": -0.01, "vr": 1.0}

    S.safe_markets = lambda: markets
    S.tickers = lambda ms: {m: {"trade_price": PRICES[m], "acc_trade_price_24h": 1e12}
                            for m in ms}
    S.bars = lambda m, n: [{"trade_price": PRICES[m]}] * n
    S.features = lambda bars: dict(sig[bars_market], price=PRICES[bars_market])
    S.score = lambda f: f["r24"]
    # features() needs to know which market it was called for; track it
    global bars_market


def patch(n_qual):
    markets = list(PRICES)
    sig = {"KRW-BTC": BTC}
    for i, m in enumerate(["KRW-A", "KRW-B", "KRW-C"]):
        sig[m] = dict(QUAL) if i < n_qual else {"r6": 0.001, "r24": -0.01, "vr": 1.0}
    cur = {}

    def bars(m, n):
        cur["m"] = m
        return [{"trade_price": PRICES[m]}] * n

    def features(bs, use_closed=True):
        m = cur["m"]
        d = dict(sig[m])
        d["price"] = PRICES[m]
        d["ts"] = "2026-12-25T08:00:00"
        return d

    S.safe_markets = lambda: markets
    S.tickers = lambda ms: {m: {"trade_price": PRICES[m], "acc_trade_price_24h": 1e12}
                            for m in ms}
    S.bars = bars
    from test_reclaim import sample
    S.bars_15m = lambda m, n=16: sample(PRICES[m])
    S.orderbooks = lambda ms: {
        m: [{"ask_price": PRICES[m] * 1.0005, "ask_size": 1e8,
             "bid_price": PRICES[m] * 0.9995, "bid_size": 1e8}]
        for m in ms
    }
    S.features = features
    S.score = lambda f: f["r24"]


def fresh_state():
    return {"created": R.now_iso(), "initial_capital": 5_000_000.0, "cash": 5_000_000.0,
            "positions": {}, "trades": [], "nav_log": [], "daily": {},
            "runs": 0, "errors": [], "start_ts": 0}


def weights(st):
    tot = sum(p["cost"] for p in st["positions"].values()) + st["cash"]
    return {m: round(p["cost"] / tot * 100, 2) for m, p in st["positions"].items()}


ok = True
for n in (1, 2, 3):
    patch(n)
    st = fresh_state()
    st, nav = R.cycle(st)
    w = weights(st)
    cash_pct = round(st["cash"] / 5_000_000 * 100, 2)
    print(f"qualifying={n}  weights={w}  cash={cash_pct}%  version={st.get('strategy_version')}")
    ok &= len(w) == n and all(v == 25 for v in w.values()) and cash_pct == 100-25*n

now = R.time.time()
st = fresh_state()
st["trades"] = [dict(why="hard_stop", market="KRW-A", closed=R.now_iso())]
R.cycle(st)
assert set(st["positions"]) == {"KRW-B","KRW-C"}
st["trades"].append(dict(why="hard_stop", market="KRW-B", closed=R.now_iso()))
assert R.risk(st, 5e6, now)[0]
assert R.risk(st, 5e6, now+10810) == (False, {"KRW-A","KRW-B"})
assert not R.risk(st, 5e6, now+43210)[1]
st = fresh_state()
assert R.risk(st, 4850000, now)[0] and R.risk(st, 5e6, now)[0]
assert not R.risk(st, 5e6, now+86400)[0]
f = dict(QUAL, ts="hour", breakout=True)
for dt in (0, 900, 3601):
    R.observe(st, {"A": f}, {"A": 110 if dt else 100}, now+dt)
assert len(st["shadow_1h"]) == 1 and round(st["shadow_1h"][0]["gross"],4) == 0.1

patch(1)
st = fresh_state()
R.cycle(st)
p = st["positions"]["KRW-A"]
p["peak"] = 1060
R.cycle(st)
assert not st["positions"] and st["trades"][-1]["why"] == "trail"
S.bars_15m = lambda *args: []
st = fresh_state()
R.cycle(st)
assert not st["positions"]
print("\nRESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
