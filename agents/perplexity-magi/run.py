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

def nav_ob(st, px, obs):
    """Conservative liquidation NAV using live bid-side orderbook VWAP."""
    v = st["cash"]
    for m, p in st["positions"].items():
        price = px.get(m, p["last"])
        notional = p["qty"] * price
        fill = S.walk_orderbook(obs.get(m), notional, side="sell") if obs else None
        if fill and fill["filled_ratio"] >= 0.99:
            v += p["qty"] * fill["vwap"] * (1 - S.FEE)
        else:
            v += p["qty"] * liq_price(price)
    return v

def high_since_entry(m, entry_ts):
    """Return max 15m candle high_price at or after entry_ts, or 0.0."""
    try:
        cs = S.bars_15m(m, 16)
    except Exception:
        return 0.0
    hi = 0.0
    for c in cs:
        try:
            dt = datetime.fromisoformat(c["candle_date_time_utc"]).replace(tzinfo=timezone.utc)
            # Never include a high that might have occurred before entry.
            if dt.timestamp() >= entry_ts:
                hi = max(hi, float(c["high_price"]))
        except Exception:
            continue
    return hi

def risk(st, value, now):
    day = kst_date(now)
    prev = max((d for d in st["daily"] if d < day), default=None)
    base = st["daily"][prev]["nav"] if prev else st["initial_capital"]
    if value <= base * 0.97 or any(kst_date(t) == day and v <= base * 0.97 for t,v in st["nav_log"]):
        st["pause_day"] = day
    stops = [t for t in st["trades"] if t["why"] == "hard_stop"]
    blocked = {t["market"] for t in stops if now - datetime.fromisoformat(t["closed"]).timestamp() < 43200}
    until = max((datetime.fromisoformat(b["closed"]).timestamp()+10800
                 for a,b in zip(st["trades"], st["trades"][1:])
                 if a["why"] == b["why"] == "hard_stop"), default=0)
    pause = st.get("pause_day") == day or now < until
    st["entry_guard"] = {"base": base, "paused": pause, "blocked": sorted(blocked)}
    return pause, blocked

def observe(st, feats, px, now):
    # Gross, matched-time observations only; never used by the execution path.
    hist = st.setdefault("shadow_1h", [])
    for row in hist:
        age = now - row["at"]
        if age >= 3600 and "gross" not in row:
            mark = px.get(row["market"])
            row["gross"] = mark/row["price"]-1 if mark and age <= 4500 else None
            row["age"] = round(age)
    seen = {(r["market"], r["bar"]) for r in hist}
    for m,f in feats.items():
        old = S.momentum(f)
        new = bool(f.get("breakout") and f["vr"] >= 1.5)
        if (old or new) and (m,f["ts"]) not in seen and px.get(m):
            hist.append(dict(at=now, market=m, price=px[m], bar=f["ts"], momentum=old, breakout=new))
    st["shadow_1h"] = hist[-1000:]

def cycle(st):
    markets = S.safe_markets()
    tk = S.tickers(markets)
    if not tk: raise RuntimeError("no tickers")
    px = {m: t["trade_price"] for m, t in tk.items()}
    turnover = {m: t.get("acc_trade_price_24h", 0) for m, t in tk.items()}
    uni = sorted([m for m in tk if turnover[m] > 0], key=lambda m: turnover[m], reverse=True)[:UNIVERSE_N]
    uni_set = set(uni)
    held = list(st["positions"])

    feats = {}
    for m in dict.fromkeys(uni + held):
        try:
            f = S.features(S.bars(m, 48), use_closed=True)
            if f: feats[m] = f
        except Exception:
            pass
        time.sleep(0.08)

    ranked = sorted([m for m in uni if m in feats], key=lambda m: S.score(feats[m]), reverse=True)
    rank = {m: i+1 for i, m in enumerate(ranked)}

    # Fetch live orderbooks for held positions + top candidate pool
    ob_targets = list(dict.fromkeys(held + ranked[:12]))
    obs = S.orderbooks(ob_targets)

    exited = set()
    # --- exits ---
    for m in list(st["positions"]):
        p = st["positions"][m]
        price = px.get(m)
        if not price: continue
        p["last"] = price
        intra_hi = high_since_entry(m, p["ts"])
        p["peak"] = max(p.get("peak", 0), price, intra_hi)
        chg = price/p["entry"] - 1
        why = None
        if chg <= -S.HARD_STOP: why = "hard_stop"
        elif price <= p["peak"]*(1-S.trail_width(p["entry"], p["peak"])): why = "trail"
        elif (time.time()-p["ts"])/3600 >= S.MAX_HOLD_H: why = "timeout"
        elif m not in uni_set: why = "universe_drop"
        elif m in rank and rank[m] > S.DROP_RANK: why = "rank_drop"
        if why:
            notional = p["qty"] * price
            fill = S.walk_orderbook(obs.get(m), notional, side="sell")
            if fill and fill["filled_ratio"] >= 0.99:
                exec_px = fill["vwap"]
                proceeds = p["qty"] * exec_px * (1 - S.FEE)
                exec_mode = "orderbook_vwap"
                impact_bps = round(fill["impact"] * 10000, 1)
                spread_pct = round(fill["spread"] * 100, 3)
            else:
                exec_px = price * (1 - S.SLIP)
                proceeds = p["qty"] * exec_px * (1 - S.FEE)
                exec_mode = "fallback_slip"
                impact_bps = round(S.SLIP * 10000, 1)
                spread_pct = None
            st["cash"] += proceeds
            st["trades"].append({
                "market": m, "entry": p["entry"], "exit": price, "exec_exit": round(exec_px, 6),
                "cost": p["cost"], "proceeds": proceeds, "pnl": proceeds/p["cost"]-1,
                "why": why, "closed": now_iso(), "hold_h": round((time.time()-p["ts"])/3600, 2),
                "exec_mode": exec_mode, "impact_bps": impact_bps, "spread_pct": spread_pct,
                "peak": p["peak"], "version": S.STRATEGY_VERSION,
            })
            exited.add(m)
            del st["positions"][m]

    # --- entries ---
    # Capital is split equally across qualifying names that pass liquidity gates,
    # capped at MAX_WEIGHT per name.
    nav_now = nav(st, px)
    slots = S.MAX_POS - len(st["positions"])
    btc = feats.get("KRW-BTC")
    regime_ok = bool(btc) and btc["r6"] > S.REGIME_R6
    if not regime_ok: slots = 0
    now = time.time()
    observe(st, {m: feats[m] for m in ranked}, px, now)
    pause, blocked = risk(st, nav_now, now)
    if pause: slots = 0

    cands = []
    skipped_liquidity = []
    confirms = {}
    checked = []
    opened = []
    for m in ranked[:12]:
        if len(cands) >= slots: break
        if m in st["positions"] or m in blocked or m in exited: continue
        f = feats[m]
        if not S.momentum(f): continue
        checked.append(m)
        try:
            confirm = S.reclaim(S.bars_15m(m, 5), now)
        except (KeyError, ValueError, TypeError):
            confirm = None
        if not confirm or px.get(m,0) <= confirm["break_level"]: continue
        confirms[m] = confirm
        # Liquidity / spread pre-check on estimated position size
        est_budget = min(nav_now * S.MAX_WEIGHT, st["cash"] / max(1, slots))
        if est_budget < max(S.MIN_ORDER_KRW, nav_now * 0.05):
            continue
        fill = S.walk_orderbook(obs.get(m), est_budget, side="buy")
        if not fill or fill["filled_ratio"] < 0.999:
            skipped_liquidity.append({"m": m, "reason": "no_ob_or_partial"})
            continue
        if fill["spread"] > S.MAX_SPREAD or fill["impact"] > S.MAX_IMPACT:
            skipped_liquidity.append({"m": m, "spread_pct": round(fill["spread"]*100, 3), "impact_bps": round(fill["impact"]*10000, 1)})
            continue
        cands.append(m)

    if cands:
        refreshed = S.orderbooks(cands)
        for m in cands:
            obs[m] = refreshed.get(m, [])
    for i, m in enumerate(cands):
        f = feats[m]
        price = px.get(m) or f["price"]
        remaining = len(cands) - i
        budget = min(nav_now*S.MAX_WEIGHT, st["cash"]/remaining)
        if budget < max(S.MIN_ORDER_KRW, nav_now*0.05): break
        book = obs.get(m)
        if not book or book[0]["bid_price"] <= confirms[m]["break_level"]: continue
        fill = S.walk_orderbook(book, budget, side="buy")
        if not fill or fill["filled_ratio"] < 0.999 or fill["spread"] > S.MAX_SPREAD or fill["impact"] > S.MAX_IMPACT:
            continue
        if fill["vwap"] > confirms[m]["close"] * 1.01: continue
        eff = fill["vwap"] * (1 + S.FEE)
        qty = budget / eff
        st["cash"] -= budget
        opened.append(m)
        st["positions"][m] = {
            "qty": qty, "entry": round(fill["vwap"], 6), "entry_mid": round(fill["mid"], 6),
            "cost": budget, "ts": time.time(), "peak": max(price, fill["vwap"]), "last": price,
            "exec_mode": "orderbook_vwap",
            "entry_spread_pct": round(fill["spread"]*100, 3),
            "entry_impact_bps": round(fill["impact"]*10000, 1),
            "entry_version": S.STRATEGY_VERSION, "reclaim": confirms[m],
            "signal": {"r6": round(f["r6"], 4), "r24": round(f["r24"], 4),
                       "vr": round(f["vr"], 2), "rank": rank.get(m), "bar_ts": f["ts"]},
        }

    st["v5_log"] = (st.get("v5_log", []) + [dict(at=now, regime_ok=regime_ok,
        paused=pause, checked=checked, confirmed=list(confirms), opened=opened)])[-500:]
    st["runs"] += 1
    st["strategy_version"] = S.STRATEGY_VERSION
    st["last_run"] = now_iso()
    st["last_skipped_liquidity"] = skipped_liquidity[-10:]
    v = nav(st, px)
    v_ob = nav_ob(st, px, obs)
    st["ob_nav_est"] = round(v_ob, 2)
    st["nav_log"].append([round(time.time()), round(v, 2)])
    st["nav_log"] = st["nav_log"][-5000:]
    d = kst_date()
    st["daily"][d] = {"nav": round(v, 2), "ob_nav_est": round(v_ob, 2), "cash": round(st["cash"], 2),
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
        else:
            try:
                import overseas
                overseas.collect(st)
            except Exception as e:
                st["overseas_health"] = {"error": type(e).__name__}
        save(a.state, st)
    print(report(load(a.state)))

if __name__ == "__main__":
    main()
