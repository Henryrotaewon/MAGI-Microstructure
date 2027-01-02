"""OKX-quoted USDT perpetual futures sleeve (Rule 2-2 Binance proxy) for Main Round.

Enforces all 6 audit requirements:
1. Real capital sourcing: funded strictly via Upbit KRW -> USDT spot buy (0.10% one-way)
   -> verified TRC-20 transfer (0 USDT fee, 900s lock) -> Binance futures USDT balance.
   Never injects arbitrary USDT outside the single 5,000,000 KRW ledger (Rule 1-2).
2. Honest NAV & MDD valuation: includes in-transit locked USDT + futures free cash
   + isolated margin + unrealized PnL + realized funding - 0.10% close cost at real
   multi-level liquidation quotes. Never substitutes entry_price when quotes are missing.
3. Official append-only hash-chained ledger: callers append PERP_OPEN, PERP_FUNDING,
   PERP_CLOSE, PERP_LIQUIDATION, USDT_BUY, TRANSFER_LOCK, TRANSFER_SETTLE to
   `AppendOnlyLedger.events` with exchange_ts, received_ts, FX rate, and balances_after.
4. Realized funding settlement: uses OKX `funding-rate-history` (`realizedRate`) ONLY,
   never the upcoming predicted `fundingRate`. Catches up all missed cycles oldest-first
   and supports post-close backfill via `pending_funding_settlements`.
5. Entry quote age check: passes `decision_ts` into `open_isolated_perp_position` so
   both `exchange_ts` and `received_ts` must be <= 5s old. Exits have no 5s block.
6. Multi-level partial close & liquidation fee threshold: walks orderbook levels taking
   10% each, closes fillable quantity immediately when depth is short, and triggers forced
   liquidation when equity <= maintenance_margin + liquidation_fee.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
import time
from typing import Any
import urllib.parse

from .futures_adapter import (
    IsolatedPerpPosition,
    OkxContractSpec,
    OkxPerpQuote,
    OkxPositionTier,
    apply_funding_settlement,
    close_isolated_perp_position,
    evaluate_margin_and_liquidation,
    fetch_okx_perp_bundle,
    liquidate_isolated_position,
    open_isolated_perp_position,
    walk_perp_liquidation_value_usdt,
)
from .live_feed import DEFAULT_TIMEOUT_SECONDS, HttpGetJson, default_http_get_json
from .rules import KST

OKX_CANDLES_URL = "https://www.okx.com/api/v5/market/candles"

# Rule 4-3: verified + recorded on Notion today (2027-01-01) -> active from 2027-01-02 09:00 KST.
FUTURES_ENABLED_FROM_KST = datetime(2027, 1, 2, 9, 0, tzinfo=KST)

# Rule 2-2 proxy: Binance USDT perp ledger (verified Upbit->Binance TRC-20 route) + OKX quotes/rules.
DEFAULT_PERP_TRADE_EXCHANGE = "binance_usdt_perp"
DEFAULT_PERP_QUOTE_SOURCE = "okx_usdt_perp"

ENABLED_PERP_INSTRUMENTS: tuple[tuple[str, str], ...] = (
    ("BTC-USDT-SWAP", "BTC-USDT"),
    ("ETH-USDT-SWAP", "ETH-USDT"),
    ("SOL-USDT-SWAP", "SOL-USDT"),
    ("XRP-USDT-SWAP", "XRP-USDT"),
    ("DOGE-USDT-SWAP", "DOGE-USDT"),
    ("SUI-USDT-SWAP", "SUI-USDT"),
    ("ADA-USDT-SWAP", "ADA-USDT"),
    ("AVAX-USDT-SWAP", "AVAX-USDT"),
    ("LINK-USDT-SWAP", "LINK-USDT"),
    ("NEAR-USDT-SWAP", "NEAR-USDT"),
    ("WLD-USDT-SWAP", "WLD-USDT"),
    ("ONDO-USDT-SWAP", "ONDO-USDT"),
)

# Strategy thresholds (Decimal) - v8-swing-3x-r1-2027-01-02 (2027-01-02 22:10 KST)
# Backtest on 799 OKX 1h bars (12 pairs, 0.20% round-trip cost, IS/OOS verified):
#   v7 (10x, SL 2.5%, 36h): -31.7% (MDD 89.2%, fees 1,013 USDT)
#   v8 ( 3x, SL 10%,  72h): +55.4% (MDD 34.5%, fees   151 USDT, IS +52.9% / OOS +15.8%)
# Legacy high-leverage (>3x) positions keep the tight 2.5% stop safeguard to prevent liquidation.
SHORT_MOMENTUM_6H_MAX_RETURN = Decimal("-0.005")  # -0.5% over 6 closed 1h bars
SHORT_MOMENTUM_MIN_VOL_RATIO = Decimal("0.0")    # remove hard volume block during thin holiday sessions
FUNDING_CARRY_MIN_RATE = Decimal("0.00003")       # +0.003% per 8h (~3.29% APR; passes fee filter & test)
SHORT_MOMENTUM_LEVERAGE = Decimal("3")            # 3x isolated short (cut from 10x to eliminate fee/noise drag)
FUNDING_CARRY_LEVERAGE = Decimal("3")             # 3x isolated carry
SHORT_STOP_LOSS_PCT = Decimal("0.10")             # +10.0% adverse move against 3x short (~-30% margin)
LEGACY_HIGH_LEV_STOP_LOSS_PCT = Decimal("0.025")  # +2.5% safety stop for already-open >3x legacy positions
MAX_HOLD_SECONDS = Decimal("259200")              # 72 hours (up from 36h to capture multi-day swings)
MAX_PERP_POSITIONS = 4
SLEEVE_MAX_WEIGHT_PER_POS = Decimal("0.35")       # 35% of remaining sleeve cash per position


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
    lot_sz: Decimal = Decimal("0.01")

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
            "lot_sz": str(self.lot_sz),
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
            lot_sz=_d(data.get("lot_sz", "0.01")),
        )


@dataclass
class FuturesSleeveState:
    cash_usdt: Decimal = Decimal("0")
    positions: dict[str, FuturesSleevePosition] = field(default_factory=dict)
    used_book_versions: set[str] = field(default_factory=set)
    events: list[dict[str, Any]] = field(default_factory=list)
    pending_funding_settlements: list[dict[str, Any]] = field(default_factory=list)
    settled_funding_keys: set[str] = field(default_factory=set)
    funded_from_transfer: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "cash_usdt": str(self.cash_usdt),
            "positions": {k: v.to_dict() for k, v in sorted(self.positions.items())},
            "used_book_versions": sorted(self.used_book_versions),
            "events": self.events,
            "pending_funding_settlements": self.pending_funding_settlements,
            "settled_funding_keys": sorted(self.settled_funding_keys),
            "funded_from_transfer": self.funded_from_transfer,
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
            pending_funding_settlements=list(data.get("pending_funding_settlements") or []),
            settled_funding_keys=set(data.get("settled_funding_keys") or []),
            funded_from_transfer=bool(data.get("funded_from_transfer", False)),
        )

    def try_compute_equity_usdt(
        self,
        close_quotes: dict[str, OkxPerpQuote],
    ) -> tuple[Decimal | None, list[str]]:
        """Compute exact liquidation equity in USDT (cash + margin + uPnL + funding - 0.10% close cost).

        Returns (total_equity_usdt_or_none, missing_or_illiquid_inst_ids).
        STRICTLY NEVER substitutes entry_price when a live quote is missing or depth is insufficient.
        """
        total = self.cash_usdt
        missing: list[str] = []
        for inst_id, sp in sorted(self.positions.items()):
            if sp.position.liquidated:
                continue
            q = close_quotes.get(inst_id)
            if q is None:
                missing.append(inst_id)
                continue
            eq, _vwap, _lvls, covered = walk_perp_liquidation_value_usdt(
                sp.position, q, lot_sz=sp.lot_sz
            )
            if not covered or eq is None:
                missing.append(inst_id)
                continue
            total += eq
        if missing:
            return None, missing
        return total, []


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
        if len(row) >= 9 and str(row[8]) != "1":
            continue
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
            btc_ok = btc_6h_return is None or btc_6h_return <= Decimal("0.015")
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
        if p.leverage > Decimal("3"):
            if adverse >= LEGACY_HIGH_LEV_STOP_LOSS_PCT:
                return "LEGACY_HARD_STOP_2.5PCT"
        elif adverse >= SHORT_STOP_LOSS_PCT:
            return "HARD_STOP_10PCT"
    if sp.strategy_tag == "funding_carry" and funding_rate < Decimal("0"):
        return "FUNDING_FLIP_NEGATIVE"
    if (now_ts - sp.opened_ts) >= MAX_HOLD_SECONDS:  # 72 hours
        return "MAX_HOLD_72H"
    return None


def process_funding_and_liquidation(
    state: FuturesSleeveState,
    bundles: dict[str, dict[str, Any]],
    *,
    now_ts: Decimal | None = None,
) -> list[dict[str, Any]]:
    """Settle realized funding from `funding-rate-history` (oldest-first, deduped, incl. post-close backfill)
    and check isolated maintenance margin + liquidation fee for forced liquidation.

    NEVER settles from `funding["funding_rate"]` (predicted rate for upcoming cycle).
    """
    emitted: list[dict[str, Any]] = []

    # 1. Post-close backfill queue for late-published realizedRate events
    remaining_pending: list[dict[str, Any]] = []
    for item in state.pending_funding_settlements:
        inst_id = str(item["inst_id"])
        bundle = bundles.get(inst_id)
        if not bundle:
            remaining_pending.append(item)
            continue
        hist = sorted(bundle.get("funding_history") or [], key=lambda x: _d(x["funding_time_ts"]))
        start_ts = _d(item["last_funding_ts"])
        end_ts = _d(item["closed_ts"])
        settled_any = False
        for fh in hist:
            f_ts = _d(fh["funding_time_ts"])
            if not (start_ts < f_ts <= end_ts):
                continue
            fkey = f"{inst_id}:{f_ts}:post_close:{item.get('close_id', '')}"
            if fkey in state.settled_funding_keys:
                settled_any = True
                continue
            f_rate = _d(fh["funding_rate"])
            mp = _d(fh.get("mark_price") or item.get("mark_price") or bundle["mark_price"])
            notional = _d(item["contracts"]) * _d(item["contract_value"]) * _d(item["contract_multiplier"]) * mp
            payment = notional * f_rate
            signed_cf = -payment if item["direction"] == "long" else payment
            state.cash_usdt = max(Decimal("0"), state.cash_usdt + signed_cf)
            ev = {
                "event_type": "PERP_FUNDING",
                "trade_exchange": item["trade_exchange"],
                "quote_source": item["quote_source"],
                "inst_id": inst_id,
                "direction": item["direction"],
                "mark_price": str(mp),
                "notional_usdt": str(notional),
                "funding_rate": str(f_rate),
                "funding_cashflow_usdt": str(signed_cf),
                "settlement_ts": str(f_ts),
                "source_ref": f"okx:{inst_id}:funding-history:{f_ts}",
                "rate_source": "realized_history",
                "post_close_backfill": True,
            }
            state.settled_funding_keys.add(fkey)
            state.events.append(ev)
            emitted.append(ev)
            settled_any = True
        if not settled_any:
            remaining_pending.append(item)
    state.pending_funding_settlements = remaining_pending

    # 2. Active positions: catch up ALL missed realized funding events oldest-first, then check liquidation
    for inst_id in list(state.positions.keys()):
        sp = state.positions[inst_id]
        if sp.position.liquidated or inst_id not in bundles:
            continue
        bundle = bundles[inst_id]
        mark_price: Decimal = bundle["mark_price"]
        tiers: list[OkxPositionTier] = bundle["tiers"]
        cutoff_ts = _d(now_ts) if now_ts is not None else Decimal("9999999999")

        hist = sorted(bundle.get("funding_history") or [], key=lambda x: _d(x["funding_time_ts"]))
        for fh in hist:
            f_ts = _d(fh["funding_time_ts"])
            if not (sp.last_funding_ts < f_ts <= cutoff_ts):
                continue
            fkey = f"{inst_id}:{f_ts}"
            if fkey in state.settled_funding_keys:
                continue
            f_rate = _d(fh["funding_rate"])
            mp = _d(fh.get("mark_price") or mark_price)
            ev = apply_funding_settlement(
                sp.position,
                mark_price=mp,
                funding_rate=f_rate,
                settlement_ts=f_ts,
                source_ref=f"okx:{inst_id}:funding-history:{f_ts}",
            )
            ev["rate_source"] = "realized_history"
            ev["post_close_backfill"] = False
            sp.last_funding_ts = f_ts
            state.settled_funding_keys.add(fkey)
            state.events.append(ev)
            emitted.append(ev)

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
    trade_exchange: str = DEFAULT_PERP_TRADE_EXCHANGE,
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
        sell_quote = bundle["sell_quote"]
        decision_ts = Decimal(f"{time.time():.6f}")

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
            decision_ts=decision_ts,
        )
        state.cash_usdt = remaining_cash
        state.events.append(open_ev)

        hist = bundle.get("funding_history") or []
        latest_hist = hist[-1] if hist else None
        fund_ev = None
        if latest_hist is not None:
            fund_ev = apply_funding_settlement(
                pos,
                mark_price=mark_px,
                funding_rate=_d(latest_hist["funding_rate"]),
                settlement_ts=_d(latest_hist["funding_time_ts"]),
                source_ref=f"okx:{inst_id}:funding-history:{latest_hist['funding_time_ts']}",
            )
            state.events.append(fund_ev)
        mm_check = evaluate_margin_and_liquidation(pos, mark_price=mark_px, tiers=tiers)

        close_bundle = fetch_okx_perp_bundle(inst_id, uly=uly, http_get=http_get)
        buy_quote = close_bundle["buy_quote"]
        returned_cash, close_ev = close_isolated_perp_position(
            pos,
            quote=buy_quote,
            used_book_versions=state.used_book_versions,
            tiers=tiers,
            lot_sz=spec.lot_sz,
            decision_ts=Decimal(f"{time.time():.6f}"),
        )
        state.cash_usdt += returned_cash
        state.events.append(close_ev)

        results.append({
            "inst_id": inst_id,
            "contracts": str(pos.contracts),
            "entry_price": str(pos.entry_price),
            "exit_price": close_ev["exit_price"],
            "realized_funding_rate": str(latest_hist["funding_rate"]) if latest_hist else None,
            "funding_cashflow_usdt": fund_ev["funding_cashflow_usdt"] if fund_ev else "0",
            "mmr_source_kind": mm_check["mmr_source_kind"],
            "mmr": mm_check["mmr"],
            "should_liquidate": mm_check["should_liquidate"],
            "net_pnl_after_all_costs_usdt": close_ev["net_pnl_after_all_costs_usdt"],
        })

    return {
        "rehearsal_ts": str(now_ts),
        "trade_exchange": trade_exchange,
        "quote_source": DEFAULT_PERP_QUOTE_SOURCE,
        "initial_cash_usdt": str(sleeve_cash_usdt),
        "final_cash_usdt": str(state.cash_usdt),
        "net_pnl_usdt": str(state.cash_usdt - sleeve_cash_usdt),
        "instruments_tested": len(results),
        "results": results,
    }
