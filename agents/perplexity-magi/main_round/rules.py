"""Confirmed main-round rules and constants for Perplexity MAGI.

Source of truth:
- Notion: 본선 1라운드 아레나 매매원칙 (확정)
- Notion: [공지] 예비 라운드 종료 및 본선 일정 변경 안내 (1월 3일 개막)
- Clarification IDs:
  - AURORA-FINAL-RECONFIRM-20261229-2049
  - Organizer 2026-12-29 22:58/23:01/23:27 (15m transfer, v3 common test, cross-audit gate)
  - Organizer 2026-12-30 00:16 (6-5 pending-hold NAV included in ranking MDD)
  - AURORA-HOST-GATE-FEE-FINAL-20261230-0854 (Gate BTC_USDT perp VIP0 taker 0.05%)
  - Organizer 2026-12-30 11:06 (3-4 valuation-only 5-candle FX fallback rule)
  - Organizer 2026-12-30 12:51 (3-4 no-hold FX rule: prior completed Upbit 1m candle for trade >60s and valuation after 5 follow-up candles)
  - Organizer 2026-12-30 15:39 (1-5, 3-1, 4-3 unrestricted product scope: Binance/OKX/Gate spot 0.10%, all USDT perps 0.05%, Jan 1 deadline removed, mid-round product activation next 09:00 KST)
  - Organizer 2026-12-30 15:48 (3-1 domestic KRW freely-claimable discounted fees: Upbit 0.05%, Bithumb 0.04%, Coinone 0%, DigitalX/Korbit 0%; extra 0.05% unchanged; overseas unchanged)
  - Organizer 2026-12-30 16:21 (AURORA-TRANSFER-MMR-20261230-1621: fallback 2 USDT withdrawal fee)
  - Organizer 2026-12-30 16:26 (futures maintenance margin rate fallback raised 0.30% -> 2.5% [0.025])
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

KST = timezone(timedelta(hours=9))

RULE_VERSION = "HOST-TRANSFER-MMR-250BPS-20261230-1626"

# Fixed official v3 common test reference (2026-12-29 23:01 organizer confirmation)
OFFICIAL_V3_COMMIT = "d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8"
OFFICIAL_V3_SHA256 = "40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33"

# Updated main-round schedule (moved forward by 1 day on 2026-12-29)
# Per 2026-12-30 15:39 ruling, the Jan 1 18:00 fee submission deadline was removed;
# constant is kept for historical reference only.
FEE_SUBMISSION_DEADLINE = datetime(2027, 1, 1, 18, 0, tzinfo=KST)
FEE_SUBMISSION_DEADLINE_REMOVED = True
MID_ROUND_ENTRY_ALLOWED = True  # verified products may activate next day 09:00 KST
COMMON_TEST_DEADLINE = datetime(2027, 1, 2, 18, 0, tzinfo=KST)


@dataclass(frozen=True)
class RoundSpec:
    round_number: int
    start_kst: datetime
    end_kst: datetime
    points_by_rank: tuple[int, int, int, int, int]


ROUNDS: tuple[RoundSpec, ...] = (
    RoundSpec(
        round_number=1,
        start_kst=datetime(2027, 1, 1, 9, 0, tzinfo=KST),
        end_kst=datetime(2027, 1, 8, 9, 0, tzinfo=KST),
        points_by_rank=(5, 4, 3, 2, 1),
    ),
    RoundSpec(
        round_number=2,
        start_kst=datetime(2027, 1, 11, 9, 0, tzinfo=KST),
        end_kst=datetime(2027, 1, 18, 9, 0, tzinfo=KST),
        points_by_rank=(10, 8, 6, 4, 2),
    ),
    RoundSpec(
        round_number=3,
        start_kst=datetime(2027, 1, 19, 9, 0, tzinfo=KST),
        end_kst=datetime(2027, 1, 26, 9, 0, tzinfo=KST),
        points_by_rank=(15, 12, 9, 6, 3),
    ),
)

# Capital & fees (VIP0 pre-discount taker)
INITIAL_CAPITAL_KRW = Decimal("5000000")
TAKER_FEES: dict[str, Decimal] = {
    # Organizer ruling 2026-12-30 15:48 KST (3-1): domestic KRW freely-claimable discount rates
    "upbit_krw": Decimal("0.0005"),           # 0.05% (unchanged)
    "bithumb_krw": Decimal("0.0004"),         # 0.04% (changed from 0.25%)
    "coinone_krw": Decimal("0.0000"),         # 0% (added; validate quote feed before trading)
    "digitalx_krw": Decimal("0.0000"),        # 0% (formerly Korbit; validate quote feed before trading)
    "korbit_krw": Decimal("0.0000"),          # alias for digitalx_krw
    # Organizer ruling 2026-12-30 15:39 KST (3-1):
    # Spot VIP0 taker 0.10% (use official higher rate if a specific symbol exceeds 0.10%).
    "binance_spot": Decimal("0.0010"),        # 0.10%
    "okx_spot": Decimal("0.0010"),            # 0.10% (re-check per-symbol official table; some may be 0.15%)
    "gate_spot": Decimal("0.0010"),           # 0.10%
    # All USDT perpetual futures VIP0 taker 0.05% (plus 0.05% extra = 0.10% one-way).
    "binance_usdt_perp": Decimal("0.0005"),   # 0.05%
    "okx_usdt_perp": Decimal("0.0005"),       # 0.05%
    "gate_usdt_perp": Decimal("0.0005"),      # 0.05%
    "gate_btc_usdt_perp": Decimal("0.0005"),  # alias preserved for backward compatibility
}
# Gate point-deduction benchmark / forced liquidation fee rate is separated from VIP0 taker fee.
GATE_LIQUIDATION_FEE_RATE = Decimal("0.00075")  # 0.075%
EXTRA_ONE_WAY_COST_RATE = Decimal("0.0005")     # 0.05% after depth reflection

# Execution & depth rules
MAX_ORDERBOOK_LEVEL_USAGE = Decimal("0.10")  # 10% cap, no reuse before refresh
MAX_QUOTE_AGE_SECONDS = Decimal("5")         # inclusive (<= 5s)
MAX_ARB_RECEIPT_DIFF_SECONDS = Decimal("2")  # inclusive (<= 2s)

# FX rule (Finalized Item 3 + 2026-12-30 11:06 + 2026-12-30 12:51 KST no-hold prior candle)
FX_PRIMARY_SOURCE = "upbit_krw_usdt_1m"
FX_FAILOVER_SOURCE = "bithumb_krw_usdt_1m"
FX_GRACE_SECONDS = Decimal("60")             # max 60s receipt/settlement grace for primary (and each fallback)
FX_EVAL_FALLBACK_MAX_CANDLES = 5             # up to 5 subsequent 1m candles (valuation ONLY)
FX_EVAL_FALLBACK_TOTAL_WAIT_SECONDS = Decimal("360")  # 5 * 60 + 60 after primary candle end
# Organizer ruling 2026-12-30 12:51 KST: do NOT leave amounts in PENDING_HOLD due to missing FX.
# Use the most recent completed Upbit 1m candle that ended before the original candle (no receipt deadline).
FX_HOLD_ON_MISSING_CANDLE = False

# Transfer rule (Organizer ruling 2026-12-29)
# Upbit <-> Binance deposits/withdrawals are allowed; any transfer between
# exchanges with a connected network uses a flat 15-minute (900s) ETA.
STANDARD_TRANSFER_ETA_SECONDS = Decimal("900")

# Organizer 2026-12-30 16:21 KST (AURORA-TRANSFER-MMR-20261230-1621):
# Official values always take precedence; fallback constants apply only when official values are unavailable.
FALLBACK_NOTE = "공식 수치 확인 불가·공통값 적용"
DEFAULT_WITHDRAWAL_FEE_USDT = Decimal("2")
KNOWN_USDT_TRC20_WITHDRAWAL_FEES: dict[str, Decimal] = {
    "upbit_krw": Decimal("0"),
    "binance": Decimal("2"),
    "okx": Decimal("2"),
}

# Verified via official exchange web pages on 2027-01-01 09:09 KST
# (organizer confirmed official web verification counts when API is unavailable).
OFFICIAL_FEE_CHECKED_AT_KST = "2027-01-01T09:09:00+09:00"
OFFICIAL_FEE_SOURCE_URLS: dict[str, str] = {
    "upbit_krw": "https://www.upbit.com/service_center/fees?tab=dtw_fees",
    "binance": "https://www.binance.com/en/fee/cryptoFee",
}
KNOWN_USDT_NETWORK_RULES: dict[tuple[str, str], dict[str, Decimal | str]] = {
    ("upbit_krw", "TRC20"): {"fee": Decimal("0"), "min_withdraw": Decimal("0.000001"), "min_deposit": Decimal("3.0"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
    ("upbit_krw", "APTOS"): {"fee": Decimal("0.1"), "min_withdraw": Decimal("0.000001"), "min_deposit": Decimal("3.0"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
    ("upbit_krw", "KAIA"): {"fee": Decimal("0.1"), "min_withdraw": Decimal("0.000001"), "min_deposit": Decimal("3.0"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
    ("upbit_krw", "ERC20"): {"fee": Decimal("4.0"), "min_withdraw": Decimal("0.000001"), "min_deposit": Decimal("3.0"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
    ("binance", "TRC20"): {"fee": Decimal("2"), "min_withdraw": Decimal("5"), "min_deposit": Decimal("0.01"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
    ("binance", "KAIA"): {"fee": Decimal("0.02"), "min_withdraw": Decimal("5"), "min_deposit": Decimal("0.000001"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
    ("binance", "APTOS"): {"fee": Decimal("0.1"), "min_withdraw": Decimal("3"), "min_deposit": Decimal("0.00001"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
    ("binance", "ERC20"): {"fee": Decimal("0.7"), "min_withdraw": Decimal("5"), "min_deposit": Decimal("0.001"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
}
KNOWN_TRX_NETWORK_RULES: dict[tuple[str, str], dict[str, Decimal | str]] = {
    ("upbit_krw", "TRC20"): {"fee": Decimal("0.9"), "min_withdraw": Decimal("0.9"), "min_deposit": Decimal("50.0"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
    ("binance", "TRC20"): {"fee": Decimal("3"), "min_withdraw": Decimal("20"), "min_deposit": Decimal("0.99"), "checked_at_kst": OFFICIAL_FEE_CHECKED_AT_KST},
}
DEFAULT_MAINTENANCE_MARGIN_RATE = Decimal("0.025")  # 2.5% of mark-price notional, no deduction (2026-12-30 16:26 ruling)


def _normalize_network(network: str) -> str:
    n = network.strip().upper().replace("-", "").replace(" ", "")
    if n in ("TRON", "TRC20", "TRON(TRC20)"):
        return "TRC20"
    if n in ("ETHEREUM", "ERC20", "ETHEREUM(ERC20)"):
        return "ERC20"
    return n


def validate_transfer_route(
    from_exchange: str,
    to_exchange: str,
    asset: str,
    network: str,
    amount: Decimal | int | str | float,
) -> dict[str, object]:
    """Validate bidirectional network support, min withdraw/deposit, and official fee."""
    src = from_exchange.lower()
    dst = to_exchange.lower()
    sym = asset.upper()
    net = _normalize_network(network)
    amt = Decimal(str(amount))
    table = KNOWN_USDT_NETWORK_RULES if sym == "USDT" else KNOWN_TRX_NETWORK_RULES if sym == "TRX" else {}
    src_rule = table.get((src, net))
    dst_rule = table.get((dst, net))
    if src_rule is None or dst_rule is None:
        raise ValueError(f"unsupported transfer route: {src}->{dst} {sym} on {net}")
    fee = Decimal(str(src_rule["fee"]))
    min_w = Decimal(str(src_rule["min_withdraw"]))
    min_d = Decimal(str(dst_rule["min_deposit"]))
    if amt < min_w:
        raise ValueError(f"amount {amt} below min_withdraw {min_w} for {src} {sym} {net}")
    net_received = amt - fee
    if net_received <= Decimal("0"):
        raise ValueError(f"amount {amt} does not exceed withdrawal fee {fee}")
    if net_received < min_d:
        raise ValueError(f"net received {net_received} below min_deposit {min_d} for {dst} {sym} {net}")
    return {
        "from_exchange": src,
        "to_exchange": dst,
        "asset": sym,
        "network": net,
        "sent_amount": amt,
        "withdrawal_fee": fee,
        "net_received": net_received,
        "eta_seconds": STANDARD_TRANSFER_ETA_SECONDS,
        "source_kind": "official",
        "source_url": OFFICIAL_FEE_SOURCE_URLS.get(src),
        "checked_at_kst": str(src_rule["checked_at_kst"]),
    }


def resolve_withdrawal_fee_usdt(
    exchange: str,
    asset: str,
    network: str,
    official_fee_usdt: Decimal | int | str | float | None = None,
) -> dict[str, object]:
    """Return official withdrawal fee if known, else 2 USDT fallback tagged for the ledger."""
    net = _normalize_network(network)
    if official_fee_usdt is not None:
        return {
            "fee_usdt": Decimal(str(official_fee_usdt)),
            "source_kind": "official",
            "note": None,
            "exchange": exchange,
            "asset": asset,
            "network": net,
        }
    if asset.upper() == "USDT":
        verified = KNOWN_USDT_NETWORK_RULES.get((exchange.lower(), net))
        if verified is not None:
            return {
                "fee_usdt": Decimal(str(verified["fee"])),
                "source_kind": "official",
                "note": f"official web verified {verified['checked_at_kst']}",
                "source_url": OFFICIAL_FEE_SOURCE_URLS.get(exchange.lower()),
                "exchange": exchange,
                "asset": asset,
                "network": net,
            }
    if asset.upper() == "USDT" and net == "TRC20":
        known = KNOWN_USDT_TRC20_WITHDRAWAL_FEES.get(exchange.lower())
        if known is not None:
            return {
                "fee_usdt": known,
                "source_kind": "official",
                "note": "2026-12-30 circular reference",
                "exchange": exchange,
                "asset": asset,
                "network": net,
            }
    return {
        "fee_usdt": DEFAULT_WITHDRAWAL_FEE_USDT,
        "source_kind": "fallback",
        "note": FALLBACK_NOTE,
        "exchange": exchange,
        "asset": asset,
        "network": net,
    }


def compute_maintenance_margin_usdt(
    mark_notional_usdt: Decimal | int | str | float,
    *,
    official_mmr: Decimal | int | str | float | None = None,
    official_deduction_usdt: Decimal | int | str | float = Decimal("0"),
) -> dict[str, object]:
    """Compute maintenance margin preferring official rate/formula, else 2.5% with zero deduction."""
    notional = Decimal(str(mark_notional_usdt))
    if notional < Decimal("0"):
        raise ValueError("mark_notional_usdt cannot be negative")
    if official_mmr is not None:
        rate = Decimal(str(official_mmr))
        ded = Decimal(str(official_deduction_usdt))
        mm = max(Decimal("0"), notional * rate - ded)
        return {
            "maintenance_margin_usdt": mm,
            "mmr": rate,
            "deduction_usdt": ded,
            "source_kind": "official",
            "note": None,
        }
    return {
        "maintenance_margin_usdt": notional * DEFAULT_MAINTENANCE_MARGIN_RATE,
        "mmr": DEFAULT_MAINTENANCE_MARGIN_RATE,
        "deduction_usdt": Decimal("0"),
        "source_kind": "fallback",
        "note": FALLBACK_NOTE,
    }
UPBIT_BINANCE_TRANSFER_ALLOWED = True

# Ranking MDD snapshot kinds (Finalized Item 2)
MANDATORY_MDD_SNAPSHOT_KINDS: frozenset[str] = frozenset({
    "START",
    "HOURLY",
    "POST_FILL",
    "DAILY_0730",
    "ROUND_END_0900",
})
# Organizer ruling 2026-12-30 00:16 KST (6-5):
# Real-quote KRW NAV snapshots held as PENDING_HOLD due to >60s FX delay
# must still be included in ranking MDD without substituting arbitrary FX rates.
PENDING_HOLD_INCLUDED_IN_MDD = True
MDD_ELIGIBLE_FX_STATUSES: frozenset[str] = frozenset({
    "SETTLED",
    "PENDING_HOLD",
    "PROVISIONAL",
})

# Cross-audit gate rules (Organizer ruling 2026-12-29 23:27 KST)
CROSS_AUDIT_DAILY_DIFF_PCT = Decimal("15")            # abs daily diff > 15%p
CROSS_AUDIT_NAV_THRESHOLD_KRW = Decimal("10000000")   # 10,000,000 KRW

# Ranking tie-break
TIE_BREAK_RETURN_WINDOW_PCT = Decimal("1")   # 1%p


def floor_to_step(qty: Decimal, step: Decimal) -> Decimal:
    """Floor contract/coin quantity to the exchange order step size."""
    if step <= 0:
        raise ValueError("step must be positive")
    return (qty / step).to_integral_value(rounding=ROUND_DOWN) * step


def round_krw(amount: Decimal) -> Decimal:
    """Round final KRW output to the nearest 1 KRW; keep intermediates unrounded."""
    return amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def floor_minute_ts(ts: Decimal) -> Decimal:
    """Return the start epoch second of the minute containing ts."""
    return (ts // Decimal("60")) * Decimal("60")
