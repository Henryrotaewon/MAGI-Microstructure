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
SLIP = 0.0005         # modelling slippage, each side
STRATEGY_VERSION = "v2-2026-12-25"
MAX_POS = 3
MAX_WEIGHT = 0.50     # per position cap, of equity (see allocate() in run.py)
TRAIL = 0.10          # trailing stop from peak
HARD_STOP = 0.07      # stop from entry
MAX_HOLD_H = 36
MIN_R6 = 0.03
MAX_R6 = 0.20         # do not chase a parabolic 6h move
MAX_R24 = 0.50
REGIME_R6 = -0.04     # pause new entries if BTC falls hard over 6h
MIN_VOL_RATIO = 1.5
DROP_RANK = 12        # exit if score rank falls below this many names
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

def features(cs):
    """cs: newest-first candle list from Upbit."""
    if len(cs) < 30: return None
    c = list(reversed(cs))            # oldest first
    close = [x["trade_price"] for x in c]
    vol = [x["candle_acc_trade_price"] for x in c]
    r6 = close[-1]/close[-7] - 1
    r24 = close[-1]/close[-25] - 1
    recent = sum(vol[-6:]); base = sum(vol[-24:-6]) / 18.0 * 6 if len(vol) >= 24 else 0
    vr = recent/base if base > 0 else 0.0
    return {"r6": r6, "r24": r24, "vr": vr, "price": close[-1],
            "ts": c[-1]["candle_date_time_utc"]}

def score(f):
    return f["r6"] + 0.5*f["r24"] + 0.3*min(f["vr"], 5.0)

def buy_price(p):  return p*(1+SLIP)
def sell_price(p): return p*(1-SLIP)
