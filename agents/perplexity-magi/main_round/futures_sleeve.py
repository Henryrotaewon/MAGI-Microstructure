"""OKX USDT perpetual futures sleeve integrated with Main Round rules.

Designed to complement the long-only Upbit KRW spot runner without disrupting
live Round 1 Day 1 ledgers:
- Mid-round activation gate: FUTURES_ENABLED_FROM_KST = 2027-01-02 09:00 KST
  (per final trading rules: verified additions take effect at 09:00 KST the next day).
- Supports direct OKX trading (`okx_usdt_perp`) and Rule 2-2 proxy (`binance_usdt_perp`).
- Covers two non-correlated sleeves to eliminate 100% idle cash in flat/down regimes:
  1. `short_momentum`: Downward regime hedge (6h return <= -3%, volume ratio >= 1.5x).
  2. `funding_carry`: Positive funding rate harvest (>= +0.01% per 8h, 1x isolated short).
- Enforces isolated margin, 10% orderbook depth cap, no book_version reuse,
  taker fee 0.05% + 0.05% extra one-way cost, exact 8h funding deduplication,
  official OKX position-tier MMR (2.5% fallback), and forced liquidation floor at 0.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
import json
import time
from typing import Any
import urllib.parse

from .futures_adapter import (
    IsolatedPerpPosition,
    OkxContractSpec,
    OkxPositionTier,
    apply_funding_settlement,
    close_isolated_perp_position,
    evaluate_margin_and_liquidation,
    fetch_okx_perp_bundle,
    liquidate_isolated_position,
    open_isolated_perp_position,
)
from .live_feed import DEFAULT_TIMEOUT_SECONDS, HttpGetJson, default_http_get_json
from .rules import KST

OKX_CANDLES_URL = "https://www.okx.com/api/v5/market/candles"

# Mid-round addition rule: verified + recorded on Notion -> active from next day 09:00 KST.
FUTURES_ENABLED_FROM_KST = datetime(2027, 1, 2, 9, 0, tzinfo=KST)

ENABLED_PERP_INSTRUMENTS: tuple[tuple[str, str], ...] = (
    ("BTC-USDT-SWAP", "BTC-USDT"),
    ("ETH-USDT-SWAP", "ETH-USDT"),
    ("SOL-USDT-SWAP", "SOL-USDT"),
    ("XRP-USDT-SWAP", "XRP-USDT"),
)

# Strategy thresholds (Decimal)
SHORT_MOMENTUM_6H_MAX_RETURN = Decimal("-0.03")   # -3% over 6 closed 1h bars
SHORT_MOMENTUM_MIN_VOL_RATIO = Decimal("1.5")     # 1.5x 20-bar average volume
FUNDING_CARRY_MIN_RATE = Decimal("0.0001")        # +0.01% per 8h (~10.95% APR)
SHORT_MOMENTUM_LEVERAGE = Decimal("2")
FUNDING_CARRY_LEVERAGE = Decimal("1")
SHORT_STOP_LOSS_PCT = Decimal("0.07")             # +7% adverse move against short
MAX_PERP_POSITIONS = 2
SLEEVE_MAX_WEIGHT_PER_POS = Decimal("0.20")       # 20% of sleeve cash per position


def _d(v: Any) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v))


def is_futures_active(
    now_kst: datetime,
    *,
    enabled_from_kst: datetime = FUTURES_ENABLED_FROM_KST,
) -> bool:
    """Return True iff now_kst >= activation gate (default 2027-01-02 09:00 KST)."""
    dt = now_kst.replace(tzinfo=KST) if now_kst.tzinfo is None else now_kst.astimezone(KST)
    gate = enabled_from_kst.replace(tzinfo=KST) if enabled_from_kst.tzinfo is None else enabled_from_kst.astimezone(KST)
    return dt >= gate


@dataclass
class FuturesSleevePosition:
    position: IsolatedPerpPosition
    strategy_tag: str  # "short_momentum" | "funding_carry"
    opened_ts: Decimal
    last_funding_ts: Decimal = Decimal("0")
    peak_favorable_price: Decimal = Decimal("0")

    def to_dict(self) -> dict[str, Any]:
        p = self.position
        return {
            "trade_exchange": p.trade_exchange,
            "quote_source": p.quote_source,
            "inst_id": p.inst_id,
            "direction": p.direction,
            "contracts": str(p.contracts),
            "entry_price": str(p.entry_price),
            "contract_value": str(p.contract_value),
            "contract_multiplier": str(p.contract_multiplier),
            "leverage": str(p.leverage),
            "max_leverage": str(p.max_leverage),
            "isolated_margin_usdt": str(p.isolated_margin_usdt),
            "entry_fee_usdt": str(p.entry_fee_usdt),
            "entry_extra_cost_usdt": str(p.entry_extra_cost_usdt),
            "realized_funding_usdt": str(p.realized_funding_usdt),
            "liquidated": p.liquidated,
            "strategy_tag": self.strategy_tag,
            "opened_ts": str(self.opened_ts),
            "last_funding_ts": str(self.last_funding_ts),
            "peak_favorable_price": str(self.peak_favorable_price),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FuturesSleevePosition":
        pos = IsolatedPerpPosition(
            trade_exchange=str(data["trade_exchange"]),
            quote_source=str(data["quote_source"]),
            inst_id=str(data["inst_id"]),
            direction=str(data["direction"]),
            contracts=_d(data["contracts"]),
            entry_price=_d(data["entry_price"]),
            contract_value=_d(data["contract_value"]),
            contract_multiplier=_d(data["contract_multiplier"]),
            leverage=_d(data["leverage"]),
            max_leverage=_d(data["max_leverage"]),
            isolated_margin_usdt=_d(data["isolated_margin_usdt"]),
            entry_fee_usdt=_d(data["entry_fee_usdt"]),
            entry_extra_cost_usdt=_d(data["entry_extra_cost_usdt"]),
            realized_funding_usdt=_d(data.get("realized_funding_usdt", "0")),
            liquidated=bool(data.get("liquidated", False)),
        )
        return cls(
            position=pos,
            strategy_tag=str(data["strategy_tag"]),
            opened_ts=_d(data["opened_ts"]),
            last_funding_ts=_d(data.get("last_funding_ts", "0")),
            peak_favorable_price=_d(data.get("peak_favorable_price", data["entry_price"])),
        )


@dataclass
class FuturesSleeveState:
    cash_usdt: Decimal = Decimal("0")
    positions: dict[str, FuturesSleevePosition] = field(default_factory=dict)
    used_book_versions: set[str] = field(default_factory=set)
    events: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cash_usdt": str(self.cash_usdt),
            "positions": {k: v.to_dict() for k, v in sorted(self.positions.items())},
            "used_book_versions": sorted(self.used_book_versions),
            "events": self.events,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FuturesSleeveState":
        return cls(
            cash_usdt=_d(data.get("cash_usdt", "0")),
            positions={
                k: FuturesSleevePosition.from_dict(v)
                for k, v in (data.get("positions") or {}).items()
            },
            used_book_versions=set(data.get("used_book_versions") or []),
            events=list(data.get("events") or []),
        )

    def total_equity_usdt(self, mark_prices: dict[str, Decimal]) -> Decimal:
        total = self.cash_usdt
        for inst_id, sp in self.positions.items():
            if sp.position.liquidated:
                continue
            mp = mark_prices.get(inst_id, sp.position.entry_price)
            total += max(Decimal("0"), sp.position.equity_usdt(mp))
        return total


def fetch_okx_hourly_candles(
    inst_id: str,
    *,
    limit: int = 30,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    http_get: HttpGetJson = default_http_get_json,
) -> list[dict[str, Any]]:
    """Fetch closed OKX 1H candles sorted oldest-first."""
    url = f"{OKX_CANDLES_URL}?{urllib.parse.urlencode({'instId': inst_id, 'bar': '1H', 'limit': str(limit)})}"
    payload = http_get(url, timeout)
    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"invalid OKX candles response for {inst_id}: {payload!r}")
    rows = []
    for row in payload["data"]:
        # [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
        if len(row) >= 9 and str(row[8]) != "1":
            continue  # skip incomplete live bar
        rows.append({
            "ts": _d(row[0]) / Decimal("1000"),
            "open": _d(row[1]),
            "high": _d(row[2]),
            "low": _d(row[3]),
            "close": _d(row[4]),
            "vol_quote": _d(row[7]),
        })
    rows.sort(key=lambda x: x["ts"])
    return rows


def evaluate_perp_signal(
    *,
    candles: list[dict[str, Any]],
    funding_rate: Decimal,
    btc_6h_return: Decimal | None = None,
) -> str | None:
    """Return 'short_momentum', 'funding_carry', or None based on closed 1H bars & funding."""
    if len(candles) >= 21:
        latest = candles[-1]
        prev_6h = candles[-7]
        if prev_6h["close"] > Decimal("0"):
            ret_6h = latest["close"] / prev_6h["close"] - Decimal("1")
            avg_vol_20 = sum((c["vol_quote"] for c in candles[-21:-1]), Decimal("0")) / Decimal("20")
            vol_ratio = latest["vol_quote"] / avg_vol_20 if avg_vol_20 > Decimal("0") else Decimal("0")
            btc_ok = btc_6h_return is None or btc_6h_return <= Decimal("0")
            if btc_ok and ret_6h <= SHORT_MOMENTUM_6H_MAX_RETURN and vol_ratio >= SHORT_MOMENTUM_MIN_VOL_RATIO:
                return "short_momentum"

    if funding_rate >= FUNDING_CARRY_MIN_RATE:
        return "funding_carry"

    return None


def should_exit_perp(
    sp: FuturesSleevePosition,
    *,
    mark_price: Decimal,
    funding_rate: Decimal,
    now_ts: Decimal,
    round_end_flatten: bool = False,
) -> str | None:
    """Return exit reason string if position should close, else None."""
    if round_end_flatten:
        return "ROUND_END_FLATTEN"
    p = sp.position
    if p.direction == "short":
        adverse = (mark_price - p.entry_price) / p.entry_price
        if adverse >= SHORT_STOP_LOSS_PCT:
            return "HARD_STOP_7PCT"
    if sp.strategy_tag == "funding_carry" and funding_rate < Decimal("0"):
        return "FUNDING_FLIP_NEGATIVE"
    if (now_ts - sp.opened_ts) >= Decimal("129600"):  # 36 hours
        return "MAX_HOLD_36H"
    return None


def process_funding_and_liquidation(
    state: FuturesSleeveState,
    bundles: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Apply deduplicated 8h funding settlements and check isolated margin liquidation."""
    emitted: list[dict[str, Any]] = []
    for inst_id in list(state.positions.keys()):
        sp = state.positions[inst_id]
        if sp.position.liquidated or inst_id not in bundles:
            continue
        bundle = bundles[inst_id]
        mark_price: Decimal = bundle["mark_price"]
        funding = bundle["funding"]
        funding_ts: Decimal = funding["funding_time_ts"]
        tiers: list[OkxPositionTier] = bundle["tiers"]

        # 1. Exact once-per-cycle funding settlement
        if funding_ts > sp.last_funding_ts:
            ev = apply_funding_settlement(
                sp.position,
                mark_price=mark_price,
                funding_rate=funding["funding_rate"],
                settlement_ts=funding_ts,
                source_ref=f"okx:{inst_id}:funding:{funding_ts}",
            )
            sp.last_funding_ts = funding_ts
            state.events.append(ev)
            emitted.append(ev)

        # 2. Isolated maintenance margin & forced liquidation check
        check = evaluate_margin_and_liquidation(sp.position, mark_price=mark_price, tiers=tiers)
        if check["should_liquidate"]:
            liq_ev = liquidate_isolated_position(sp.position, mark_price=mark_price, tiers=tiers)
            returned = _d(liq_ev["returned_cash_usdt"])
            state.cash_usdt += returned
            state.events.append(liq_ev)
            emitted.append(liq_ev)
            del state.positions[inst_id]

    return emitted


def run_okx_live_rehearsal(
    *,
    sleeve_cash_usdt: Decimal = Decimal("1000"),
    trade_exchange: str = "okx_usdt_perp",
    http_get: HttpGetJson = default_http_get_json,
) -> dict[str, Any]:
    """Non-scoring live OKX perpetual futures roundtrip rehearsal across all 4 instruments."""
    state = FuturesSleeveState(cash_usdt=sleeve_cash_usdt)
    results: list[dict[str, Any]] = []
    now_ts = Decimal(f"{time.time():.6f}")

    for inst_id, uly in ENABLED_PERP_INSTRUMENTS:
        bundle = fetch_okx_perp_bundle(inst_id, uly=uly, http_get=http_get)
        spec: OkxContractSpec = bundle["spec"]
        tiers: list[OkxPositionTier] = bundle["tiers"]
        mark_px: Decimal = bundle["mark_price"]
        funding = bundle["funding"]
        sell_quote = bundle["sell_quote"]

        # Request minimum contract lot (conservative non-scoring probe)
        req_contracts = spec.min_sz
        pos, remaining_cash, open_ev = open_isolated_perp_position(
            trade_exchange=trade_exchange,
            spec=spec,
            quote=sell_quote,
            direction="short",
            requested_contracts=req_contracts,
            leverage=Decimal("1"),
            used_book_versions=state.used_book_versions,
            available_cash_usdt=state.cash_usdt,
        )
        state.cash_usdt = remaining_cash
        state.events.append(open_ev)

        # Simulate one funding check + official MM check
        fund_ev = apply_funding_settlement(
            pos,
            mark_price=mark_px,
            funding_rate=funding["funding_rate"],
            settlement_ts=funding["funding_time_ts"],
            source_ref=f"okx:{inst_id}:funding:{funding['funding_time_ts']}",
        )
        state.events.append(fund_ev)
        mm_check = evaluate_margin_and_liquidation(pos, mark_price=mark_px, tiers=tiers)

        # Close using a fresh ask quote
        close_bundle = fetch_okx_perp_bundle(inst_id, uly=uly, http_get=http_get)
        buy_quote = close_bundle["buy_quote"]
        returned_cash, close_ev = close_isolated_perp_position(
            pos,
            quote=buy_quote,
            used_book_versions=state.used_book_versions,
            tiers=tiers,
        )
        state.cash_usdt += returned_cash
        state.events.append(close_ev)

        results.append({
            "inst_id": inst_id,
            "contracts": str(pos.contracts),
            "entry_price": str(pos.entry_price),
            "exit_price": str(buy_quote.price),
            "funding_rate": str(funding["funding_rate"]),
            "funding_cashflow_usdt": fund_ev["funding_cashflow_usdt"],
            "mmr_source_kind": mm_check["mmr_source_kind"],
            "mmr": mm_check["mmr"],
            "should_liquidate": mm_check["should_liquidate"],
            "net_pnl_after_all_costs_usdt": close_ev["net_pnl_after_all_costs_usdt"],
        })

    return {
        "rehearsal_ts": str(now_ts),
        "trade_exchange": trade_exchange,
        "quote_source": "okx_usdt_perp",
        "initial_cash_usdt": str(sleeve_cash_usdt),
        "final_cash_usdt": str(state.cash_usdt),
        "net_pnl_usdt": str(state.cash_usdt - sleeve_cash_usdt),
        "instruments_tested": len(results),
        "results": results,
    }
