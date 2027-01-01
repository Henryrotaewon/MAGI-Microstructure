"""Unit tests for OKX perpetual futures sleeve & close_isolated_perp_position."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import unittest

from main_round.futures_adapter import (
    OkxContractSpec,
    OkxPerpQuote,
    OkxPositionTier,
    close_isolated_perp_position,
    open_isolated_perp_position,
)
from main_round.futures_sleeve import (
    FUTURES_ENABLED_FROM_KST,
    FuturesSleevePosition,
    FuturesSleeveState,
    evaluate_perp_signal,
    is_futures_active,
    process_funding_and_liquidation,
    should_exit_perp,
)
from main_round.rules import KST


def _sample_spec() -> OkxContractSpec:
    return OkxContractSpec(
        inst_id="BTC-USDT-SWAP",
        ct_val=Decimal("0.01"),
        ct_mult=Decimal("1"),
        lot_sz=Decimal("1"),
        min_sz=Decimal("1"),
        max_lever=Decimal("100"),
        ct_type="linear",
    )


def _sample_tiers() -> list[OkxPositionTier]:
    return [
        OkxPositionTier(
            tier="1",
            min_sz=Decimal("0"),
            max_sz=Decimal("1000"),
            mmr=Decimal("0.004"),
            max_lever=Decimal("100"),
        )
    ]


class TestFuturesSleeve(unittest.TestCase):
    def test_activation_gate_blocks_before_jan2_0900(self) -> None:
        self.assertFalse(is_futures_active(datetime(2027, 1, 1, 15, 0, tzinfo=KST)))
        self.assertFalse(is_futures_active(datetime(2027, 1, 2, 8, 59, tzinfo=KST)))
        self.assertTrue(is_futures_active(FUTURES_ENABLED_FROM_KST))
        self.assertTrue(is_futures_active(datetime(2027, 1, 2, 9, 1, tzinfo=KST)))

    def test_open_funding_dedup_and_close_roundtrip(self) -> None:
        spec = _sample_spec()
        tiers = _sample_tiers()
        used: set[str] = set()
        open_q = OkxPerpQuote(
            inst_id="BTC-USDT-SWAP",
            side="sell",
            price=Decimal("50000"),
            available_contracts=Decimal("100"),
            book_version="v1",
            exchange_ts=Decimal("1798761600"),
            received_ts=Decimal("1798761601"),
        )
        pos, cash_after_open, open_ev = open_isolated_perp_position(
            trade_exchange="okx_usdt_perp",
            spec=spec,
            quote=open_q,
            direction="short",
            requested_contracts=Decimal("1"),
            leverage=Decimal("2"),
            used_book_versions=used,
            available_cash_usdt=Decimal("1000"),
        )
        self.assertEqual(open_ev["event_type"], "PERP_OPEN")
        # notional = 1 * 0.01 * 50000 = 500; IM = 250; fee+extra = 0.50
        self.assertEqual(cash_after_open, Decimal("749.5000"))

        state = FuturesSleeveState(cash_usdt=cash_after_open, used_book_versions=used)
        state.positions["BTC-USDT-SWAP"] = FuturesSleevePosition(
            position=pos,
            strategy_tag="funding_carry",
            opened_ts=Decimal("1798761600"),
        )

        bundle = {
            "mark_price": Decimal("50000"),
            "funding": {
                "funding_rate": Decimal("0.0002"),
                "funding_time_ts": Decimal("1798790400"),
            },
            "tiers": tiers,
        }
        # First call settles funding (+0.10 USDT for short on positive rate)
        em1 = process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle})
        self.assertEqual(len(em1), 1)
        self.assertEqual(em1[0]["event_type"], "PERP_FUNDING")
        self.assertEqual(Decimal(em1[0]["funding_cashflow_usdt"]), Decimal("0.1000"))

        # Second call with same funding_time_ts must NOT double-settle
        em2 = process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle})
        self.assertEqual(len(em2), 0)

        # Serialization round-trip preserves funding and used book_version
        restored = FuturesSleeveState.from_dict(state.to_dict())
        self.assertEqual(restored.positions["BTC-USDT-SWAP"].position.realized_funding_usdt, Decimal("0.1000"))
        self.assertIn("v1", restored.used_book_versions)

        # Close short on lower price (49000 -> +10 USDT gross PnL)
        close_q = OkxPerpQuote(
            inst_id="BTC-USDT-SWAP",
            side="buy",
            price=Decimal("49000"),
            available_contracts=Decimal("100"),
            book_version="v2",
            exchange_ts=Decimal("1798791000"),
            received_ts=Decimal("1798791001"),
        )
        returned, close_ev = close_isolated_perp_position(
            restored.positions["BTC-USDT-SWAP"].position,
            quote=close_q,
            used_book_versions=restored.used_book_versions,
            tiers=tiers,
        )
        self.assertEqual(close_ev["event_type"], "PERP_CLOSE")
        # 250 IM + 0.10 funding + 10 gross - (490 * 0.001 = 0.49) = 259.61
        self.assertEqual(returned, Decimal("259.6100"))

    def test_forced_liquidation_removes_position_and_floors_at_zero(self) -> None:
        spec = _sample_spec()
        tiers = _sample_tiers()
        used: set[str] = set()
        open_q = OkxPerpQuote(
            inst_id="BTC-USDT-SWAP",
            side="sell",
            price=Decimal("50000"),
            available_contracts=Decimal("100"),
            book_version="v_liq",
            exchange_ts=Decimal("1798761600"),
            received_ts=Decimal("1798761601"),
        )
        pos, cash, _ = open_isolated_perp_position(
            trade_exchange="okx_usdt_perp",
            spec=spec,
            quote=open_q,
            direction="short",
            requested_contracts=Decimal("1"),
            leverage=Decimal("10"),  # IM = 50 USDT
            used_book_versions=used,
            available_cash_usdt=Decimal("1000"),
        )
        state = FuturesSleeveState(cash_usdt=cash, used_book_versions=used)
        state.positions["BTC-USDT-SWAP"] = FuturesSleevePosition(
            position=pos,
            strategy_tag="short_momentum",
            opened_ts=Decimal("1798761600"),
        )
        # Adverse spike to 60000 -> loss = 100 > IM 50 -> forced liquidation, cash floor 0
        bundle = {
            "mark_price": Decimal("60000"),
            "funding": {"funding_rate": Decimal("0"), "funding_time_ts": Decimal("1798790400")},
            "tiers": tiers,
        }
        events = process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle})
        self.assertTrue(any(e["event_type"] == "PERP_LIQUIDATION" for e in events))
        self.assertNotIn("BTC-USDT-SWAP", state.positions)
        liq_ev = [e for e in events if e["event_type"] == "PERP_LIQUIDATION"][0]
        self.assertEqual(Decimal(liq_ev["returned_cash_usdt"]), Decimal("0"))

    def test_signal_evaluation(self) -> None:
        # Flat candles with high positive funding -> funding_carry
        flat = [{"close": Decimal("100"), "vol_quote": Decimal("1000")} for _ in range(25)]
        self.assertEqual(
            evaluate_perp_signal(candles=flat, funding_rate=Decimal("0.00015")),
            "funding_carry",
        )
        # Strong drop + high volume -> short_momentum
        drop = [{"close": Decimal("100"), "vol_quote": Decimal("1000")} for _ in range(24)]
        drop.append({"close": Decimal("95"), "vol_quote": Decimal("2000")})
        self.assertEqual(
            evaluate_perp_signal(candles=drop, funding_rate=Decimal("0"), btc_6h_return=Decimal("-0.01")),
            "short_momentum",
        )
        # Quiet + low funding -> None
        self.assertIsNone(
            evaluate_perp_signal(candles=flat, funding_rate=Decimal("0.00002"))
        )

    def test_exit_conditions(self) -> None:
        spec = _sample_spec()
        pos, _, _ = open_isolated_perp_position(
            trade_exchange="okx_usdt_perp",
            spec=spec,
            quote=OkxPerpQuote(
                inst_id="BTC-USDT-SWAP",
                side="sell",
                price=Decimal("50000"),
                available_contracts=Decimal("100"),
                book_version="v_exit",
                exchange_ts=Decimal("1"),
                received_ts=Decimal("1"),
            ),
            direction="short",
            requested_contracts=Decimal("1"),
            leverage=Decimal("2"),
            used_book_versions=set(),
            available_cash_usdt=Decimal("1000"),
        )
        sp = FuturesSleevePosition(pos, "funding_carry", opened_ts=Decimal("1000"))
        self.assertEqual(
            should_exit_perp(sp, mark_price=Decimal("54000"), funding_rate=Decimal("0.0001"), now_ts=Decimal("2000")),
            "HARD_STOP_7PCT",
        )
        self.assertEqual(
            should_exit_perp(sp, mark_price=Decimal("50000"), funding_rate=Decimal("-0.0001"), now_ts=Decimal("2000")),
            "FUNDING_FLIP_NEGATIVE",
        )
        self.assertEqual(
            should_exit_perp(sp, mark_price=Decimal("50000"), funding_rate=Decimal("0.0001"), now_ts=Decimal("2000"), round_end_flatten=True),
            "ROUND_END_FLATTEN",
        )

    def test_runner_futures_sleeve_cycle_open_funding_flatten_and_fault_tolerance(self) -> None:
        from main_round.main_round_runner import _run_futures_sleeve_cycle
        from main_round.rules import ROUNDS

        # Match live OKX BTC-USDT-SWAP lot step (0.01 contract)
        spec = OkxContractSpec(
            inst_id="BTC-USDT-SWAP",
            ct_val=Decimal("0.01"),
            ct_mult=Decimal("1"),
            lot_sz=Decimal("0.01"),
            min_sz=Decimal("0.01"),
            max_lever=Decimal("100"),
            ct_type="linear",
        )
        tiers = _sample_tiers()
        meta: dict = {"futures_sleeve": {"cash_usdt": "1000", "positions": {}, "used_book_versions": [], "events": []}}

        def make_bundle(price: str, bv_suffix: str, f_ts: str, f_rate: str = "0.0002"):
            px = Decimal(price)
            return {
                "spec": spec,
                "tiers": tiers,
                "mark_price": px,
                "funding": {"funding_rate": Decimal(f_rate), "funding_time_ts": Decimal(f_ts)},
                "sell_quote": OkxPerpQuote("BTC-USDT-SWAP", "sell", px, Decimal("100"), f"sell-{bv_suffix}", Decimal("100"), Decimal("100")),
                "buy_quote": OkxPerpQuote("BTC-USDT-SWAP", "buy", px, Decimal("100"), f"buy-{bv_suffix}", Decimal("100"), Decimal("100")),
            }

        drop_candles = [{"close": Decimal("100"), "vol_quote": Decimal("1000")} for _ in range(24)]
        drop_candles.append({"close": Decimal("95"), "vol_quote": Decimal("2000")})

        # 1. Cycle 1: opens short_momentum on BTC-USDT-SWAP; other symbols simulate network error (must not crash!)
        def bundle_fetch_1(inst_id: str, _uly: str):
            if inst_id == "BTC-USDT-SWAP":
                return make_bundle("50000", "c1", "1798848000", "0.0000")
            raise RuntimeError("simulated timeout")

        acts1 = _run_futures_sleeve_cycle(
            meta,
            now_kst=datetime(2027, 1, 2, 10, 0, tzinfo=KST),
            now_ts=Decimal("1798851600"),
            round_spec=ROUNDS[0],
            bundle_fetcher=bundle_fetch_1,
            candle_fetcher=lambda _i: drop_candles,
        )
        self.assertTrue(any(a["event_type"] == "PERP_OPEN" for a in acts1))
        self.assertIn("BTC-USDT-SWAP", meta["futures_sleeve"]["positions"])
        self.assertGreater(meta["futures_last_check"]["errors_count"], 0)

        # 2. Cycle 2: round-end flatten settles funding once and closes cleanly
        def bundle_fetch_2(inst_id: str, _uly: str):
            if inst_id == "BTC-USDT-SWAP":
                return make_bundle("49000", "c2", "1798876800", "0.0002")
            raise RuntimeError("simulated timeout")

        acts2 = _run_futures_sleeve_cycle(
            meta,
            now_kst=datetime(2027, 1, 8, 8, 40, tzinfo=KST),
            now_ts=Decimal("1799365200"),
            round_spec=ROUNDS[0],
            bundle_fetcher=bundle_fetch_2,
            candle_fetcher=lambda _i: drop_candles,
        )
        types2 = [a["event_type"] for a in acts2]
        self.assertIn("PERP_FUNDING", types2)
        self.assertIn("PERP_CLOSE", types2)
        self.assertEqual(meta["futures_sleeve"]["positions"], {})


if __name__ == "__main__":
    unittest.main()
