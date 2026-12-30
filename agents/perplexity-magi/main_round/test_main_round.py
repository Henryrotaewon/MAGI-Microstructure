"""Self-tests for MAGI main-round accounting and finalized clarifications.

Note: Passing these self-tests does NOT constitute official common-test passage.
"""
from __future__ import annotations

from decimal import Decimal
import unittest

from main_round.ledger import (
    AppendOnlyLedger,
    FxCandleRecord,
    ParticipantResult,
    QuoteRecord,
    check_cross_audit_gate,
    compute_ranking_mdd,
    rank_participants,
    validate_arbitrage_quotes,
    validate_fx_candle,
)
from main_round.rules import (
    COMMON_TEST_DEADLINE,
    EXTRA_ONE_WAY_COST_RATE,
    FEE_SUBMISSION_DEADLINE,
    GATE_LIQUIDATION_FEE_RATE,
    INITIAL_CAPITAL_KRW,
    ROUNDS,
    STANDARD_TRANSFER_ETA_SECONDS,
    TAKER_FEES,
    UPBIT_BINANCE_TRANSFER_ALLOWED,
    floor_to_step,
    round_krw,
)


class TestFinalizedScheduleAndFees(unittest.TestCase):
    def test_updated_schedule_moved_forward_one_day(self) -> None:
        self.assertEqual(FEE_SUBMISSION_DEADLINE.strftime("%Y-%m-%d %H:%M"), "2027-01-01 18:00")
        self.assertEqual(COMMON_TEST_DEADLINE.strftime("%Y-%m-%d %H:%M"), "2027-01-02 18:00")
        self.assertEqual(ROUNDS[0].start_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-03 09:00")
        self.assertEqual(ROUNDS[0].end_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-10 09:00")
        self.assertEqual(ROUNDS[1].start_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-11 09:00")
        self.assertEqual(ROUNDS[1].end_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-18 09:00")
        self.assertEqual(ROUNDS[2].start_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-19 09:00")
        self.assertEqual(ROUNDS[2].end_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-26 09:00")

    def test_confirmed_taker_fees_and_rounding(self) -> None:
        self.assertEqual(TAKER_FEES["upbit_krw"], Decimal("0.0005"))
        self.assertEqual(TAKER_FEES["binance_usdt_perp"], Decimal("0.0005"))
        self.assertEqual(TAKER_FEES["okx_usdt_perp"], Decimal("0.0005"))
        self.assertEqual(TAKER_FEES["bithumb_krw"], Decimal("0.0025"))
        self.assertEqual(TAKER_FEES["gate_btc_usdt_perp"], Decimal("0.0005"))
        self.assertEqual(
            TAKER_FEES["gate_btc_usdt_perp"] + EXTRA_ONE_WAY_COST_RATE,
            Decimal("0.0010"),
        )
        self.assertEqual(GATE_LIQUIDATION_FEE_RATE, Decimal("0.00075"))
        self.assertNotIn("gate_spot", TAKER_FEES)
        self.assertEqual(floor_to_step(Decimal("1.999"), Decimal("0.1")), Decimal("1.9"))
        self.assertEqual(round_krw(Decimal("5000000.5")), Decimal("5000001"))


class TestItem1ArbitrageQuoteSimultaneity(unittest.TestCase):
    def test_circulation_example_passes_common_check(self) -> None:
        # Example: issued t=0, 3; both received t=4; decision t=5; signal t=-1
        qa = QuoteRecord("upbit_krw", "KRW-BTC", "v1", "buy", Decimal("100"), Decimal("10"), Decimal("0"), Decimal("4"))
        qb = QuoteRecord("bithumb_krw", "KRW-BTC", "v1", "sell", Decimal("101"), Decimal("10"), Decimal("3"), Decimal("4"))
        res = validate_arbitrage_quotes(qa, qb, signal_ts=-1, decision_ts=5, self_max_exchange_ts_diff_s=2)
        self.assertTrue(res["common_ok"])
        self.assertFalse(res["self_risk_ok"])  # optional self limit is separate
        self.assertEqual(res["receipt_diff_s"], Decimal("0"))
        self.assertEqual(res["exchange_ts_diff_s"], Decimal("3"))
        self.assertEqual(res["leg_a"]["quote_age_s"], Decimal("5"))
        self.assertEqual(res["leg_b"]["quote_age_s"], Decimal("2"))

    def test_receipt_diff_over_2s_rejected(self) -> None:
        qa = QuoteRecord("upbit_krw", "KRW-BTC", "v1", "buy", Decimal("100"), Decimal("10"), Decimal("1"), Decimal("2"))
        qb = QuoteRecord("bithumb_krw", "KRW-BTC", "v1", "sell", Decimal("101"), Decimal("10"), Decimal("1"), Decimal("4.01"))
        res = validate_arbitrage_quotes(qa, qb, signal_ts=0, decision_ts=5)
        self.assertFalse(res["common_ok"])
        self.assertIn("receipt_diff_exceeds_2s", res["common_reasons"])

    def test_quote_age_over_5s_rejected(self) -> None:
        qa = QuoteRecord("upbit_krw", "KRW-BTC", "v1", "buy", Decimal("100"), Decimal("10"), Decimal("0"), Decimal("4"))
        qb = QuoteRecord("bithumb_krw", "KRW-BTC", "v1", "sell", Decimal("101"), Decimal("10"), Decimal("3"), Decimal("4"))
        res = validate_arbitrage_quotes(qa, qb, signal_ts=-1, decision_ts=Decimal("5.01"))
        self.assertFalse(res["common_ok"])
        self.assertIn("leg_a:quote_age_exceeds_5s", res["common_reasons"])

    def test_quote_before_signal_rejected(self) -> None:
        qa = QuoteRecord("upbit_krw", "KRW-BTC", "v1", "buy", Decimal("100"), Decimal("10"), Decimal("0"), Decimal("2"))
        qb = QuoteRecord("bithumb_krw", "KRW-BTC", "v1", "sell", Decimal("101"), Decimal("10"), Decimal("1"), Decimal("2"))
        res = validate_arbitrage_quotes(qa, qb, signal_ts=2, decision_ts=5)
        self.assertFalse(res["common_ok"])
        self.assertIn("leg_a:quote_received_before_or_at_signal", res["common_reasons"])


class TestItem2RankingMDDIncludes0730(unittest.TestCase):
    def test_0730_snapshot_changes_rank_as_in_circulation_example(self) -> None:
        # A ends 5,040,000 (+0.8%), 07:30 dipped to 4,900,000 (2% MDD)
        a_snaps = [
            {"kind": "START", "ref_ts": 0, "nav_krw": "5000000"},
            {"kind": "DAILY_0730", "ref_ts": 100, "nav_krw": "4900000"},
            {"kind": "ROUND_END_0900", "ref_ts": 200, "nav_krw": "5040000"},
        ]
        # B ends 5,000,000 (0.0%), hourly dipped to 4,950,000 (1% MDD)
        b_snaps = [
            {"kind": "START", "ref_ts": 0, "nav_krw": "5000000"},
            {"kind": "HOURLY", "ref_ts": 50, "nav_krw": "4950000"},
            {"kind": "ROUND_END_0900", "ref_ts": 200, "nav_krw": "5000000"},
        ]
        mdd_a = compute_ranking_mdd(a_snaps)["max_drawdown_pct"]
        mdd_b = compute_ranking_mdd(b_snaps)["max_drawdown_pct"]
        self.assertEqual(mdd_a, Decimal("2"))
        self.assertEqual(mdd_b, Decimal("1"))

        ranked = rank_participants([
            ParticipantResult("A", Decimal("0.8"), mdd_a),
            ParticipantResult("B", Decimal("0.0"), mdd_b),
        ])
        self.assertEqual([r["name"] for r in ranked], ["B", "A"])


class TestItem3FxReceiptGrace(unittest.TestCase):
    def test_exact_previous_minute_within_60s_grace_settles(self) -> None:
        # ref_ts = 09:00:00 (epoch 3600) -> expected candle 08:59:00~09:00:00 (3540~3600)
        c = FxCandleRecord("upbit_krw_usdt_1m", Decimal("3540"), Decimal("3600"), Decimal("1450"), Decimal("3660"), "raw#1")
        res = validate_fx_candle(c, ref_ts=3600)
        self.assertEqual(res["status"], "SETTLED")
        self.assertTrue(res["ok"])

    def test_over_60s_grace_becomes_pending_hold(self) -> None:
        c = FxCandleRecord("upbit_krw_usdt_1m", Decimal("3540"), Decimal("3600"), Decimal("1450"), Decimal("3660.1"), "raw#2")
        res = validate_fx_candle(c, ref_ts=3600)
        self.assertEqual(res["status"], "PENDING_HOLD")
        self.assertFalse(res["ok"])

    def test_subsequent_candle_forbidden(self) -> None:
        # 09:00~09:01 candle forbidden for 09:00 evaluation
        c = FxCandleRecord("upbit_krw_usdt_1m", Decimal("3600"), Decimal("3660"), Decimal("1455"), Decimal("3660"), "raw#3")
        res = validate_fx_candle(c, ref_ts=3600)
        self.assertEqual(res["status"], "REJECTED")
        self.assertIn("subsequent_candle_forbidden", res["reasons"])

    def test_bithumb_failover_requires_outage_evidence(self) -> None:
        no_ev = FxCandleRecord("bithumb_krw_usdt_1m", Decimal("3540"), Decimal("3600"), Decimal("1451"), Decimal("3610"), "raw#4")
        self.assertEqual(validate_fx_candle(no_ev, ref_ts=3600)["status"], "REJECTED")
        with_ev = FxCandleRecord("bithumb_krw_usdt_1m", Decimal("3540"), Decimal("3600"), Decimal("1451"), Decimal("3610"), "raw#5", outage_evidence="http-503-log")
        self.assertEqual(validate_fx_candle(with_ev, ref_ts=3600)["status"], "SETTLED")

    def test_append_only_provisional_then_settled(self) -> None:
        ledger = AppendOnlyLedger()
        ledger.record_fx_snapshot_event(kind="ROUND_END_0900", ref_ts=3600, fx_candle=None, nav_krw_fn=lambda fx: Decimal("5000000"))
        c = FxCandleRecord("upbit_krw_usdt_1m", Decimal("3540"), Decimal("3600"), Decimal("1450"), Decimal("3625"), "raw#6")
        ledger.record_fx_snapshot_event(kind="ROUND_END_0900", ref_ts=3600, fx_candle=c, nav_krw_fn=lambda fx: fx * Decimal("3500"))
        self.assertEqual(len(ledger.events), 2)
        self.assertEqual(ledger.events[0]["fx_status"], "PROVISIONAL")
        self.assertEqual(ledger.events[1]["fx_status"], "SETTLED")
        self.assertEqual(ledger.ranking_mdd()["count"], 1)


class TestLedgerControlsAndRanking(unittest.TestCase):
    def test_depth_cap_no_reuse_and_fees(self) -> None:
        ledger = AppendOnlyLedger()
        ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
        q = QuoteRecord("upbit_krw", "KRW-BTC", "b1", "buy", Decimal("100000"), Decimal("10"), Decimal("10"), Decimal("11"))
        # 10% cap = 1.0 BTC
        ledger.execute_spot_trade(quote=q, qty="0.6", signal_ts=9, decision_ts=12, base_asset="BTC")
        with self.assertRaises(ValueError):
            ledger.execute_spot_trade(quote=q, qty="0.5", signal_ts=9, decision_ts=12, base_asset="BTC")
        # Fee 0.05% + extra 0.05% = 0.10% on 60,000 KRW = 60 KRW
        self.assertEqual(ledger.balances["upbit_krw"]["KRW"], Decimal("4939940"))
        self.assertEqual(ledger.balances["upbit_krw"]["BTC"], Decimal("0.6"))

    def test_negative_inventory_and_transfer_lock(self) -> None:
        ledger = AppendOnlyLedger()
        ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
        q_sell = QuoteRecord("upbit_krw", "KRW-BTC", "b2", "sell", Decimal("100000"), Decimal("10"), Decimal("10"), Decimal("11"))
        with self.assertRaises(ValueError):
            ledger.execute_spot_trade(quote=q_sell, qty="0.1", signal_ts=9, decision_ts=12, base_asset="BTC")

        ledger.start_transfer(
            transfer_id="tx1",
            from_exchange="upbit_krw",
            to_exchange="okx_usdt_perp",
            asset="KRW",
            amount="100000",
            withdrawal_fee="1000",
            start_ts=100,
            eta_seconds=600,
        )
        with self.assertRaises(ValueError):
            ledger.settle_transfer(transfer_id="tx1", now_ts=699)
        ledger.settle_transfer(transfer_id="tx1", now_ts=700)
        self.assertEqual(ledger.balances["okx_usdt_perp"]["KRW"], Decimal("99000"))

    def test_standard_15m_transfer_eta_for_connected_networks(self) -> None:
        self.assertTrue(UPBIT_BINANCE_TRANSFER_ALLOWED)
        self.assertEqual(STANDARD_TRANSFER_ETA_SECONDS, Decimal("900"))
        ledger = AppendOnlyLedger()
        ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
        ev = ledger.start_transfer(
            transfer_id="tx_ub_trc20",
            from_exchange="upbit_krw",
            to_exchange="binance_usdt_perp",
            asset="KRW",
            amount="200000",
            withdrawal_fee="0",
            start_ts=1000,
            network="TRC-20",
        )
        self.assertEqual(ev["eta_seconds"], "900")
        self.assertEqual(ev["eta_ts"], "1900")
        with self.assertRaises(ValueError):
            ledger.settle_transfer(transfer_id="tx_ub_trc20", now_ts=1899)
        ledger.settle_transfer(transfer_id="tx_ub_trc20", now_ts=1900)
        self.assertEqual(ledger.balances["binance_usdt_perp"]["KRW"], Decimal("200000"))

    def test_three_way_tie_and_bust_rules(self) -> None:
        ranked = rank_participants([
            ParticipantResult("P1", Decimal("10.0"), Decimal("5.0")),
            ParticipantResult("P2", Decimal("9.5"), Decimal("2.0")),
            ParticipantResult("P3", Decimal("9.1"), Decimal("1.0")),
            ParticipantResult("P4", Decimal("-100.0"), Decimal("100.0"), ledger_submitted=True),
            ParticipantResult("P5", Decimal("50.0"), Decimal("1.0"), ledger_submitted=False),
        ])
        self.assertEqual([r["name"] for r in ranked[:4]], ["P3", "P2", "P1", "P4"])
        self.assertEqual(ranked[4]["status"], "NO_LEDGER")


class TestOrganizerConfirmations20261230(unittest.TestCase):
    def test_pending_hold_nav_included_in_ranking_mdd_examples(self) -> None:
        # Example 1: start 5,000,000 -> pending hold 4,900,000 -> end 5,040,000 => 2% MDD
        snaps_1 = [
            {"kind": "START", "ref_ts": 0, "nav_krw": "5000000", "fx_status": "SETTLED"},
            {"kind": "HOURLY", "ref_ts": 3600, "nav_krw": "4900000", "fx_status": "PENDING_HOLD"},
            {"kind": "ROUND_END_0900", "ref_ts": 7200, "nav_krw": "5040000", "fx_status": "SETTLED"},
        ]
        self.assertEqual(compute_ranking_mdd(snaps_1)["max_drawdown_pct"], Decimal("2"))

        # Example 2: start 5,000,000 -> pending hold peak 6,000,000 -> end 5,400,000 => 10% MDD
        snaps_2 = [
            {"kind": "START", "ref_ts": 0, "nav_krw": "5000000", "fx_status": "SETTLED"},
            {"kind": "DAILY_0730", "ref_ts": 3600, "nav_krw": "6000000", "fx_status": "PENDING_HOLD"},
            {"kind": "ROUND_END_0900", "ref_ts": 7200, "nav_krw": "5400000", "fx_status": "SETTLED"},
        ]
        self.assertEqual(compute_ranking_mdd(snaps_2)["max_drawdown_pct"], Decimal("10"))

    def test_ledger_pending_hold_preserves_existing_nav_for_mdd(self) -> None:
        ledger = AppendOnlyLedger()
        ledger.record_snapshot(kind="START", ref_ts=0, nav_krw="5000000", fx_status="SETTLED")
        late_candle = FxCandleRecord("upbit_krw_usdt_1m", Decimal("3540"), Decimal("3600"), Decimal("1450"), Decimal("3661"), "raw#late")
        ev = ledger.record_fx_snapshot_event(
            kind="HOURLY",
            ref_ts=3600,
            fx_candle=late_candle,
            nav_krw_fn=lambda fx: Decimal("9999999"),
            existing_nav_krw="4900000",
        )
        self.assertEqual(ev["fx_status"], "PENDING_HOLD")
        self.assertEqual(ev["nav_krw"], "4900000")
        ledger.record_snapshot(kind="ROUND_END_0900", ref_ts=7200, nav_krw="5040000", fx_status="SETTLED")
        mdd = ledger.ranking_mdd()
        self.assertEqual(mdd["count"], 3)
        self.assertEqual(mdd["max_drawdown_pct"], Decimal("2"))

    def test_missing_fx_candle_after_60s_becomes_pending_hold_in_mdd(self) -> None:
        # 5,000,000 -> 4,900,000 (candle never arrives) -> 5,040,000
        ledger = AppendOnlyLedger()
        ledger.record_snapshot(kind="START", ref_ts=0, nav_krw="5000000", fx_status="SETTLED")

        # Within 60s grace: still PROVISIONAL (excluded from MDD)
        prov = ledger.record_fx_snapshot_event(
            kind="HOURLY",
            ref_ts=3600,
            fx_candle=None,
            nav_krw_fn=lambda fx: Decimal("9999999"),
            existing_nav_krw="4900000",
            now_ts=3660,
        )
        self.assertEqual(prov["fx_status"], "PROVISIONAL")
        self.assertEqual(prov["nav_krw"], "4900000")

        ledger.record_snapshot(kind="ROUND_END_0900", ref_ts=7200, nav_krw="5040000", fx_status="SETTLED")
        self.assertEqual(ledger.ranking_mdd()["max_drawdown_pct"], Decimal("0"))

        # After 60s grace with fx_candle still None: append PENDING_HOLD with same ref_ts and NAV
        hold = ledger.record_fx_snapshot_event(
            kind="HOURLY",
            ref_ts=3600,
            fx_candle=None,
            nav_krw_fn=lambda fx: Decimal("9999999"),
            existing_nav_krw="4900000",
            now_ts=Decimal("3660.1"),
        )
        self.assertEqual(hold["fx_status"], "PENDING_HOLD")
        self.assertEqual(hold["ref_ts"], "3600")
        self.assertEqual(hold["nav_krw"], "4900000")
        self.assertIsNone(hold["fx_candle"])

        mdd = ledger.ranking_mdd()
        self.assertEqual(mdd["count"], 3)
        self.assertEqual(mdd["max_drawdown_pct"], Decimal("2"))

    def test_enforce_standard_15m_transfer_eta(self) -> None:
        ledger = AppendOnlyLedger()
        ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
        with self.assertRaises(ValueError):
            ledger.start_transfer(
                transfer_id="tx_600",
                from_exchange="upbit_krw",
                to_exchange="binance_usdt_perp",
                asset="KRW",
                amount="100000",
                withdrawal_fee="0",
                start_ts=100,
                eta_seconds=600,
                enforce_standard_eta=True,
            )
        with self.assertRaises(ValueError):
            ledger.start_transfer(
                transfer_id="tx_1800",
                from_exchange="upbit_krw",
                to_exchange="binance_usdt_perp",
                asset="KRW",
                amount="100000",
                withdrawal_fee="0",
                start_ts=100,
                eta_seconds=1800,
                enforce_standard_eta=True,
            )
        ev = ledger.start_transfer(
            transfer_id="tx_900",
            from_exchange="upbit_krw",
            to_exchange="binance_usdt_perp",
            asset="KRW",
            amount="100000",
            withdrawal_fee="0",
            start_ts=100,
            eta_seconds=900,
            enforce_standard_eta=True,
        )
        self.assertEqual(ev["eta_seconds"], "900")

    def test_cross_audit_gate_triggers(self) -> None:
        self.assertFalse(
            check_cross_audit_gate(
                prev_cumulative_return_pct="0",
                curr_cumulative_return_pct="15",
                curr_nav_krw="5750000",
            )["triggered"]
        )
        up = check_cross_audit_gate(
            prev_cumulative_return_pct="0",
            curr_cumulative_return_pct="15.01",
            curr_nav_krw="5750500",
        )
        self.assertTrue(up["triggered"])
        self.assertIn("daily_return_delta_exceeds_15pp", up["reasons"])

        down = check_cross_audit_gate(
            prev_cumulative_return_pct="10",
            curr_cumulative_return_pct="-6",
            curr_nav_krw="4700000",
        )
        self.assertTrue(down["triggered"])
        self.assertIn("daily_return_delta_exceeds_15pp", down["reasons"])

        nav10m = check_cross_audit_gate(
            prev_cumulative_return_pct="95",
            curr_cumulative_return_pct="100",
            curr_nav_krw="10000000",
        )
        self.assertTrue(nav10m["triggered"])
        self.assertIn("nav_reached_10m_krw", nav10m["reasons"])

        end_gate = check_cross_audit_gate(
            prev_cumulative_return_pct="1",
            curr_cumulative_return_pct="2",
            curr_nav_krw="5100000",
            is_round_end=True,
        )
        self.assertTrue(end_gate["triggered"])
        self.assertIn("round_end_audit", end_gate["reasons"])


if __name__ == "__main__":
    unittest.main()
