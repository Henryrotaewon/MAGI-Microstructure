"""OKX USDT perpetual futures live adapter & isolated-margin settlement module.

Supports both:
- Direct trading: trade_exchange='okx_usdt_perp', quote_source='okx_usdt_perp'
- Rule 2-2 futures proxy exception: trade_exchange='binance_usdt_perp', quote_source='okx_usdt_perp'
  (Binance taker fee 0.05% + extra 0.05%; OKX contract spec, mark price, funding rate,
  max leverage, maintenance margin, and liquidation rules; NOT allowed for arbitrage).

Uses Python standard library only and unrounded Decimal arithmetic.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json
import time
from typing import Any
import urllib.parse

from .live_feed import DEFAULT_TIMEOUT_SECONDS, HttpGetJson, default_http_get_json
from .rules import (
    EXTRA_ONE_WAY_COST_RATE,
    TAKER_FEES,
    compute_maintenance_margin_usdt,
    floor_to_step,
)

OKX_BOOKS_URL = "https://www.okx.com/api/v5/market/books"
OKX_INSTRUMENTS_URL = "https://www.okx.com/api/v5/public/instruments"
OKX_MARK_PRICE_URL = "https://www.okx.com/api/v5/public/mark-price"
OKX_FUNDING_RATE_URL = "https://www.okx.com/api/v5/public/funding-rate"
OKX_FUNDING_RATE_HISTORY_URL = "https://www.okx.com/api/v5/public/funding-rate-history"
OKX_POSITION_TIERS_URL = "https://www.okx.com/api/v5/public/position-tiers"
MAX_ENTRY_QUOTE_AGE_SECONDS = Decimal("5")


def _d(v: Any) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _sha256_prefix(obj: Any, length: int = 12) -> str:
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:length]


def _now_decimal() -> Decimal:
    return Decimal(f"{time.time():.6f}")


@dataclass(frozen=True)
class OkxContractSpec:
    inst_id: str
    ct_val: Decimal
    ct_mult: Decimal
    lot_sz: Decimal
    min_sz: Decimal
    max_lever: Decimal
    ct_type: str


@dataclass(frozen=True)
class OkxPositionTier:
    tier: str
    min_sz: Decimal
    max_sz: Decimal
    mmr: Decimal
    max_lever: Decimal


@dataclass(frozen=True)
class OkxPerpQuote:
    inst_id: str
    side: str  # "buy" (ask) | "sell" (bid)
    price: Decimal
    available_contracts: Decimal
    book_version: str
    exchange_ts: Decimal
    received_ts: Decimal
    levels: tuple[tuple[Decimal, Decimal], ...] = ()


@dataclass
class IsolatedPerpPosition:
    trade_exchange: str          # "okx_usdt_perp" or "binance_usdt_perp" (Rule 2-2)
    quote_source: str            # "okx_usdt_perp"
    inst_id: str
    direction: str               # "long" | "short"
    contracts: Decimal
    entry_price: Decimal
    contract_value: Decimal
    contract_multiplier: Decimal
    leverage: Decimal
    max_leverage: Decimal
    isolated_margin_usdt: Decimal
    entry_fee_usdt: Decimal
    entry_extra_cost_usdt: Decimal
    realized_funding_usdt: Decimal = Decimal("0")
    liquidated: bool = False

    def notional_usdt(self, mark_price: Decimal) -> Decimal:
        return self.contracts * self.contract_value * self.contract_multiplier * mark_price

    def unrealized_pnl_usdt(self, mark_price: Decimal) -> Decimal:
        diff = mark_price - self.entry_price
        signed = diff if self.direction == "long" else -diff
        return self.contracts * self.contract_value * self.contract_multiplier * signed

    def equity_usdt(self, mark_price: Decimal) -> Decimal:
        return self.isolated_margin_usdt + self.realized_funding_usdt + self.unrealized_pnl_usdt(mark_price)


def parse_okx_contract_spec(payload: dict[str, Any]) -> OkxContractSpec:
    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"invalid OKX instruments response: {payload!r}")
    row = payload["data"][0]
    return OkxContractSpec(
        inst_id=str(row["instId"]),
        ct_val=_d(row["ctVal"]),
        ct_mult=_d(row["ctMult"]),
        lot_sz=_d(row["lotSz"]),
        min_sz=_d(row["minSz"]),
        max_lever=_d(row["lever"]),
        ct_type=str(row["ctType"]),
    )


def parse_okx_position_tiers(payload: dict[str, Any]) -> list[OkxPositionTier]:
    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"invalid OKX position-tiers response: {payload!r}")
    tiers: list[OkxPositionTier] = []
    for row in payload["data"]:
        tiers.append(OkxPositionTier(
            tier=str(row["tier"]),
            min_sz=_d(row["minSz"]),
            max_sz=_d(row["maxSz"]),
            mmr=_d(row["mmr"]),
            max_lever=_d(row["maxLever"]),
        ))
    return tiers


def parse_okx_perp_book(
    payload: dict[str, Any],
    *,
    inst_id: str,
    side: str,
    received_ts: Decimal,
) -> OkxPerpQuote:
    if side not in ("buy", "sell"):
        raise ValueError(f"invalid side: {side}")
    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"invalid OKX books response: {payload!r}")
    row = payload["data"][0]
    levels = row.get("asks" if side == "buy" else "bids") or []
    if not levels:
        raise ValueError(f"OKX books missing {side} levels for {inst_id}")
    top = levels[0]
    raw_ts = row["ts"]
    digest = _sha256_prefix({
        "instId": inst_id,
        "ts": raw_ts,
        "ask0": (row.get("asks") or [None])[0],
        "bid0": (row.get("bids") or [None])[0],
    })
    return OkxPerpQuote(
        inst_id=inst_id,
        side=side,
        price=_d(top[0]),
        available_contracts=_d(top[1]),
        book_version=f"{raw_ts}-{digest}",
        exchange_ts=_d(raw_ts) / Decimal("1000"),
        received_ts=received_ts,
        levels=tuple((_d(lvl[0]), _d(lvl[1])) for lvl in levels),
    )


def parse_okx_funding_rate_history(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse OKX funding-rate-history (realizedRate) sorted oldest-first."""
    if payload.get("code") != "0" or payload.get("data") is None:
        raise ValueError(f"invalid OKX funding-rate-history response: {payload!r}")
    out: list[dict[str, Any]] = []
    for row in payload["data"]:
        realized = row.get("realizedRate")
        if realized in (None, ""):
            continue
        out.append({
            "inst_id": str(row["instId"]),
            "funding_rate": _d(realized),
            "funding_time_ts": _d(row["fundingTime"]) / Decimal("1000"),
            "method": str(row.get("method", "current_period")),
        })
    out.sort(key=lambda x: x["funding_time_ts"])
    return out


def parse_okx_mark_price(payload: dict[str, Any]) -> tuple[Decimal, Decimal]:
    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"invalid OKX mark-price response: {payload!r}")
    row = payload["data"][0]
    return _d(row["markPx"]), _d(row["ts"]) / Decimal("1000")


def parse_okx_funding_rate(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("code") != "0" or not payload.get("data"):
        raise ValueError(f"invalid OKX funding-rate response: {payload!r}")
    row = payload["data"][0]
    return {
        "inst_id": str(row["instId"]),
        "funding_rate": _d(row["fundingRate"]),
        "funding_time_ts": _d(row["fundingTime"]) / Decimal("1000"),
        "next_funding_time_ts": _d(row["nextFundingTime"]) / Decimal("1000"),
        "exchange_ts": _d(row["ts"]) / Decimal("1000"),
    }


def select_position_tier(tiers: list[OkxPositionTier], contracts: Decimal) -> OkxPositionTier | None:
    for t in tiers:
        if t.min_sz <= contracts <= t.max_sz:
            return t
    return None


def open_isolated_perp_position(
    *,
    trade_exchange: str,
    spec: OkxContractSpec,
    quote: OkxPerpQuote,
    direction: str,
    requested_contracts: Decimal,
    leverage: Decimal,
    used_book_versions: set[str],
    available_cash_usdt: Decimal,
    max_lever_override: Decimal | None = None,
    decision_ts: Decimal | None = None,
) -> tuple[IsolatedPerpPosition, Decimal, dict[str, Any]]:
    """Open an isolated linear USDT perpetual position enforcing 5s quote age, 10% cap, lot step, and fees."""
    if trade_exchange not in ("okx_usdt_perp", "binance_usdt_perp"):
        raise ValueError(f"unsupported trade_exchange for OKX quote: {trade_exchange}")
    if direction not in ("long", "short"):
        raise ValueError(f"invalid direction: {direction}")
    expected_side = "buy" if direction == "long" else "sell"
    if quote.side != expected_side:
        raise ValueError(f"quote side {quote.side} mismatches direction {direction}")
    if quote.book_version in used_book_versions:
        raise ValueError(f"book_version already consumed: {quote.book_version}")

    # Enforce <= 5s quote age on BOTH exchange_ts and received_ts at entry
    if decision_ts is not None:
        dec = _d(decision_ts)
        ex_age = dec - quote.exchange_ts
        recv_age = dec - quote.received_ts
        if ex_age > MAX_ENTRY_QUOTE_AGE_SECONDS:
            raise ValueError(
                f"entry quote exchange_ts too old: age={ex_age}s > {MAX_ENTRY_QUOTE_AGE_SECONDS}s"
            )
        if recv_age > MAX_ENTRY_QUOTE_AGE_SECONDS:
            raise ValueError(
                f"entry quote received_ts too old: age={recv_age}s > {MAX_ENTRY_QUOTE_AGE_SECONDS}s"
            )
        if ex_age < Decimal("-0.05") or recv_age < Decimal("-0.05"):
            raise ValueError(
                f"entry quote timestamp in future relative to decision_ts: ex_age={ex_age}s recv_age={recv_age}s"
            )
    else:
        age = quote.received_ts - quote.exchange_ts
        if age > MAX_ENTRY_QUOTE_AGE_SECONDS:
            raise ValueError(
                f"entry quote exchange_ts older than received_ts by {age}s > {MAX_ENTRY_QUOTE_AGE_SECONDS}s"
            )

    max_lev = min(spec.max_lever, max_lever_override) if max_lever_override is not None else spec.max_lever
    if leverage <= Decimal("0") or leverage > max_lev:
        raise ValueError(f"leverage {leverage} outside (0, {max_lev}]")

    # 10% orderbook depth cap + contract lot step rounding down
    depth_cap = quote.available_contracts * Decimal("0.10")
    contracts = floor_to_step(min(requested_contracts, depth_cap), spec.lot_sz)
    if contracts < spec.min_sz:
        raise ValueError(f"floored contracts {contracts} < minSz {spec.min_sz}")

    notional = contracts * spec.ct_val * spec.ct_mult * quote.price
    initial_margin = notional / leverage
    taker_rate = TAKER_FEES[trade_exchange]
    fee = notional * taker_rate
    extra_cost = notional * EXTRA_ONE_WAY_COST_RATE
    total_required = initial_margin + fee + extra_cost
    if total_required > available_cash_usdt:
        raise ValueError(f"insufficient cash: required {total_required} > available {available_cash_usdt}")

    used_book_versions.add(quote.book_version)
    pos = IsolatedPerpPosition(
        trade_exchange=trade_exchange,
        quote_source="okx_usdt_perp",
        inst_id=spec.inst_id,
        direction=direction,
        contracts=contracts,
        entry_price=quote.price,
        contract_value=spec.ct_val,
        contract_multiplier=spec.ct_mult,
        leverage=leverage,
        max_leverage=max_lev,
        isolated_margin_usdt=initial_margin,
        entry_fee_usdt=fee,
        entry_extra_cost_usdt=extra_cost,
    )
    event = {
        "event_type": "PERP_OPEN",
        "trade_exchange": trade_exchange,
        "quote_source": "okx_usdt_perp",
        "rule_2_2_proxy": trade_exchange != "okx_usdt_perp",
        "inst_id": spec.inst_id,
        "direction": direction,
        "contracts": str(contracts),
        "entry_price": str(quote.price),
        "notional_usdt": str(notional),
        "initial_margin_usdt": str(initial_margin),
        "fee_rate": str(taker_rate),
        "fee_usdt": str(fee),
        "extra_cost_rate": str(EXTRA_ONE_WAY_COST_RATE),
        "extra_cost_usdt": str(extra_cost),
        "leverage": str(leverage),
        "max_leverage": str(max_lev),
        "book_version": quote.book_version,
        "exchange_ts": str(quote.exchange_ts),
        "received_ts": str(quote.received_ts),
    }
    return pos, available_cash_usdt - total_required, event


def apply_funding_settlement(
    pos: IsolatedPerpPosition,
    *,
    mark_price: Decimal,
    funding_rate: Decimal,
    settlement_ts: Decimal,
    source_ref: str,
) -> dict[str, Any]:
    """Apply funding settlement: long pays positive rate, short receives positive rate."""
    notional = pos.notional_usdt(mark_price)
    payment = notional * funding_rate
    signed_cashflow = -payment if pos.direction == "long" else payment
    pos.realized_funding_usdt += signed_cashflow
    return {
        "event_type": "PERP_FUNDING",
        "trade_exchange": pos.trade_exchange,
        "quote_source": pos.quote_source,
        "inst_id": pos.inst_id,
        "direction": pos.direction,
        "mark_price": str(mark_price),
        "notional_usdt": str(notional),
        "funding_rate": str(funding_rate),
        "funding_cashflow_usdt": str(signed_cashflow),
        "realized_funding_total_usdt": str(pos.realized_funding_usdt),
        "settlement_ts": str(settlement_ts),
        "source_ref": source_ref,
    }


def evaluate_margin_and_liquidation(
    pos: IsolatedPerpPosition,
    *,
    mark_price: Decimal,
    tiers: list[OkxPositionTier] | None = None,
    liquidation_fee_rate: Decimal | None = None,
) -> dict[str, Any]:
    """Check isolated margin equity vs maintenance margin + liquidation fee (official OKX tier first, else 2.5% fallback)."""
    notional = pos.notional_usdt(mark_price)
    tier = select_position_tier(tiers, pos.contracts) if tiers else None
    mm_info = compute_maintenance_margin_usdt(
        notional,
        official_mmr=tier.mmr if tier is not None else None,
        official_deduction_usdt=Decimal("0"),
    )
    mm_usdt: Decimal = mm_info["maintenance_margin_usdt"]  # type: ignore[assignment]
    liq_rate = liquidation_fee_rate if liquidation_fee_rate is not None else TAKER_FEES["okx_usdt_perp"]
    liq_fee_usdt = notional * liq_rate
    equity = pos.equity_usdt(mark_price)
    should_liquidate = equity <= (mm_usdt + liq_fee_usdt)
    return {
        "inst_id": pos.inst_id,
        "trade_exchange": pos.trade_exchange,
        "quote_source": pos.quote_source,
        "mark_price": str(mark_price),
        "notional_usdt": str(notional),
        "equity_usdt": str(equity),
        "maintenance_margin_usdt": str(mm_usdt),
        "liquidation_fee_rate": str(liq_rate),
        "liquidation_fee_usdt": str(liq_fee_usdt),
        "mmr": str(mm_info["mmr"]),
        "mmr_source_kind": mm_info["source_kind"],
        "mmr_note": mm_info["note"],
        "tier": tier.tier if tier is not None else None,
        "should_liquidate": should_liquidate,
    }


def liquidate_isolated_position(
    pos: IsolatedPerpPosition,
    *,
    mark_price: Decimal,
    liquidation_fee_rate: Decimal | None = None,
    tiers: list[OkxPositionTier] | None = None,
) -> dict[str, Any]:
    """Settle forced liquidation on isolated margin (cash returned cannot be negative)."""
    check = evaluate_margin_and_liquidation(pos, mark_price=mark_price, tiers=tiers)
    notional = pos.notional_usdt(mark_price)
    rate = liquidation_fee_rate if liquidation_fee_rate is not None else TAKER_FEES["okx_usdt_perp"]
    liq_fee = notional * rate
    equity = pos.equity_usdt(mark_price)
    returned_cash = max(Decimal("0"), equity - liq_fee)
    realized_loss = returned_cash - pos.isolated_margin_usdt
    pos.liquidated = True
    return {
        "event_type": "PERP_LIQUIDATION",
        "trade_exchange": pos.trade_exchange,
        "quote_source": pos.quote_source,
        "inst_id": pos.inst_id,
        "mark_price": str(mark_price),
        "equity_before_fee_usdt": str(equity),
        "maintenance_margin_usdt": check["maintenance_margin_usdt"],
        "mmr_source_kind": check["mmr_source_kind"],
        "mmr_note": check["mmr_note"],
        "liquidation_fee_rate": str(rate),
        "liquidation_fee_usdt": str(liq_fee),
        "returned_cash_usdt": str(returned_cash),
        "net_margin_pnl_usdt": str(realized_loss),
    }


def walk_perp_liquidation_value_usdt(
    pos: IsolatedPerpPosition,
    quote: OkxPerpQuote,
    *,
    lot_sz: Decimal = Decimal("0.01"),
) -> tuple[Decimal | None, Decimal, int, bool]:
    """Walk orderbook levels (10% cap each) to compute net liquidation equity of pos.

    Returns (net_equity_usdt_or_none, vwap_price, levels_used, fully_covered).
    Never substitutes entry_price when depth is insufficient or quote is missing.
    """
    levels = quote.levels if quote.levels else ((quote.price, quote.available_contracts),)
    remaining = pos.contracts
    notional_total = Decimal("0")
    filled = Decimal("0")
    levels_used = 0
    for lvl_price, lvl_qty in levels:
        if remaining <= Decimal("0"):
            break
        if lvl_price <= Decimal("0") or lvl_qty <= Decimal("0"):
            continue
        cap = floor_to_step(lvl_qty * Decimal("0.10"), lot_sz)
        if cap <= Decimal("0"):
            continue
        take = floor_to_step(min(remaining, cap), lot_sz)
        if take <= Decimal("0"):
            continue
        notional_total += take * pos.contract_value * pos.contract_multiplier * lvl_price
        filled += take
        remaining -= take
        levels_used += 1
    if filled <= Decimal("0") or remaining > Decimal("0"):
        return None, Decimal("0"), levels_used, False
    vwap = notional_total / (filled * pos.contract_value * pos.contract_multiplier)
    taker_rate = TAKER_FEES[pos.trade_exchange]
    close_fee = notional_total * taker_rate
    close_extra = notional_total * EXTRA_ONE_WAY_COST_RATE
    price_diff = vwap - pos.entry_price
    signed_diff = price_diff if pos.direction == "long" else -price_diff
    gross_pnl = filled * pos.contract_value * pos.contract_multiplier * signed_diff
    net_equity = max(
        Decimal("0"),
        pos.isolated_margin_usdt + pos.realized_funding_usdt + gross_pnl - close_fee - close_extra,
    )
    return net_equity, vwap, levels_used, True


def close_isolated_perp_position(
    pos: IsolatedPerpPosition,
    *,
    quote: OkxPerpQuote,
    used_book_versions: set[str],
    tiers: list[OkxPositionTier] | None = None,
    lot_sz: Decimal = Decimal("0.01"),
    decision_ts: Decimal | None = None,
) -> tuple[Decimal, dict[str, Any]]:
    """Close (fully or partially) an isolated USDT perp using multi-level 10%-per-level taker quotes.

    Does NOT reject exits on 5s quote age (records quote_age_seconds instead).
    If total 10% capacity across levels < pos.contracts, closes the fillable portion and
    mutates `pos` pro-rata so the remaining contracts stay open for the next quote.
    """
    if pos.liquidated:
        raise ValueError(f"position already liquidated: {pos.inst_id}")
    expected_side = "sell" if pos.direction == "long" else "buy"
    if quote.side != expected_side:
        raise ValueError(f"quote side {quote.side} mismatches close for {pos.direction}")
    if quote.book_version in used_book_versions:
        raise ValueError(f"book_version already consumed: {quote.book_version}")

    levels = quote.levels if quote.levels else ((quote.price, quote.available_contracts),)
    remaining_to_close = pos.contracts
    notional_total = Decimal("0")
    closed_contracts = Decimal("0")
    levels_used = 0
    for lvl_price, lvl_qty in levels:
        if remaining_to_close <= Decimal("0"):
            break
        if lvl_price <= Decimal("0") or lvl_qty <= Decimal("0"):
            continue
        cap = floor_to_step(lvl_qty * Decimal("0.10"), lot_sz)
        if cap <= Decimal("0"):
            continue
        take = floor_to_step(min(remaining_to_close, cap), lot_sz)
        if take <= Decimal("0"):
            continue
        notional_total += take * pos.contract_value * pos.contract_multiplier * lvl_price
        closed_contracts += take
        remaining_to_close -= take
        levels_used += 1

    if closed_contracts <= Decimal("0"):
        raise ValueError(
            f"zero fillable close contracts on {quote.inst_id} under 10% multi-level cap"
        )

    used_book_versions.add(quote.book_version)
    frac = closed_contracts / pos.contracts
    vwap = notional_total / (closed_contracts * pos.contract_value * pos.contract_multiplier)
    taker_rate = TAKER_FEES[pos.trade_exchange]
    close_fee = notional_total * taker_rate
    close_extra = notional_total * EXTRA_ONE_WAY_COST_RATE

    # Pro-rata slice of isolated margin, entry fees, and realized funding for the closed portion
    margin_slice = pos.isolated_margin_usdt * frac
    entry_fee_slice = pos.entry_fee_usdt * frac
    entry_extra_slice = pos.entry_extra_cost_usdt * frac
    funding_slice = pos.realized_funding_usdt * frac

    price_diff = vwap - pos.entry_price
    signed_diff = price_diff if pos.direction == "long" else -price_diff
    gross_pnl = closed_contracts * pos.contract_value * pos.contract_multiplier * signed_diff
    raw_return = margin_slice + funding_slice + gross_pnl - close_fee - close_extra
    returned_cash = max(Decimal("0"), raw_return)
    net_pnl = returned_cash - margin_slice - entry_fee_slice - entry_extra_slice

    tier = select_position_tier(tiers, closed_contracts) if tiers else None
    remaining_contracts = pos.contracts - closed_contracts
    partial_close = remaining_contracts > Decimal("0")
    if partial_close:
        pos.contracts = remaining_contracts
        pos.isolated_margin_usdt -= margin_slice
        pos.entry_fee_usdt -= entry_fee_slice
        pos.entry_extra_cost_usdt -= entry_extra_slice
        pos.realized_funding_usdt -= funding_slice

    ref_ts = _d(decision_ts) if decision_ts is not None else quote.received_ts
    quote_age_s = ref_ts - quote.exchange_ts

    event = {
        "event_type": "PERP_CLOSE",
        "trade_exchange": pos.trade_exchange,
        "quote_source": pos.quote_source,
        "rule_2_2_proxy": pos.trade_exchange != "okx_usdt_perp",
        "inst_id": pos.inst_id,
        "direction": pos.direction,
        "contracts": str(closed_contracts),
        "closed_contracts": str(closed_contracts),
        "remaining_contracts": str(remaining_contracts),
        "partial_close": partial_close,
        "levels_used": levels_used,
        "entry_price": str(pos.entry_price),
        "exit_price": str(vwap),
        "notional_usdt": str(notional_total),
        "gross_pnl_usdt": str(gross_pnl),
        "realized_funding_usdt": str(funding_slice),
        "close_fee_rate": str(taker_rate),
        "close_fee_usdt": str(close_fee),
        "close_extra_cost_rate": str(EXTRA_ONE_WAY_COST_RATE),
        "close_extra_cost_usdt": str(close_extra),
        "returned_cash_usdt": str(returned_cash),
        "net_pnl_after_all_costs_usdt": str(net_pnl),
        "tier": tier.tier if tier is not None else None,
        "book_version": quote.book_version,
        "exchange_ts": str(quote.exchange_ts),
        "received_ts": str(quote.received_ts),
        "quote_age_seconds": str(quote_age_s),
    }
    return returned_cash, event


def fetch_okx_perp_bundle(
    inst_id: str = "BTC-USDT-SWAP",
    *,
    uly: str = "BTC-USDT",
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    http_get: HttpGetJson = default_http_get_json,
) -> dict[str, Any]:
    """Fetch live OKX perpetual spec, position tiers, mark price, funding rate + realized history, and 5-level book."""
    spec_p = http_get(f"{OKX_INSTRUMENTS_URL}?{urllib.parse.urlencode({'instType': 'SWAP', 'instId': inst_id})}", timeout)
    tiers_p = http_get(f"{OKX_POSITION_TIERS_URL}?{urllib.parse.urlencode({'instType': 'SWAP', 'tdMode': 'isolated', 'uly': uly})}", timeout)
    mark_p = http_get(f"{OKX_MARK_PRICE_URL}?{urllib.parse.urlencode({'instType': 'SWAP', 'instId': inst_id})}", timeout)
    fund_p = http_get(f"{OKX_FUNDING_RATE_URL}?{urllib.parse.urlencode({'instId': inst_id})}", timeout)
    fund_hist_p = http_get(f"{OKX_FUNDING_RATE_HISTORY_URL}?{urllib.parse.urlencode({'instId': inst_id, 'limit': '20'})}", timeout)
    book_p = http_get(f"{OKX_BOOKS_URL}?{urllib.parse.urlencode({'instId': inst_id, 'sz': '5'})}", timeout)
    recv = _now_decimal()
    mark_px, mark_ts = parse_okx_mark_price(mark_p)
    return {
        "spec": parse_okx_contract_spec(spec_p),
        "tiers": parse_okx_position_tiers(tiers_p),
        "mark_price": mark_px,
        "mark_ts": mark_ts,
        "funding": parse_okx_funding_rate(fund_p),
        "funding_history": parse_okx_funding_rate_history(fund_hist_p),
        "buy_quote": parse_okx_perp_book(book_p, inst_id=inst_id, side="buy", received_ts=recv),
        "sell_quote": parse_okx_perp_book(book_p, inst_id=inst_id, side="sell", received_ts=recv),
    }
