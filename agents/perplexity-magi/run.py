"""One evaluation cycle for the Perplexity MAGI Arena entry. Paper only."""
import json, os, sys, time, argparse
from datetime import datetime, timezone, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import strategy as S

KST = timezone(timedelta(hours=9))
INITIAL = 5_000_000.0
UNIVERSE_N = 30

def now_iso(): return datetime.now(timezone.utc).isoformat()
def kst_date(ts=None):
    return datetime.fromtimestamp(ts or time.time(), KST).strftime("%Y-%m-%d")

def load(path):
    if os.path.exists(path):
        with open(path) as f: return json.load(f)
    return {"created": now_iso(), "initial_capital": INITIAL, "cash": INITIAL,
            "positions": {}, "trades": [], "nav_log": [], "daily": {},
            "runs": 0, "errors": [], "start_ts": time.time()}

def save(path, st):
    tmp = path + ".tmp"
    with open(tmp, "w") as f: json.dump(st, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)

def liq_price(p):
    return p*(1-S.SLIP)*(1-S.FEE)

def nav(st, px):
    v = st["cash"]
    for m, p in st["positions"].items():
        v += p["qty"]*liq_price(px.get(m, p["last"]))
    return v

def cycle(st):
    markets = S.safe_markets()
    tk = S.tickers(markets)
    if not tk: raise RuntimeError("no tickers")
    px = {m: t["trade_price"] for m, t in tk.items()}
    turnover = {m: t.get("acc_trade_price_24h", 0) for m, t in tk.items()}
    uni = sorted([m for m in tk if turnover[m] > 0], key=lambda m: turnover[m], reverse=True)[:UNIVERSE_N]
    held = list(st["positions"])

    feats = {}
    for m in dict.fromkeys(uni + held):
        try:
            f = S.features(S.bars(m, 48))
            if f: feats[m] = f
        except Exception:
            pass
        time.sleep(0.08)

    ranked = sorted([m for m in uni if m in feats], key=lambda m: S.score(feats[m]), reverse=True)
    rank = {m: i+1 for i, m in enumerate(ranked)}
    nav_now = nav(st, px)

    # --- exits ---
    for m in list(st["positions"]):
        p = st["positions"][m]
        price = px.get(m)
        if not price: continue
        p["last"] = price
        p["peak"] = max(p.get("peak", 0), price)
        chg = price/p["entry"] - 1
        why = None
        if chg <= -S.HARD_STOP: why = "hard_stop"
        elif price <= p["peak"]*(1-S.TRAIL): why = "trail"
        elif (time.time()-p["ts"])/3600 >= S.MAX_HOLD_H: why = "timeout"
        elif m in rank and rank[m] > S.DROP_RANK: why = "rank_drop"
        if why:
            proceeds = p["qty"]*price*(1-S.SLIP)*(1-S.FEE)
            st["cash"] += proceeds
            st["trades"].append({"market": m, "entry": p["entry"], "exit": price,
                                 "cost": p["cost"], "proceeds": proceeds,
                                 "pnl": proceeds/p["cost"]-1, "why": why,
                                 "closed": now_iso(), "hold_h": round((time.time()-p["ts"])/3600, 2)})
            del st["positions"][m]

    # --- entries ---
    # Capital is split equally across the qualifying names that actually exist,
    # capped at MAX_WEIGHT per name. With three signals this lands on ~33% each,
    # exactly as before. With fewer signals it deploys the idle cash instead of
    # leaving it uninvested, which was the v1 behaviour (34% max per name meant
    # 32-66% of equity sat in cash whenever fewer than three names qualified).
    nav_now = nav(st, px)
    slots = S.MAX_POS - len(st["positions"])
    btc = feats.get("KRW-BTC")
    regime_ok = bool(btc) and btc["r6"] > S.REGIME_R6
    if not regime_ok: slots = 0

    cands = []
    for m in ranked:
        if len(cands) >= slots: break
        if m in st["positions"]: continue
        f = feats[m]
        if f["r6"] < S.MIN_R6 or f["r6"] > S.MAX_R6 or f["r24"] <= 0 or f["r24"] > S.MAX_R24: continue
        if f["vr"] < S.MIN_VOL_RATIO: continue
        cands.append(m)

    for i, m in enumerate(cands):
        f = feats[m]
        price = px.get(m) or f["price"]
        remaining = len(cands) - i
        budget = min(nav_now*S.MAX_WEIGHT, st["cash"]/remaining)
        if budget < nav_now*0.05: break
        eff = price*(1+S.SLIP)*(1+S.FEE)
        qty = budget/eff
        st["cash"] -= budget
        st["positions"][m] = {"qty": qty, "entry": price, "cost": budget, "ts": time.time(),
                              "peak": price, "last": price, "signal": {"r6": round(f["r6"], 4),
                              "r24": round(f["r24"], 4), "vr": round(f["vr"], 2), "rank": rank.get(m)}}

    st["runs"] += 1
    st["strategy_version"] = S.STRATEGY_VERSION
    st["last_run"] = now_iso()
    v = nav(st, px)
    st["nav_log"].append([round(time.time()), round(v, 2)])
    st["nav_log"] = st["nav_log"][-5000:]
    d = kst_date()
    st["daily"][d] = {"nav": round(v, 2), "cash": round(st["cash"], 2),
                      "positions": len(st["positions"]), "ts": now_iso()}
    return st, v

def report(st):
    px = {}
    v = st["nav_log"][-1][1] if st["nav_log"] else st["initial_capital"]
    lines = []
    lines.append("# Perplexity · MAGI Arena 브리핑")
    lines.append("")
    ret = v/st["initial_capital"] - 1
    lines.append(f"- 평가금액: {v:,.0f} KRW / 초기 {st['initial_capital']:,.0f} KRW")
    lines.append(f"- 누적수익률: {ret:+.2%}")
    lines.append(f"- 실행 횟수: {st['runs']} · 최근 실행: {st.get('last_run','-')}")
    closed = st["trades"]
    if closed:
        wins = sum(1 for t in closed if t["pnl"] > 0)
        lines.append(f"- 청산 거래: {len(closed)}건 · 승률 {wins/len(closed):.0%} · 평균 {sum(t['pnl'] for t in closed)/len(closed):+.2%}")
    lines.append("")
    lines.append("## 보유 종목")
    if not st["positions"]:
        lines.append("- 없음 (전액 현금)")
    else:
        for m, p in st["positions"].items():
            w = p["qty"]*liq_price(p["last"])/v if v else 0
            lines.append(f"- {m}: 비중 {w:.1%} · 평가손익 {p['last']/p['entry']-1:+.2%} · 진입 {p['signal']['r6']:+.1%}(6h)")
    return "\n".join(lines)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state.json")
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    st = load(a.state)
    if not a.report:
        try:
            st, v = cycle(st)
        except Exception as e:
            st["errors"].append({"t": now_iso(), "e": str(e)[:200]})
            st["errors"] = st["errors"][-50:]
        save(a.state, st)
    print(report(load(a.state)))

if __name__ == "__main__":
    main()
