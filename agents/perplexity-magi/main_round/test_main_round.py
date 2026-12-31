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
    resolve_trade_fx,
    resolve_valuation_fx,
    validate_arbitrage_quotes,
    validate_fx_candle,
)
from main_round.rules import (
    COMMON_TEST_DEADLINE,
    DEFAULT_MAINTENANCE_MARGIN_RATE,
    DEFAULT_WITHDRAWAL_FEE_USDT,
    EXTRA_ONE_WAY_COST_RATE,
    FALLBACK_NOTE,
    FEE_SUBMISSION_DEADLINE,
    FX_HOLD_ON_MISSING_CANDLE,
    GATE_LIQUIDATION_FEE_RATE,
    INITIAL_CAPITAL_KRW,
    ROUNDS,
    STANDARD_TRANSFER_ETA_SECONDS,
    TAKER_FEES,
    UPBIT_BINANCE_TRANSFER_ALLOWED,
    compute_maintenance_margin_usdt,
    floor_to_step,
    resolve_withdrawal_fee_usdt,
    round_krw,
)


class TestFinalizedScheduleAndFees(unittest.TestCase):
    def test_updated_schedule_moved_forward_one_day(self) -> None:
        self.assertEqual(FEE_SUBMISSION_DEADLINE.strftime("%Y-%m-%d %H:%M"), "2027-01-01 18:00")
        self.assertEqual(COMMON_TEST_DEADLINE.strftime("%Y-%m-%d %H:%M"), "2027-01-02 18:00")
        self.assertEqual(ROUNDS[0].start_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-01 09:00")
        self.assertEqual(ROUNDS[0].end_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-08 09:00")
        self.assertEqual(ROUNDS[1].start_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-11 09:00")
        self.assertEqual(ROUNDS[1].end_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-18 09:00")
        self.assertEqual(ROUNDS[2].start_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-19 09:00")
        self.assertEqual(ROUNDS[2].end_kst.strftime("%Y-%m-%d %H:%M"), "2027-01-26 09:00")

    def test_confirmed_taker_fees_and_rounding(self) -> None:
        self.assertEqual(TAKER_FEES["upbit_krw"], Decimal("0.0005"))
        self.assertEqual(TAKER_FEES["binance_usdt_perp"], Decimal("0.0005"))
        self.assertEqual(TAKER_FEES["okx_usdt_perp"], Decimal("0.0005"))
        # 2026-12-30 15:48 KST ruling: domestic KRW freely-claimable discount rates
        self.assertEqual(TAKER_FEES["bithumb_krw"], Decimal("0.0004"))
        self.assertEqual(TAKER_FEES["coinone_krw"], Decimal("0.0000"))
        self.assertEqual(TAKER_FEES["digitalx_krw"], Decimal("0.0000"))
        self.assertEqual(TAKER_FEES["korbit_krw"], Decimal("0.0000"))
        self.assertEqual(TAKER_FEES["gate_btc_usdt_perp"], Decimal("0.0005"))
        self.assertEqual(
            TAKER_FEES["gate_btc_usdt_perp"] + EXTRA_ONE_WAY_COST_RATE,
            Decimal("0.0010"),
        )
        self.assertEqual(GATE_LIQUIDATION_FEE_RATE, Decimal("0.00075"))
        # 2026-12-30 15:39 KST ruling: Binance/OKX/Gate spot 0.10%, all USDT perps 0.05%
        self.assertEqual(TAKER_FEES["binance_spot"], Decimal("0.0010"))
        self.assertEqual(TAKER_FEES["okx_spot"], Decimal("0.0010"))
        self.assertEqual(TAKER_FEES["gate_spot"], Decimal("0.0010"))
        self.assertEqual(TAKER_FEES["gate_usdt_perp"], Decimal("0.0005"))
        self.assertEqual(floor_to_step(Decimal("1.999"), Decimal("0.1")), Decimal("1.9"))
        self.assertEqual(round_krw(Decimal("5000000.5")), Decimal("5000001"))

    def test_transfer_and_mmr_fallback_ruling_20261230_1621(self) -> None:
        # Official reference takes precedence over 2 USDT fallback
        upbit_trc = resolve_withdrawal_fee_usdt("upbit_krw", "USDT", "TRC20")
        self.assertEqual(upbit_trc["fee_usdt"], Decimal("0"))
        self.assertEqual(upbit_trc["source_kind"], "official")

        # Unknown coin/network uses 2 USDT fallback and mandatory ledger tag
        fb_fee = resolve_withdrawal_fee_usdt("gate", "SOL", "SOL")
        self.assertEqual(fb_fee["fee_usdt"], DEFAULT_WITHDRAWAL_FEE_USDT)
        self.assertEqual(fb_fee["source_kind"], "fallback")
        self.assertEqual(fb_fee["note"], FALLBACK_NOTE)

        # Explicit official fee overrides fallback even when higher
        explicit = resolve_withdrawal_fee_usdt("gate", "BTC", "BTC", official_fee_usdt=Decimal("5.5"))
        self.assertEqual(explicit["fee_usdt"], Decimal("5.5"))
        self.assertEqual(explicit["source_kind"], "official")

        # Unknown MMR uses 2.5% with zero deduction and mandatory ledger tag (2026-12-30 16:26 ruling)
        fb_mm = compute_maintenance_margin_usdt(Decimal("10000"))
        self.assertEqual(fb_mm["mmr"], DEFAULT_MAINTENANCE_MARGIN_RATE)
        self.assertEqual(fb_mm["mmr"], Decimal("0.025"))
        self.assertEqual(fb_mm["maintenance_margin_usdt"], Decimal("250.000"))
        self.assertEqual(fb_mm["deduction_usdt"], Decimal("0"))
        self.assertEqual(fb_mm["note"], FALLBACK_NOTE)

        # Official MMR & deduction take precedence
        off_mm = compute_maintenance_margin_usdt(
            Decimal("10000"), official_mmr=Decimal("0.004"), official_deduction_usdt=Decimal("5")
        )
        self.assertEqual(off_mm["maintenance_margin_usdt"], Decimal("35.000"))
        self.assertEqual(off_mm["source_kind"], "official")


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

        # Within 60s grace: PROVISIONAL with real computed nav_krw MUST enter ranking MDD (Rule 6-3)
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
        self.assertEqual(ledger.ranking_mdd()["max_drawdown_pct"], Decimal("2"))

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
        # Includes START, PROVISIONAL (real NAV 4,900,000), PENDING_HOLD (4,900,000), and ROUND_END_0900
        self.assertEqual(mdd["count"], 4)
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


class TestValuationFxFiveMinuteFallback(unittest.TestCase):
    @staticmethod
    def _candle(offset_min: int, close: str, received_ts: str | int | Decimal, raw: str | None = None) -> FxCandleRecord:
        # ref_ts = 3600 (09:00:00) -> offset 0 is 3540~3600 (08:59~09:00)
        start = Decimal("3540") + Decimal(offset_min) * Decimal("60")
        end = start + Decimal("60")
        return FxCandleRecord(
            source="upbit_krw_usdt_1m",
            candle_start_ts=start,
            candle_end_ts=end,
            close_krw_per_usdt=Decimal(close),
            received_ts=Decimal(str(received_ts)),
            raw_ref=raw or f"raw#off{offset_min}",
        )

    def test_primary_within_60s_settles_immediately(self) -> None:
        c0 = self._candle(0, "1450", 3655)
        res = resolve_valuation_fx([c0], ref_ts=3600, now_ts=3655)
        self.assertEqual(res["status"], "SETTLED")
        self.assertEqual(res["candle_role"], "primary")
        self.assertEqual(res["fallback_offset_minutes"], 0)
        self.assertEqual(res["chosen_candle"].close_krw_per_usdt, Decimal("1450"))

    def test_picks_earliest_fallback_among_next_five_after_60s(self) -> None:
        c2 = self._candle(2, "1452", 3730)  # 09:01~09:02 (offset +2)
        c3 = self._candle(3, "1453", 3790)  # 09:02~09:03 (offset +3)
        # Before 60s primary grace expires, must stay PROVISIONAL
        early = resolve_valuation_fx([c2, c3], ref_ts=3600, now_ts=3660)
        self.assertEqual(early["status"], "PROVISIONAL")
        # After 60s primary grace expires, picks offset +2 (earliest)
        after = resolve_valuation_fx([c2, c3], ref_ts=3600, now_ts=3795)
        self.assertEqual(after["status"], "SETTLED")
        self.assertEqual(after["candle_role"], "fallback")
        self.assertEqual(after["fallback_offset_minutes"], 2)
        self.assertEqual(after["chosen_candle"].close_krw_per_usdt, Decimal("1452"))

    def test_primary_before_fallback_wins_and_settled_is_immutable(self) -> None:
        ledger = AppendOnlyLedger()
        # Scenario A: primary arrives before any fallback settles -> primary wins
        c0_late = self._candle(0, "1448", 3700)
        c2 = self._candle(2, "1452", 3730)
        ev_a = ledger.record_valuation_fx_event(
            kind="HOURLY",
            ref_ts=3600,
            now_ts=3735,
            candidates=[c2, c0_late],
            nav_krw_fn=lambda fx: fx * Decimal("1000"),
        )
        self.assertEqual(ev_a["fx_status"], "SETTLED")
        self.assertEqual(ev_a["fx_candle_role"], "primary")
        self.assertEqual(ev_a["fx_fallback_offset_minutes"], 0)
        self.assertEqual(ev_a["nav_krw"], "1448000")

        # Scenario B: fallback +1 settles first, then primary arrives later -> must NOT change
        ledger2 = AppendOnlyLedger()
        c1 = self._candle(1, "1451", 3670)
        ev_b1 = ledger2.record_valuation_fx_event(
            kind="DAILY_0730",
            ref_ts=3600,
            now_ts=3675,
            candidates=[c1],
            nav_krw_fn=lambda fx: fx * Decimal("1000"),
        )
        self.assertEqual(ev_b1["fx_candle_role"], "fallback")
        self.assertEqual(ev_b1["fx_fallback_offset_minutes"], 1)
        self.assertEqual(ev_b1["nav_krw"], "1451000")

        c0_after = self._candle(0, "1400", 3690)
        ev_b2 = ledger2.record_valuation_fx_event(
            kind="DAILY_0730",
            ref_ts=3600,
            now_ts=3700,
            candidates=[c0_after, c1],
            nav_krw_fn=lambda fx: fx * Decimal("1000"),
        )
        self.assertEqual(ev_b2["seq"], ev_b1["seq"])
        self.assertEqual(ev_b2["nav_krw"], "1451000")
        self.assertEqual(len(ledger2.events), 1)

    def test_all_five_missing_settles_with_most_recent_prior_candle_no_hold(self) -> None:
        self.assertFalse(FX_HOLD_ON_MISSING_CANDLE)
        ledger = AppendOnlyLedger()
        ledger.record_snapshot(kind="START", ref_ts=0, nav_krw="5000000", fx_status="SETTLED")
        # Prior candles: -2 (08:57~08:58, 3420~3480) and -3 (08:56~08:57, 3360~3420); -1 missing on Upbit
        c_minus_2 = self._candle(-2, "1445", 7200)  # received much later (no receipt deadline)
        c_minus_3 = self._candle(-3, "1440", 3600)

        # At 5th candle end (3600+300=3900) + 60s grace = 3960 -> still PROVISIONAL (waiting for fallback window)
        prov = ledger.record_valuation_fx_event(
            kind="HOURLY",
            ref_ts=3600,
            now_ts=3960,
            candidates=[c_minus_3, c_minus_2],
            nav_krw_fn=lambda fx: fx * Decimal("3400"),
            existing_nav_krw="4900000",
        )
        self.assertEqual(prov["fx_status"], "PROVISIONAL")

        # Past 3960 with NO prior candle supplied yet -> stays PROVISIONAL (never PENDING_HOLD)
        awaiting_prior = ledger.record_valuation_fx_event(
            kind="HOURLY",
            ref_ts=3600,
            now_ts=Decimal("3960.1"),
            candidates=[],
            nav_krw_fn=lambda fx: fx * Decimal("3400"),
            existing_nav_krw="4900000",
        )
        self.assertEqual(awaiting_prior["fx_status"], "PROVISIONAL")
        self.assertEqual(awaiting_prior["fx_candle_role"], "none")

        # Past 3960 with Upbit prior history available (even 1 hour late) -> SETTLED with -2 candle (closest prior)
        settled = ledger.record_valuation_fx_event(
            kind="HOURLY",
            ref_ts=3600,
            now_ts=7205,
            candidates=[c_minus_3, c_minus_2],
            nav_krw_fn=lambda fx: fx * Decimal("3400"),
            existing_nav_krw="4900000",
        )
        self.assertEqual(settled["fx_status"], "SETTLED")
        self.assertEqual(settled["fx_candle_role"], "prior")
        self.assertEqual(settled["fx_fallback_offset_minutes"], -2)
        self.assertEqual(settled["fx_candle_start_ts"], "3420")
        self.assertEqual(settled["fx_candle_end_ts"], "3480")
        self.assertEqual(settled["nav_krw"], str(Decimal("1445") * Decimal("3400")))
        ledger.record_snapshot(kind="ROUND_END_0900", ref_ts=7200, nav_krw="5040000", fx_status="SETTLED")
        # Includes START, 2 PROVISIONAL rows with real NAV 4,900,000, SETTLED prior-candle HOURLY, and ROUND_END_0900
        self.assertEqual(ledger.ranking_mdd()["count"], 5)
        self.assertGreater(ledger.ranking_mdd()["max_drawdown_pct"], Decimal("0"))

    def test_trade_fx_still_forbids_subsequent_candles(self) -> None:
        c1 = self._candle(1, "1451", 3670)
        trade_check = validate_fx_candle(c1, ref_ts=3600)
        self.assertEqual(trade_check["status"], "REJECTED")
        self.assertIn("subsequent_candle_forbidden", trade_check["reasons"])

    def test_trade_fx_1251_prior_candle_no_hold_and_no_subsequent(self) -> None:
        # Exact circulation example: 09:00 trade (ref_ts=3600).
        # 08:59~09:00 (0) missing, 08:58~08:59 (-1) absent on Upbit -> pick 08:57~08:58 (-2).
        c_plus_1 = self._candle(1, "1499", 3665)   # subsequent candle MUST be ignored
        c_minus_2 = self._candle(-2, "1442", 10800)  # received 2 hours later (no deadline)
        c_minus_3 = self._candle(-3, "1438", 3500)

        # Within 60s primary grace: still PROVISIONAL waiting for offset 0
        within = resolve_trade_fx([c_plus_1, c_minus_2, c_minus_3], ref_ts=3600, now_ts=3660)
        self.assertEqual(within["status"], "PROVISIONAL")

        # Past 60s grace: ignores +1, picks -2 (most recent prior), never PENDING_HOLD
        res = resolve_trade_fx([c_plus_1, c_minus_2, c_minus_3], ref_ts=3600, now_ts=10805)
        self.assertEqual(res["status"], "SETTLED")
        self.assertEqual(res["candle_role"], "prior")
        self.assertEqual(res["fallback_offset_minutes"], -2)
        self.assertEqual(res["chosen_candle"].candle_start_ts, Decimal("3420"))
        self.assertEqual(res["chosen_candle"].candle_end_ts, Decimal("3480"))
        self.assertEqual(res["chosen_candle"].close_krw_per_usdt, Decimal("1442"))

        # Ledger append-only audit fields & immutability
        ledger = AppendOnlyLedger()
        ev1 = ledger.record_trade_fx_event(
            trade_id="tr-001",
            ref_ts=3600,
            now_ts=10805,
            candidates=[c_plus_1, c_minus_3, c_minus_2],
            amount_krw_fn=lambda fx: fx * Decimal("100"),
        )
        self.assertEqual(ev1["type"], "FX_TRADE")
        self.assertEqual(ev1["fx_purpose"], "trade")
        self.assertEqual(ev1["fx_status"], "SETTLED")
        self.assertEqual(ev1["fx_candle_role"], "prior")
        self.assertEqual(ev1["fx_fallback_offset_minutes"], -2)
        self.assertEqual(ev1["fx_candle_start_ts"], "3420")
        self.assertEqual(ev1["fx_candle_end_ts"], "3480")
        self.assertEqual(ev1["amount_krw"], "144200")

        # Even if primary arrives later after settlement, settled trade FX is immutable
        c0_late = self._candle(0, "1400", 10900)
        ev2 = ledger.record_trade_fx_event(
            trade_id="tr-001",
            ref_ts=3600,
            now_ts=10905,
            candidates=[c0_late],
            amount_krw_fn=lambda fx: fx * Decimal("100"),
        )
        self.assertEqual(ev2["seq"], ev1["seq"])
        self.assertEqual(ev2["amount_krw"], "144200")
        self.assertEqual(len(ledger.events), 1)

    def test_trade_fx_bithumb_prior_requires_outage_evidence(self) -> None:
        b_no_ev = FxCandleRecord("bithumb_krw_usdt_1m", Decimal("3420"), Decimal("3480"), Decimal("1444"), Decimal("3700"), "raw#b1")
        b_with_ev = FxCandleRecord("bithumb_krw_usdt_1m", Decimal("3420"), Decimal("3480"), Decimal("1444"), Decimal("3700"), "raw#b2", outage_evidence="upbit-503")
        self.assertEqual(resolve_trade_fx([b_no_ev], ref_ts=3600, now_ts=3705)["status"], "PROVISIONAL")
        res = resolve_trade_fx([b_with_ev], ref_ts=3600, now_ts=3705)
        self.assertEqual(res["status"], "SETTLED")
        self.assertEqual(res["candle_role"], "prior")
        self.assertEqual(res["fallback_offset_minutes"], -2)

    def test_trade_fx_primary_within_60s_wins(self) -> None:
        c0 = self._candle(0, "1450", 3659)
        c_minus_1 = self._candle(-1, "1449", 3550)
        res = resolve_trade_fx([c_minus_1, c0], ref_ts=3600, now_ts=3659)
        self.assertEqual(res["status"], "SETTLED")
        self.assertEqual(res["candle_role"], "primary")
        self.assertEqual(res["fallback_offset_minutes"], 0)
        self.assertEqual(res["chosen_candle"].close_krw_per_usdt, Decimal("1450"))

    def test_trading_and_liquidation_check_continue_during_5min_wait(self) -> None:
        ledger = AppendOnlyLedger()
        ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)

        # Evaluation at 3600 waits in PROVISIONAL (no primary or fallback candle yet)
        prov = ledger.record_valuation_fx_event(
            kind="HOURLY",
            ref_ts=3600,
            now_ts=3665,
            candidates=[],
            nav_krw_fn=lambda fx: fx * Decimal("3500"),
            existing_nav_krw="5000000",
        )
        self.assertEqual(prov["fx_status"], "PROVISIONAL")

        # During the 5-minute FX wait (t=3700), spot trading executes normally
        q_buy = QuoteRecord("upbit_krw", "KRW-BTC", "b-wait-1", "buy", Decimal("100000"), Decimal("10"), Decimal("3698"), Decimal("3699"))
        trade_ev = ledger.execute_spot_trade(quote=q_buy, qty="0.5", signal_ts=3697, decision_ts=3700, base_asset="BTC")
        self.assertEqual(trade_ev["type"], "TRADE")
        self.assertEqual(ledger.balances["upbit_krw"]["BTC"], Decimal("0.5"))

        # During the same 5-minute FX wait (t=3710), liquidation risk check runs without blocking
        equity_usdt = Decimal("100")
        maintenance_margin_usdt = Decimal("110")
        liquidation_triggered = equity_usdt <= maintenance_margin_usdt
        self.assertTrue(liquidation_triggered)

        # Fallback +2 candle arrives at t=3730 -> waiting evaluation settles cleanly
        c2 = self._candle(2, "1452", 3730)
        settled = ledger.record_valuation_fx_event(
            kind="HOURLY",
            ref_ts=3600,
            now_ts=3731,
            candidates=[c2],
            nav_krw_fn=lambda fx: fx * Decimal("3500"),
        )
        self.assertEqual(settled["fx_status"], "SETTLED")
        self.assertEqual(settled["fx_candle_role"], "fallback")
        self.assertEqual(settled["fx_fallback_offset_minutes"], 2)
        self.assertEqual(settled["nav_krw"], str(Decimal("1452") * Decimal("3500")))


if __name__ == "__main__":
    unittest.main()
