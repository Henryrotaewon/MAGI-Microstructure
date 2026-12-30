"""Unit tests for OKX USDT perpetual futures adapter and Rule 2-2 proxy settlement."""
from __future__ import annotations

from decimal import Decimal
import unittest

from main_round.futures_adapter import (
    apply_funding_settlement,
    evaluate_margin_and_liquidation,
    liquidate_isolated_position,
    open_isolated_perp_position,
    parse_okx_contract_spec,
    parse_okx_perp_book,
    parse_okx_position_tiers,
)
from main_round.rules import FALLBACK_NOTE


def _sample_spec():
    return parse_okx_contract_spec({
        "code": "0",
        "data": [{
            "instId": "BTC-USDT-SWAP",
            "ctVal": "0.01",
            "ctMult": "1",
            "lotSz": "0.01",
            "minSz": "0.01",
            "lever": "100",
            "ctType": "linear",
        }],
    })


def _sample_tiers():
    return parse_okx_position_tiers({
        "code": "0",
        "data": [{
            "tier": "1",
            "minSz": "0",
            "maxSz": "1000",
            "mmr": "0.004",
            "maxLever": "100",
        }],
    })


def _sample_quote(side: str = "buy", price: str = "50000", contracts: str = "100"):
    payload = {
        "code": "0",
        "data": [{
            "ts": "1798617424054",
            "asks": [[price, contracts, "0", "10"]],
            "bids": [[price, contracts, "0", "10"]],
        }],
    }
    return parse_okx_perp_book(payload, inst_id="BTC-USDT-SWAP", side=side, received_ts=Decimal("1798617424.5"))


class TestOkxFuturesAdapter(unittest.TestCase):
    def test_open_rule_2_2_proxy_binance_with_okx_quote_and_depth_cap(self) -> None:
        spec = _sample_spec()
        quote = _sample_quote(side="buy", price="50000", contracts="10")  # 10% cap = 1.00 contract
        used: set[str] = set()
        # Request 5 contracts -> floored/capped to 1.00 contract
        pos, cash_after, ev = open_isolated_perp_position(
            trade_exchange="binance_usdt_perp",
            spec=spec,
            quote=quote,
            direction="long",
            requested_contracts=Decimal("5"),
            leverage=Decimal("10"),
            used_book_versions=used,
            available_cash_usdt=Decimal("1000"),
        )
        self.assertTrue(ev["rule_2_2_proxy"])
        self.assertEqual(pos.trade_exchange, "binance_usdt_perp")
        self.assertEqual(pos.quote_source, "okx_usdt_perp")
        self.assertEqual(pos.contracts, Decimal("1.00"))
        # notional = 1.00 * 0.01 * 50000 = 500 USDT
        self.assertEqual(Decimal(ev["notional_usdt"]), Decimal("500"))
        self.assertEqual(pos.isolated_margin_usdt, Decimal("50"))
        self.assertEqual(pos.entry_fee_usdt, Decimal("0.25"))       # 0.05%
        self.assertEqual(pos.entry_extra_cost_usdt, Decimal("0.25"))  # 0.05%
        self.assertEqual(cash_after, Decimal("949.50"))

        # Reusing same book_version is rejected
        with self.assertRaises(ValueError):
            open_isolated_perp_position(
                trade_exchange="okx_usdt_perp",
                spec=spec,
                quote=quote,
                direction="long",
                requested_contracts=Decimal("0.5"),
                leverage=Decimal("5"),
                used_book_versions=used,
                available_cash_usdt=Decimal("1000"),
            )

    def test_funding_and_official_mmr_liquidation(self) -> None:
        spec = _sample_spec()
        tiers = _sample_tiers()
        quote = _sample_quote(side="buy", price="50000", contracts="500")
        pos, _, _ = open_isolated_perp_position(
            trade_exchange="okx_usdt_perp",
            spec=spec,
            quote=quote,
            direction="long",
            requested_contracts=Decimal("10"),  # notional 5000 USDT, 10x -> margin 500 USDT
            leverage=Decimal("10"),
            used_book_versions=set(),
            available_cash_usdt=Decimal("1000"),
        )
        # Positive funding rate -> long pays
        f_ev = apply_funding_settlement(
            pos,
            mark_price=Decimal("50000"),
            funding_rate=Decimal("0.0001"),
            settlement_ts=Decimal("1798617600"),
            source_ref="okx:BTC-USDT-SWAP:funding",
        )
        self.assertEqual(Decimal(f_ev["funding_cashflow_usdt"]), Decimal("-0.5"))

        # Official tier 1 MMR = 0.004 -> 5000 * 0.004 = 20 USDT
        ok_chk = evaluate_margin_and_liquidation(pos, mark_price=Decimal("50000"), tiers=tiers)
        self.assertEqual(ok_chk["mmr_source_kind"], "official")
        self.assertEqual(Decimal(ok_chk["maintenance_margin_usdt"]), Decimal("20"))
        self.assertFalse(ok_chk["should_liquidate"])

        # Drop mark price sharply -> 45000 -> uPnL = -500 -> equity = -0.5 <= MM -> liquidate
        liq_chk = evaluate_margin_and_liquidation(pos, mark_price=Decimal("45000"), tiers=tiers)
        self.assertTrue(liq_chk["should_liquidate"])
        liq_ev = liquidate_isolated_position(pos, mark_price=Decimal("45000"), tiers=tiers)
        self.assertTrue(pos.liquidated)
        self.assertEqual(Decimal(liq_ev["returned_cash_usdt"]), Decimal("0"))

    def test_missing_tiers_uses_2_5_pct_fallback_and_ledger_tag(self) -> None:
        spec = _sample_spec()
        quote = _sample_quote(side="sell", price="50000", contracts="500")
        pos, _, _ = open_isolated_perp_position(
            trade_exchange="binance_usdt_perp",
            spec=spec,
            quote=quote,
            direction="short",
            requested_contracts=Decimal("10"),  # notional 5000 USDT, 10x -> margin 500 USDT
            leverage=Decimal("10"),
            used_book_versions=set(),
            available_cash_usdt=Decimal("1000"),
        )
        # Positive funding rate -> short receives
        f_ev = apply_funding_settlement(
            pos,
            mark_price=Decimal("50000"),
            funding_rate=Decimal("0.0001"),
            settlement_ts=Decimal("1798617600"),
            source_ref="okx:BTC-USDT-SWAP:funding",
        )
        self.assertEqual(Decimal(f_ev["funding_cashflow_usdt"]), Decimal("0.5"))

        # Missing tiers -> 2.5% fallback (5000 * 0.025 = 125 USDT) + mandatory tag
        chk = evaluate_margin_and_liquidation(pos, mark_price=Decimal("50000"), tiers=None)
        self.assertEqual(chk["mmr_source_kind"], "fallback")
        self.assertEqual(chk["mmr_note"], FALLBACK_NOTE)
        self.assertEqual(Decimal(chk["mmr"]), Decimal("0.025"))
        self.assertEqual(Decimal(chk["maintenance_margin_usdt"]), Decimal("125"))
        self.assertFalse(chk["should_liquidate"])


if __name__ == "__main__":
    unittest.main()
