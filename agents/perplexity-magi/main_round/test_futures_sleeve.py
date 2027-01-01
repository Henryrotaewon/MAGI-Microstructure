"""Unit & end-to-end runner tests for OKX-quoted USDT perpetual futures sleeve (Rule 2-2)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from main_round.futures_adapter import (
    OkxContractSpec,
    OkxPerpQuote,
    OkxPositionTier,
    close_isolated_perp_position,
    evaluate_margin_and_liquidation,
    open_isolated_perp_position,
    parse_okx_funding_rate_history,
    parse_okx_perp_book,
)
from main_round.futures_sleeve import (
    DEFAULT_PERP_TRADE_EXCHANGE,
    FUTURES_ENABLED_FROM_KST,
    FuturesSleevePosition,
    FuturesSleeveState,
    evaluate_perp_signal,
    is_futures_active,
    process_funding_and_liquidation,
    should_exit_perp,
)
from main_round.ledger import AppendOnlyLedger, FxCandleRecord, QuoteRecord
from main_round.live_feed import verify_ledger_hash_chain
from main_round.main_round_runner import (
    _load_state,
    _run_futures_sleeve_cycle,
    _save_state,
    fund_futures_sleeve_via_upbit_trc20,
    run_once,
)
from main_round.rules import KST, ROUNDS


def _sample_spec(lot_sz: str = "1", min_sz: str = "1") -> OkxContractSpec:
    return OkxContractSpec(
        inst_id="BTC-USDT-SWAP",
        ct_val=Decimal("0.01"),
        ct_mult=Decimal("1"),
        lot_sz=Decimal(lot_sz),
        min_sz=Decimal(min_sz),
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
            trade_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
            spec=spec,
            quote=open_q,
            direction="short",
            requested_contracts=Decimal("1"),
            leverage=Decimal("2"),
            used_book_versions=used,
            available_cash_usdt=Decimal("1000"),
            decision_ts=Decimal("1798761601"),
        )
        self.assertEqual(open_ev["event_type"], "PERP_OPEN")
        # notional = 1 * 0.01 * 50000 = 500; IM = 250; fee+extra = 0.50
        self.assertEqual(cash_after_open, Decimal("749.5000"))

        state = FuturesSleeveState(cash_usdt=cash_after_open, used_book_versions=used)
        state.positions["BTC-USDT-SWAP"] = FuturesSleevePosition(
            position=pos,
            strategy_tag="funding_carry",
            opened_ts=Decimal("1798761600"),
            last_funding_ts=Decimal("1798761600"),
        )

        # Must use funding_history (realizedRate), NOT predicted funding_rate!
        bundle = {
            "mark_price": Decimal("50000"),
            "funding": {
                "funding_rate": Decimal("-0.0099"),  # predicted next rate -> MUST BE IGNORED
                "funding_time_ts": Decimal("1798819200"),
            },
            "funding_history": [
                {
                    "inst_id": "BTC-USDT-SWAP",
                    "funding_time_ts": Decimal("1798790400"),
                    "realized_rate": Decimal("0.0002"),
                    "funding_rate": Decimal("0.0002"),
                    "method": "current_period",
                }
            ],
            "tiers": tiers,
        }
        # First call settles realized funding (+0.10 USDT for short on positive realized rate)
        em1 = process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle})
        self.assertEqual(len(em1), 1)
        self.assertEqual(em1[0]["event_type"], "PERP_FUNDING")
        self.assertEqual(Decimal(em1[0]["funding_cashflow_usdt"]), Decimal("0.1000"))

        # Second call with same funding_time_ts must NOT double-settle
        em2 = process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle})
        self.assertEqual(len(em2), 0)

        # Serialization round-trip preserves funding, settled keys, and used book_version
        restored = FuturesSleeveState.from_dict(state.to_dict())
        self.assertEqual(restored.positions["BTC-USDT-SWAP"].position.realized_funding_usdt, Decimal("0.1000"))
        self.assertIn("v1", restored.used_book_versions)
        self.assertTrue(len(restored.settled_funding_keys) == 1)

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

    def test_required_4_realized_funding_rate_catchup_and_post_close_backfill(self) -> None:
        """Audit #4 REQUIRED test:
        Short entry at 16:50, 17:00 realized rate -0.5%, next predicted rate +0.01%.
        At 17:05 short MUST PAY 0.5% (NOT receive 0.01%).
        Also tests oldest-first multi-interval catch-up and late post-close backfill.
        """
        t_1650 = Decimal(str(int(datetime(2027, 1, 2, 16, 50, tzinfo=KST).timestamp())))
        t_1700 = Decimal(str(int(datetime(2027, 1, 2, 17, 0, tzinfo=KST).timestamp())))
        t_1705 = Decimal(str(int(datetime(2027, 1, 2, 17, 5, tzinfo=KST).timestamp())))
        t_1800 = Decimal(str(int(datetime(2027, 1, 2, 18, 0, tzinfo=KST).timestamp())))

        spec = _sample_spec()
        tiers = _sample_tiers()
        pos, cash, _ = open_isolated_perp_position(
            trade_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
            spec=spec,
            quote=OkxPerpQuote("BTC-USDT-SWAP", "sell", Decimal("50000"), Decimal("100"), "v_f4", t_1650, t_1650),
            direction="short",
            requested_contracts=Decimal("1"),  # notional = 500 USDT
            leverage=Decimal("2"),             # IM = 250 USDT
            used_book_versions=set(),
            available_cash_usdt=Decimal("1000"),
            decision_ts=t_1650,
        )
        state = FuturesSleeveState(cash_usdt=cash)
        state.positions["BTC-USDT-SWAP"] = FuturesSleevePosition(
            position=pos,
            strategy_tag="short_momentum",
            opened_ts=t_1650,
            last_funding_ts=t_1650,
        )
        parsed_hist = parse_okx_funding_rate_history({
            "code": "0",
            "data": [{
                "instId": "BTC-USDT-SWAP",
                "fundingTime": str(int(t_1700 * 1000)),
                "realizedRate": "-0.005",
                "fundingRate": "0.0001",
                "method": "current_period",
            }],
        })
        bundle = {
            "mark_price": Decimal("50000"),
            "funding": {
                "funding_rate": Decimal("0.0001"),  # predicted next rate +0.01%
                "funding_time_ts": t_1800,
            },
            "funding_history": parsed_hist,
            "tiers": tiers,
        }
        evts = process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle}, now_ts=t_1705)
        self.assertEqual(len(evts), 1)
        self.assertEqual(evts[0]["event_type"], "PERP_FUNDING")
        # Short MUST PAY 0.5% of 500 USDT = -2.50 USDT
        self.assertEqual(Decimal(evts[0]["funding_rate"]), Decimal("-0.005"))
        self.assertEqual(Decimal(evts[0]["funding_cashflow_usdt"]), Decimal("-2.5000"))

        # Test missed multi-interval catch-up + post-close late realizedRate backfill
        t_2500 = t_1700 + Decimal("28800")  # +8h
        t_3300 = t_2500 + Decimal("28800")  # +16h
        state.pending_funding_settlements.append({
            "inst_id": "BTC-USDT-SWAP",
            "trade_exchange": DEFAULT_PERP_TRADE_EXCHANGE,
            "quote_source": "okx_usdt_perp",
            "direction": "short",
            "contracts": "1",
            "contract_value": "0.01",
            "contract_multiplier": "1",
            "last_funding_ts": str(t_1700),
            "closed_ts": str(t_3300 + Decimal("60")),
            "mark_price": "50000",
            "close_id": "close-backfill-1",
        })
        del state.positions["BTC-USDT-SWAP"]
        bundle_bf = {
            "mark_price": Decimal("50000"),
            "funding": {"funding_rate": Decimal("0.0001"), "funding_time_ts": t_3300 + Decimal("28800")},
            "funding_history": [
                {"inst_id": "BTC-USDT-SWAP", "funding_time_ts": t_3300, "realized_rate": Decimal("-0.001"), "funding_rate": Decimal("-0.001"), "method": "current_period"},
                {"inst_id": "BTC-USDT-SWAP", "funding_time_ts": t_2500, "realized_rate": Decimal("0.002"), "funding_rate": Decimal("0.002"), "method": "current_period"},
            ],
            "tiers": tiers,
        }
        cash_before_bf = state.cash_usdt
        bf_evts = process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle_bf}, now_ts=t_3300 + Decimal("120"))
        self.assertEqual(len(bf_evts), 2)
        # Oldest first!
        self.assertEqual(Decimal(bf_evts[0]["settlement_ts"]), t_2500)
        self.assertEqual(Decimal(bf_evts[1]["settlement_ts"]), t_3300)
        self.assertTrue(bf_evts[0]["post_close_backfill"])
        # +1.00 USDT (0.002 * 500) then -0.50 USDT (-0.001 * 500) = +0.50 USDT net
        self.assertEqual(state.cash_usdt - cash_before_bf, Decimal("0.5000"))
        # Re-running does not double-settle
        self.assertEqual(len(process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle_bf}, now_ts=t_3300 + Decimal("180"))), 0)

    def test_required_5_stale_quote_1h_old_rejected_on_entry(self) -> None:
        """Audit #5 REQUIRED test: entry with 1-hour-old quote MUST be rejected."""
        spec = _sample_spec()
        now_ts = Decimal("1798851600")
        stale_q = OkxPerpQuote(
            inst_id="BTC-USDT-SWAP",
            side="sell",
            price=Decimal("50000"),
            available_contracts=Decimal("100"),
            book_version="v_stale_1h",
            exchange_ts=now_ts - Decimal("3600"),  # 1 hour old
            received_ts=now_ts,
        )
        with self.assertRaises(ValueError) as ctx:
            open_isolated_perp_position(
                trade_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
                spec=spec,
                quote=stale_q,
                direction="short",
                requested_contracts=Decimal("1"),
                leverage=Decimal("2"),
                used_book_versions=set(),
                available_cash_usdt=Decimal("1000"),
                decision_ts=now_ts,
            )
        self.assertIn("exchange_ts", str(ctx.exception))

        stale_rx = OkxPerpQuote(
            inst_id="BTC-USDT-SWAP",
            side="sell",
            price=Decimal("50000"),
            available_contracts=Decimal("100"),
            book_version="v_stale_rx",
            exchange_ts=now_ts,
            received_ts=now_ts - Decimal("6"),  # > 5s received_ts age
        )
        with self.assertRaises(ValueError) as ctx2:
            open_isolated_perp_position(
                trade_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
                spec=spec,
                quote=stale_rx,
                direction="short",
                requested_contracts=Decimal("1"),
                leverage=Decimal("2"),
                used_book_versions=set(),
                available_cash_usdt=Decimal("1000"),
                decision_ts=now_ts,
            )
        self.assertIn("received_ts", str(ctx2.exception))

    def test_required_6_multilevel_partial_stoploss_and_liq_fee_trigger(self) -> None:
        """Audit #6 REQUIRED test:
        contracts 0.8, per-level size 3, price +8% -> stop-loss MUST fill at least partially
        using 10% per level (0.3 per level). Also tests equity <= mm + liq_fee liquidation.
        """
        spec = _sample_spec(lot_sz="0.01", min_sz="0.01")
        tiers = _sample_tiers()
        t0 = Decimal("1798851600")
        pos, cash, _ = open_isolated_perp_position(
            trade_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
            spec=spec,
            quote=OkxPerpQuote("BTC-USDT-SWAP", "sell", Decimal("50000"), Decimal("100"), "v_m6", t0, t0),
            direction="short",
            requested_contracts=Decimal("0.8"),
            leverage=Decimal("2"),
            used_book_versions=set(),
            available_cash_usdt=Decimal("1000"),
            decision_ts=t0,
        )
        # Parse 2-level ask book at +8% (54000, 54010), each level size 3 -> 0.3 fillable per level = 0.6 total < 0.8!
        book_payload = {
            "code": "0",
            "data": [{
                "ts": str(int((t0 + Decimal("60")) * 1000)),
                "asks": [
                    ["54000", "3", "0", "1"],
                    ["54010", "3", "0", "1"],
                ],
                "bids": [
                    ["53990", "3", "0", "1"],
                ],
            }],
        }
        buy_q = parse_okx_perp_book(book_payload, inst_id="BTC-USDT-SWAP", side="buy", received_ts=t0 + Decimal("60"))
        returned_part, close_ev = close_isolated_perp_position(
            pos,
            quote=buy_q,
            used_book_versions=set(),
            tiers=tiers,
            lot_sz=Decimal("0.01"),
            decision_ts=t0 + Decimal("60"),
        )
        self.assertTrue(close_ev["partial_close"])
        self.assertEqual(Decimal(close_ev["closed_contracts"]), Decimal("0.60"))
        self.assertEqual(Decimal(close_ev["remaining_contracts"]), Decimal("0.20"))
        self.assertGreater(returned_part, Decimal("0"))
        self.assertEqual(pos.contracts, Decimal("0.20"))

        # Test liquidation trigger includes liq_fee: equity <= mm_usdt + liq_fee_usdt
        pos_l, _, _ = open_isolated_perp_position(
            trade_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
            spec=_sample_spec(),
            quote=OkxPerpQuote("BTC-USDT-SWAP", "sell", Decimal("50000"), Decimal("100"), "v_lf", t0, t0),
            direction="short",
            requested_contracts=Decimal("1"),  # notional 500
            leverage=Decimal("10"),            # IM = 50
            used_book_versions=set(),
            available_cash_usdt=Decimal("1000"),
            decision_ts=t0,
        )
        # At mark=54740: unrealized = -47.40 -> equity = 2.60
        # mm = 547.40 * 0.004 = 2.1896; liq_fee = 547.40 * 0.0005 = 0.2737; threshold = 2.4633
        # Check slightly closer at mark=54770: equity=2.30 > mm(2.1908), equity(2.30) <= mm+liq_fee(2.46465)
        ev_check = evaluate_margin_and_liquidation(pos_l, mark_price=Decimal("54770"), tiers=tiers)
        eq = Decimal(ev_check["equity_usdt"])
        mm = Decimal(ev_check["maintenance_margin_usdt"])
        liq_fee = Decimal(ev_check["liquidation_fee_usdt"])
        self.assertGreater(eq, mm)
        self.assertLessEqual(eq, mm + liq_fee)
        self.assertTrue(ev_check["should_liquidate"])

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
            trade_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
            spec=spec,
            quote=open_q,
            direction="short",
            requested_contracts=Decimal("1"),
            leverage=Decimal("10"),  # IM = 50 USDT
            used_book_versions=used,
            available_cash_usdt=Decimal("1000"),
            decision_ts=Decimal("1798761601"),
        )
        state = FuturesSleeveState(cash_usdt=cash, used_book_versions=used)
        state.positions["BTC-USDT-SWAP"] = FuturesSleevePosition(
            position=pos,
            strategy_tag="short_momentum",
            opened_ts=Decimal("1798761600"),
            last_funding_ts=Decimal("1798761600"),
        )
        bundle = {
            "mark_price": Decimal("60000"),
            "funding": {"funding_rate": Decimal("0"), "funding_time_ts": Decimal("1798790400")},
            "funding_history": [],
            "tiers": tiers,
        }
        events = process_funding_and_liquidation(state, {"BTC-USDT-SWAP": bundle})
        self.assertTrue(any(e["event_type"] == "PERP_LIQUIDATION" for e in events))
        self.assertNotIn("BTC-USDT-SWAP", state.positions)
        liq_ev = [e for e in events if e["event_type"] == "PERP_LIQUIDATION"][0]
        self.assertEqual(Decimal(liq_ev["returned_cash_usdt"]), Decimal("0"))

    def test_signal_evaluation(self) -> None:
        flat = [{"close": Decimal("100"), "vol_quote": Decimal("1000")} for _ in range(25)]
        self.assertEqual(
            evaluate_perp_signal(candles=flat, funding_rate=Decimal("0.00015")),
            "funding_carry",
        )
        drop = [{"close": Decimal("100"), "vol_quote": Decimal("1000")} for _ in range(24)]
        drop.append({"close": Decimal("95"), "vol_quote": Decimal("2000")})
        self.assertEqual(
            evaluate_perp_signal(candles=drop, funding_rate=Decimal("0"), btc_6h_return=Decimal("-0.01")),
            "short_momentum",
        )
        self.assertIsNone(
            evaluate_perp_signal(candles=flat, funding_rate=Decimal("0.00002"))
        )

    def test_exit_conditions(self) -> None:
        spec = _sample_spec()
        pos, _, _ = open_isolated_perp_position(
            trade_exchange=DEFAULT_PERP_TRADE_EXCHANGE,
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
            decision_ts=Decimal("1"),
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
        spec = _sample_spec(lot_sz="0.01", min_sz="0.01")
        tiers = _sample_tiers()
        meta: dict = {"futures_sleeve": {"cash_usdt": "1000", "positions": {}, "used_book_versions": [], "events": []}}
        t1 = Decimal("1798851600")  # 2027-01-02 10:00 KST
        t2 = Decimal("1799365200")  # 2027-01-08 08:40 KST
        f_ts_between = Decimal("1798876800")

        def make_bundle(price: str, bv_suffix: str, quote_ts: Decimal, f_hist: list):
            px = Decimal(price)
            return {
                "spec": spec,
                "tiers": tiers,
                "mark_price": px,
                "funding": {"funding_rate": Decimal("0.0001"), "funding_time_ts": quote_ts + Decimal("3600")},
                "funding_history": f_hist,
                "sell_quote": OkxPerpQuote("BTC-USDT-SWAP", "sell", px, Decimal("100"), f"sell-{bv_suffix}", quote_ts, quote_ts),
                "buy_quote": OkxPerpQuote("BTC-USDT-SWAP", "buy", px, Decimal("100"), f"buy-{bv_suffix}", quote_ts, quote_ts),
            }

        drop_candles = [{"close": Decimal("100"), "vol_quote": Decimal("1000")} for _ in range(24)]
        drop_candles.append({"close": Decimal("95"), "vol_quote": Decimal("2000")})

        def bundle_fetch_1(inst_id: str, _uly: str):
            if inst_id == "BTC-USDT-SWAP":
                return make_bundle("50000", "c1", t1, [])
            raise RuntimeError("simulated timeout")

        acts1 = _run_futures_sleeve_cycle(
            meta,
            now_kst=datetime(2027, 1, 2, 10, 0, tzinfo=KST),
            now_ts=t1,
            round_spec=ROUNDS[0],
            bundle_fetcher=bundle_fetch_1,
            candle_fetcher=lambda _i: drop_candles,
        )
        self.assertTrue(any(a["event_type"] == "PERP_OPEN" for a in acts1))
        self.assertIn("BTC-USDT-SWAP", meta["futures_sleeve"]["positions"])
        self.assertGreater(meta["futures_last_check"]["errors_count"], 0)

        def bundle_fetch_2(inst_id: str, _uly: str):
            if inst_id == "BTC-USDT-SWAP":
                return make_bundle(
                    "49000",
                    "c2",
                    t2,
                    [{
                        "inst_id": "BTC-USDT-SWAP",
                        "funding_time_ts": f_ts_between,
                        "realized_rate": Decimal("0.0002"),
                        "funding_rate": Decimal("0.0002"),
                        "method": "current_period",
                    }],
                )
            raise RuntimeError("simulated timeout")

        acts2 = _run_futures_sleeve_cycle(
            meta,
            now_kst=datetime(2027, 1, 8, 8, 40, tzinfo=KST),
            now_ts=t2,
            round_spec=ROUNDS[0],
            bundle_fetcher=bundle_fetch_2,
            candle_fetcher=lambda _i: drop_candles,
        )
        types2 = [a["event_type"] for a in acts2]
        self.assertIn("PERP_FUNDING", types2)
        self.assertIn("PERP_CLOSE", types2)
        self.assertEqual(meta["futures_sleeve"]["positions"], {})

    def test_end_to_end_funding_trc20_lock_unified_nav_and_hash_chained_ledger(self) -> None:
        """Full runner E2E covering ALL 6 fixes:
        1. Upbit KRW -> USDT buy (0.10%) -> TRC-20 900s lock -> settles into binance_usdt_perp USDT.
        2. Unified NAV includes spot + in-transit USDT (while locked) + futures equity minus 0.10% close cost.
           Refuses entry_price fallback when perp quote is missing.
        3. All PERP_OPEN / PERP_FUNDING / PERP_CLOSE events appended to hash-chained official ledger
           with exchange_ts, received_ts, fx_rate_krw_per_usdt, balances_after.
        4. Realized funding from funding-rate-history.
        5. Fresh <=5s quotes accepted on entry.
        6. Ledger hash chain & balance verification pass after reload!
        """
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            state_path = workdir / "round1_ledger.json"
            t_fund = datetime(2027, 1, 2, 9, 0, tzinfo=KST)
            t_fund_ts = Decimal(str(int(t_fund.timestamp())))

            ledger = AppendOnlyLedger(initial_capital_krw=Decimal("5000000"))
            ledger.init_cash("upbit_krw", Decimal("5000000"))
            meta: dict = {"recorded_slots": [], "missed_slots": [], "pending_fx_slots": []}

            usdt_ask = QuoteRecord(
                exchange="upbit_krw",
                symbol="KRW-USDT",
                side="buy",
                price=Decimal("1400"),
                available_qty=Decimal("100000"),
                book_version="usdt-ask-1",
                exchange_ts=t_fund_ts,
                received_ts=t_fund_ts,
            )
            fund_res = fund_futures_sleeve_via_upbit_trc20(
                ledger,
                meta,
                amount_krw=Decimal("1000000"),
                usdt_ask_quote=usdt_ask,
                now_ts=t_fund_ts,
                fx_rate_krw_per_usdt=Decimal("1400"),
            )
            self.assertIn("transfer_id", fund_res)
            self.assertLess(ledger.balances["upbit_krw"]["KRW"], Decimal("4000500"))
            self.assertGreater(ledger.balances["upbit_krw"]["KRW"], Decimal("3999000"))
            self.assertEqual(ledger.balances.get(DEFAULT_PERP_TRADE_EXCHANGE, {}).get("USDT", Decimal("0")), Decimal("0"))
            self.assertEqual(len(ledger.locked_transfers), 1)
            _save_state(state_path, ledger, meta)

            def fx_fetch(ref_ts: Decimal):
                return (
                    [
                        FxCandleRecord(
                            source="upbit",
                            candle_start_ts=ref_ts - Decimal("60"),
                            candle_end_ts=ref_ts,
                            close_krw_per_usdt=Decimal("1400"),
                            received_ts=ref_ts,
                            raw_ref="test-fx-1",
                        )
                    ],
                    None,
                )

            def spot_ob_fetch(syms, side):
                now_s = t_fund_ts
                return [
                    QuoteRecord(
                        exchange="upbit_krw",
                        symbol=s,
                        side=side,
                        price=Decimal("100000000") if "BTC" in s else Decimal("1000000"),
                        available_qty=Decimal("100"),
                        book_version=f"spot-{s}-{int(now_s)}",
                        exchange_ts=now_s,
                        received_ts=now_s,
                    )
                    for s in syms
                ]

            flat_spot_candles = lambda _sym: [{"close": Decimal("100"), "vol": Decimal("10")} for _ in range(25)]
            drop_perp_candles = [{"close": Decimal("100"), "vol_quote": Decimal("1000")} for _ in range(24)]
            drop_perp_candles.append({"close": Decimal("95"), "vol_quote": Decimal("2000")})

            # While locked (t + 60s): transfer NOT settled, unified NAV MUST include in-transit USDT (~4,999,000 KRW, NOT ~4,000,000!)
            res_locked = run_once(
                workdir,
                now_utc=datetime(2027, 1, 2, 9, 1, tzinfo=KST).astimezone(timezone.utc),
                fx_fetcher=fx_fetch,
                orderbook_fetcher=spot_ob_fetch,
                hourly_fetcher=flat_spot_candles,
                round_spec=ROUNDS[0],
            )
            self.assertEqual(res_locked["settled_transfers"], [])
            nav_locked = Decimal(res_locked["nav_krw_rounded"])
            self.assertGreater(nav_locked, Decimal("4990000"))

            # After 15m (t + 900s -> 09:15 KST): settles into binance_usdt_perp USDT and opens short!
            t_open_dt = datetime(2027, 1, 2, 9, 15, tzinfo=KST)
            t_open_ts = Decimal(str(int(t_open_dt.timestamp())))
            spec = _sample_spec(lot_sz="0.01", min_sz="0.01")
            tiers = _sample_tiers()

            def bundle_open(inst_id: str, _uly: str):
                if inst_id != "BTC-USDT-SWAP":
                    raise RuntimeError("unused symbol")
                return {
                    "spec": spec,
                    "tiers": tiers,
                    "mark_price": Decimal("50000"),
                    "funding": {"funding_rate": Decimal("0.0001"), "funding_time_ts": t_open_ts + Decimal("3600")},
                    "funding_history": [],
                    "sell_quote": OkxPerpQuote("BTC-USDT-SWAP", "sell", Decimal("50000"), Decimal("100"), "perp-s-1", t_open_ts, t_open_ts),
                    "buy_quote": OkxPerpQuote("BTC-USDT-SWAP", "buy", Decimal("50000"), Decimal("100"), "perp-b-1", t_open_ts, t_open_ts),
                }

            res_open = run_once(
                workdir,
                now_utc=t_open_dt.astimezone(timezone.utc),
                fx_fetcher=fx_fetch,
                orderbook_fetcher=spot_ob_fetch,
                hourly_fetcher=flat_spot_candles,
                bundle_fetcher=bundle_open,
                candle_fetcher=lambda _i: drop_perp_candles,
                round_spec=ROUNDS[0],
            )
            self.assertEqual(len(res_open["settled_transfers"]), 1)
            self.assertTrue(any(a["event_type"] == "PERP_OPEN" for a in res_open["futures_actions"]))
            nav_open = Decimal(res_open["nav_krw_rounded"])
            self.assertGreater(nav_open, Decimal("4990000"))

            # Verify PERP_OPEN is inside official hash-chained ledger with required audit fields
            reloaded_ledger, reloaded_meta = _load_state(state_path, round_spec=ROUNDS[0])
            self.assertTrue(verify_ledger_hash_chain(reloaded_ledger.events)["ok"])
            self.assertTrue(
                AppendOnlyLedger.verify_balances_match_events(
                    reloaded_ledger.balances, reloaded_ledger.events
                )["ok"]
            )
            perp_open_evts = [e for e in reloaded_ledger.events if e.get("event_type") == "PERP_OPEN" or e.get("type") == "PERP_OPEN"]
            self.assertEqual(len(perp_open_evts), 1)
            self.assertIn("exchange_ts", perp_open_evts[0])
            self.assertIn("received_ts", perp_open_evts[0])
            self.assertIn("fx_rate_krw_per_usdt", perp_open_evts[0])
            self.assertIn("balances_after", perp_open_evts[0])

            # Missing perp quote during valuation MUST refuse entry_price fallback -> PARTIAL_QUOTE_ERROR
            def bundle_fail(_inst_id: str, _uly: str):
                raise RuntimeError("perp quote outage")

            res_missing_q = run_once(
                workdir,
                now_utc=datetime(2027, 1, 2, 10, 0, tzinfo=KST).astimezone(timezone.utc),
                fx_fetcher=fx_fetch,
                orderbook_fetcher=spot_ob_fetch,
                hourly_fetcher=flat_spot_candles,
                bundle_fetcher=bundle_fail,
                candle_fetcher=lambda _i: drop_perp_candles,
                round_spec=ROUNDS[0],
            )
            self.assertIsNone(res_missing_q["nav_krw_rounded"])
            self.assertIsNotNone(res_missing_q["valuation_quote_error"])


if __name__ == "__main__":
    unittest.main()
