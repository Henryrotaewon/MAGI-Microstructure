"""Perplexity MAGI Arena strategy: convexity-first momentum, spot only.

Design rationale (differs deliberately from the frozen MAGI arena rules):
- No hard take-profit. The arena cap (2.5-6%) truncates the fat tail that a
  doubling-in-a-week outcome would have to come from. We use a trailing stop.
- Low trade frequency. At Upbit 0.05% fee + 0.05% slippage each side, a round
  trip costs ~0.2% of notional; 13 trades/day of 17% positions would bleed
  ~0.9%/day before any edge. We evaluate on 60-minute bars and poll every 15.
- Survival first: spot only, no leverage, no shorts, max 3 positions, so the
  virtual equity cannot reach zero from a single move.
"""
import math, time, urllib.request, urllib.parse, json

FEE = 0.0005          # Upbit spot fee, each side
SLIP = 0.0005         # fallback modelling slippage when orderbook unavailable
STRATEGY_VERSION = "v7-max-attack-r1-2027-01-01"
MAX_POS = 3
MAX_WEIGHT = 0.45     # concentrate up to 45% NAV per top breakout name
TRAIL = 0.05          # tighter trailing stop from peak for high turnover
HARD_STOP = 0.035     # cut losers fast at -3.5% to protect capital for next setup
MAX_HOLD_H = 18       # rapid capital recycling
MIN_R6 = 0.005        # catch +0.5% 6h momentum moves immediately on KRW majors
MAX_R6 = 0.25         # allow stronger breakout continuation
MAX_R24 = 0.60
REGIME_R6 = -0.06     # pause new spot entries only on sharp BTC crash (<-6%)
MIN_VOL_RATIO = 0.0  # remove hard volume block during thin holiday sessions; vr still ranks via score()
DROP_RANK = 12        # exit if score rank falls below this many names
MAX_SPREAD = 0.0035   # reject entry if bid-ask spread > 0.35%
MAX_IMPACT = 0.0020   # reject entry if single-side orderbook impact > 0.20%
MIN_ORDER_KRW = 5000.0  # Upbit KRW spot minimum order amount
STABLES = {"USDT","USDC","DAI","TUSD","USDP","BUSD","EURC","USDE","RLUSD","FDUSD","PYUSD"}

def api(path, params=None):
    url = "https://api.upbit.com" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "perplexity-magi-arena/1.0"})
    for _ in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception:
            time.sleep(1.0)
    return None

def safe_markets():
    data = api("/v1/market/all", {"isDetails": "false"}) or []
    out = []
    for m in data:
        mk = m["market"]
        if not mk.startswith("KRW-"): continue
        base = mk.split("-")[1]
        if base in STABLES: continue
        out.append(mk)
    return out

def tickers(markets):
    out = {}
    for i in range(0, len(markets), 100):
        chunk = markets[i:i+100]
        for t in (api("/v1/ticker", {"markets": ",".join(chunk)}) or []):
            out[t["market"]] = t
        time.sleep(0.15)
    return out

def bars(market, n=48):
    return api("/v1/candles/minutes/60", {"market": market, "count": n}) or []

def bars_15m(market, n=16):
    return api("/v1/candles/minutes/15", {"market": market, "count": n}) or []

def orderbooks(markets):
    out = {}
    if not markets:
        return out
    for i in range(0, len(markets), 30):
        chunk = markets[i:i+30]
        for b in (api("/v1/orderbook", {"markets": ",".join(chunk)}) or []):
            out[b["market"]] = b.get("orderbook_units") or []
        time.sleep(0.08)
    return out

def walk_orderbook(units, krw_size, side="buy"):
    """Simulate a market order of krw_size against Upbit orderbook units.
    Returns dict {vwap, mid, spread, impact, filled_ratio} or None if empty.
    """
    if not units or krw_size <= 0:
        return None
    ask0 = float(units[0]["ask_price"])
    bid0 = float(units[0]["bid_price"])
    if ask0 <= 0 or bid0 <= 0:
        return None
    mid = (ask0 + bid0) / 2.0
    spread = (ask0 - bid0) / mid
    rem = float(krw_size)
    tot_krw = 0.0
    tot_qty = 0.0
    for u in units:
        p = float(u["ask_price"] if side == "buy" else u["bid_price"])
        sz = float(u["ask_size"] if side == "buy" else u["bid_size"])
        if p <= 0 or sz <= 0:
            continue
        lvl_krw = p * sz
        take = min(rem, lvl_krw)
        tot_krw += take
        tot_qty += take / p
        rem -= take
        if rem <= 1e-6:
            break
    if tot_qty <= 0:
        return None
    vwap = tot_krw / tot_qty
    impact = (vwap - mid) / mid if side == "buy" else (mid - vwap) / mid
    filled_ratio = (krw_size - rem) / krw_size
    return {
        "vwap": vwap,
        "mid": mid,
        "spread": spread,
        "impact": max(0.0, impact),
        "filled_ratio": filled_ratio,
    }

def features(cs, use_closed=True):
    """cs: newest-first candle list from Upbit.
    When use_closed=True, drops the currently forming candle (cs[0]) so hourly
    signals do not oscillate intra-hour.
    """
    if use_closed:
        if len(cs) < 31: return None
        c = list(reversed(cs[1:]))    # oldest first, last closed candle at -1
    else:
        if len(cs) < 30: return None
        c = list(reversed(cs))        # oldest first
    close = [x["trade_price"] for x in c]
    vol = [x["candle_acc_trade_price"] for x in c]
    if close[-7] <= 0 or close[-25] <= 0:
        return None
    r6 = close[-1]/close[-7] - 1
    r24 = close[-1]/close[-25] - 1
    recent = sum(vol[-6:]); base = sum(vol[-24:-6]) / 18.0 * 6 if len(vol) >= 24 else 0
    vr = recent/base if base > 0 else 0.0
    return {"r6": r6, "r24": r24, "vr": vr, "price": close[-1],
            "ts": c[-1]["candle_date_time_utc"],
            "breakout": close[-1] > max(x.get("high_price", x["trade_price"]) for x in c[-13:-1])}

def momentum(f):
    return MIN_R6 <= f["r6"] <= MAX_R6 and -0.05 <= f["r24"] <= MAX_R24 and f["vr"] >= MIN_VOL_RATIO

def trail_width(entry, peak):
    return 0.04 if peak >= entry * 1.05 else TRAIL

def reclaim(cs, now):
    """Newest first; require three consecutive completed quarters ending now."""
    from datetime import datetime, timezone
    end = int(now // 900) * 900
    bars = {int(datetime.fromisoformat(c["candle_date_time_utc"]).replace(tzinfo=timezone.utc).timestamp()): c for c in cs}
    a,b,c = [bars.get(end-i*900) for i in (3,2,1)]
    if not all((a,b,c)): return None
    if not (b["trade_price"] < a["trade_price"] and c["trade_price"] > b["high_price"]
            and c["candle_acc_trade_price"] > b["candle_acc_trade_price"] > 0):
        return None
    return {"break_level": b["high_price"], "close": c["trade_price"], "end": end}

def score(f):
    return f["r6"] + 0.5*f["r24"] + 0.3*min(f["vr"], 5.0)

def buy_price(p):  return p*(1+SLIP)
def sell_price(p): return p*(1-SLIP)
