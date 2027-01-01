"""Multi-factor microstructure, whale flow, and positioning alpha engine.

Strictly READ-ONLY public market signals used purely for candidate ranking and
avoiding low-EV traps (wide spreads, whale distribution, negative-funding short squeezes).
Does NOT modify execution, fee/extra-cost, FX valuation, 5s quote age, 10% orderbook cap,
realized funding settlement, liquidation, or ledger hash-chain rules.

Every external fetch fails open to neutral (0.0 / None) so transient API errors never
block trading or stop the runner.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from decimal import Decimal
import json
from typing import Any
import urllib.parse
import urllib.request

DEFAULT_ALPHA_TIMEOUT = 6.0
MAJOR_BASES = {"BTC", "ETH", "SOL", "XRP"}


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _clamp(v: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _default_get_json(url: str, params: dict[str, Any] | None = None, timeout: float = DEFAULT_ALPHA_TIMEOUT) -> Any:
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "perplexity-magi-alpha/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


@dataclass(frozen=True)
class AlphaMetrics:
    symbol: str
    obi: float = 0.0                 # [-1, +1] bid vs ask depth imbalance
    spread_bps: float = 0.0          # top-of-book bid-ask spread in bps
    taker_imb: float = 0.0           # [-1, +1] recent trade buy vs sell notional imbalance
    whale_net_krw: float = 0.0       # net whale buy - sell KRW in recent tick window
    whale_imb: float = 0.0           # [-1, +1] whale buy vs sell ratio
    kimp_pct: float | None = None    # (KRW spot / (OKX USD perp * KRW-USDT)) - 1 in %
    funding_8h_pct: float | None = None  # OKX predicted/current 8h funding rate in % (ranking only)
    ls_ratio: float | None = None    # OKX 1h long/short account ratio
    oi_usd_m: float | None = None    # OKX open interest in USD millions
    tick_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_obi(units: list[dict[str, Any]], top_n: int = 10) -> float:
    """Compute top-N notional orderbook imbalance in [-1, +1]."""
    bid_val = 0.0
    ask_val = 0.0
    for u in units[:top_n]:
        bp = _safe_float(u.get("bid_price"))
        bs = _safe_float(u.get("bid_size"))
        ap = _safe_float(u.get("ask_price"))
        as_ = _safe_float(u.get("ask_size"))
        if bp > 0 and bs > 0:
            bid_val += bp * bs
        if ap > 0 and as_ > 0:
            ask_val += ap * as_
    denom = bid_val + ask_val
    return _clamp((bid_val - ask_val) / denom) if denom > 0 else 0.0


def compute_spread_bps(units: list[dict[str, Any]]) -> float:
    """Compute top-of-book bid-ask spread in basis points."""
    if not units:
        return 0.0
    bp = _safe_float(units[0].get("bid_price"))
    ap = _safe_float(units[0].get("ask_price"))
    if bp <= 0 or ap <= 0 or ap < bp:
        return 0.0
    mid = (ap + bp) / 2.0
    return ((ap - bp) / mid) * 10000.0 if mid > 0 else 0.0


def compute_whale_and_taker_flow(
    ticks: list[dict[str, Any]],
    whale_threshold_krw: float,
) -> dict[str, float]:
    """Compute taker buy/sell imbalance and whale-size net flow from Upbit ticks."""
    buy_flow = 0.0
    sell_flow = 0.0
    whale_buy = 0.0
    whale_sell = 0.0
    for t in ticks:
        px = _safe_float(t.get("trade_price"))
        vol = _safe_float(t.get("trade_volume"))
        notional = px * vol
        if notional <= 0:
            continue
        is_buy = (t.get("ask_bid") == "BID")
        if is_buy:
            buy_flow += notional
            if notional >= whale_threshold_krw:
                whale_buy += notional
        else:
            sell_flow += notional
            if notional >= whale_threshold_krw:
                whale_sell += notional
    tot = buy_flow + sell_flow
    wtot = whale_buy + whale_sell
    return {
        "taker_imb": _clamp((buy_flow - sell_flow) / tot) if tot > 0 else 0.0,
        "whale_net_krw": whale_buy - whale_sell,
        "whale_imb": _clamp((whale_buy - whale_sell) / wtot) if wtot > 0 else 0.0,
        "tick_count": float(len(ticks)),
    }


def compute_spot_alpha_score(base_score: float, metrics: AlphaMetrics | None) -> float:
    """Enhance base momentum score with real-time microstructure, whale, and basis signals.

    Additive adjustments are intentionally bounded so they act as a high-signal tie-breaker
    and trap filter without overriding genuine breakout momentum.
    """
    if metrics is None:
        return base_score

    adj = 0.0
    # 1. Orderbook depth imbalance (bid wall support vs ask resistance)
    adj += 0.04 * _clamp(metrics.obi)
    # 2. Recent taker aggression (sweeps lifting asks vs hitting bids)
    adj += 0.05 * _clamp(metrics.taker_imb)
    # 3. Large-trade / whale net direction
    adj += 0.06 * _clamp(metrics.whale_imb)
    # 4. Spread cost drag penalty (only penalize above 15 bps to preserve major liquidity)
    if metrics.spread_bps > 15.0:
        adj -= min(0.12, (metrics.spread_bps - 15.0) / 500.0)
    # 5. Kimchi premium overheating penalty / discount bonus
    if metrics.kimp_pct is not None:
        if metrics.kimp_pct > 0.35:
            adj -= min(0.08, (metrics.kimp_pct - 0.35) * 0.05)
        elif metrics.kimp_pct < -0.10:
            adj += min(0.03, abs(metrics.kimp_pct + 0.10) * 0.04)
    # 6. Mild crowded-long caution (high OKX retail L/S ratio increases long-squeeze risk)
    if metrics.ls_ratio is not None and metrics.ls_ratio > 2.8:
        adj -= min(0.03, (metrics.ls_ratio - 2.8) * 0.02)

    return base_score + adj


def compute_perp_alpha_rank(
    *,
    signal: str,
    ret_6h: Decimal | float,
    vol_ratio: Decimal | float,
    funding_rate: Decimal | float,
    ls_ratio: float | None = None,
    kimp_pct: float | None = None,
    obi: float = 0.0,
    whale_imb: float = 0.0,
) -> float:
    """Rank perpetual futures candidates by multi-factor expected value.

    Higher return value = higher priority when allocating the 4 sleeve slots.
    """
    r6 = _safe_float(ret_6h)
    vr = _safe_float(vol_ratio)
    fr = _safe_float(funding_rate)  # 8h decimal rate (e.g. 0.0001 == 0.01%)

    if signal == "short_momentum":
        # Prefer strong downward breakdown + volume + crowded longs + overheated kimp + whale selling
        score = 10.0  # short_momentum (10x) outranks carry (3x) when both trigger cleanly
        score += min(3.0, max(0.0, -r6) * 100.0)            # deeper 6h drop
        score += min(1.5, vr * 0.4)                         # breakdown volume confirmation
        score += fr * 5000.0                                # positive funding pays shorts; negative penalizes heavily
        if ls_ratio is not None and ls_ratio > 1.5:
            score += min(1.2, (ls_ratio - 1.5) * 0.5)       # crowded retail longs -> liquidation fuel
        if kimp_pct is not None and kimp_pct > 0.15:
            score += min(0.8, (kimp_pct - 0.15) * 1.5)      # overheated KRW basis
        score += 0.5 * (-_clamp(obi))                       # heavy ask wall / weak bids
        score += 0.8 * (-_clamp(whale_imb))                 # whale net selling
        return score

    # signal == "funding_carry"
    score = 0.0
    score += fr * 100000.0  # primary driver: 8h funding yield (0.0001 -> +10.0)
    if ls_ratio is not None:
        # Balanced or slightly short-hedged books carry cleaner than ultra-crowded squeeze traps
        score -= max(0.0, ls_ratio - 2.5) * 0.4
    if kimp_pct is not None and kimp_pct < -0.35:
        score -= 0.5
    score += 0.3 * _clamp(whale_imb)
    return score


def fetch_spot_alpha_map(
    symbols: tuple[str, ...] | list[str],
    *,
    get_json: Any = _default_get_json,
) -> dict[str, AlphaMetrics]:
    """Fetch live Upbit orderbook/whale flow + OKX funding/kimp/L-S ratio for spot symbols.

    Fail-open: returns partial dict on any transient network error.
    """
    out: dict[str, AlphaMetrics] = {}
    if not symbols:
        return out

    # 1. FX KRW-USDT
    fx_krw = 0.0
    try:
        fx_res = get_json("https://api.upbit.com/v1/ticker", {"markets": "KRW-USDT"})
        if isinstance(fx_res, list) and fx_res:
            fx_krw = _safe_float(fx_res[0].get("trade_price"))
    except Exception:
        pass

    # 2. Upbit tickers & orderbooks (single batched call)
    upbit_px: dict[str, float] = {}
    upbit_ob: dict[str, list[dict[str, Any]]] = {}
    try:
        t_res = get_json("https://api.upbit.com/v1/ticker", {"markets": ",".join(symbols)})
        if isinstance(t_res, list):
            for x in t_res:
                upbit_px[str(x.get("market"))] = _safe_float(x.get("trade_price"))
    except Exception:
        pass
    try:
        ob_res = get_json("https://api.upbit.com/v1/orderbook", {"markets": ",".join(symbols)})
        if isinstance(ob_res, list):
            for x in ob_res:
                upbit_ob[str(x.get("market"))] = x.get("orderbook_units") or []
    except Exception:
        pass

    # 3. OKX SWAP tickers (single batched call)
    okx_px: dict[str, float] = {}
    try:
        o_res = get_json("https://www.okx.com/api/v5/market/tickers", {"instType": "SWAP"})
        for x in (o_res or {}).get("data", []):
            okx_px[str(x.get("instId"))] = _safe_float(x.get("last"))
    except Exception:
        pass

    # 4. Per-symbol ticks (whale flow) + OKX L/S ratio
    for sym in symbols:
        base = sym.split("-")[1] if "-" in sym else sym
        inst = f"{base}-USDT-SWAP"
        units = upbit_ob.get(sym, [])
        obi = compute_obi(units, top_n=10)
        spread_bps = compute_spread_bps(units)

        px_krw = upbit_px.get(sym, 0.0)
        opx = okx_px.get(inst, 0.0)
        kimp_pct = ((px_krw / (opx * fx_krw)) - 1.0) * 100.0 if (px_krw > 0 and opx > 0 and fx_krw > 0) else None

        taker_imb = 0.0
        whale_net_krw = 0.0
        whale_imb = 0.0
        tick_count = 0
        thr = 30_000_000.0 if base in MAJOR_BASES else 10_000_000.0
        try:
            ticks = get_json("https://api.upbit.com/v1/trades/ticks", {"market": sym, "count": 200})
            if isinstance(ticks, list):
                fl = compute_whale_and_taker_flow(ticks, whale_threshold_krw=thr)
                taker_imb = fl["taker_imb"]
                whale_net_krw = fl["whale_net_krw"]
                whale_imb = fl["whale_imb"]
                tick_count = int(fl["tick_count"])
        except Exception:
            pass

        ls_ratio: float | None = None
        try:
            ls_res = get_json(
                "https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio",
                {"ccy": base, "period": "1H"},
            )
            data = (ls_res or {}).get("data") or []
            if data:
                ls_ratio = _safe_float(data[0][1])
        except Exception:
            pass

        out[sym] = AlphaMetrics(
            symbol=sym,
            obi=obi,
            spread_bps=spread_bps,
            taker_imb=taker_imb,
            whale_net_krw=whale_net_krw,
            whale_imb=whale_imb,
            kimp_pct=kimp_pct,
            ls_ratio=ls_ratio,
            tick_count=tick_count,
        )
    return out
