"""Unit tests for multi-factor alpha ranking (whale flow, OBI, kimp, L/S crowding, funding)."""
from decimal import Decimal
import unittest

from main_round.alpha_signals import (
    AlphaMetrics,
    compute_obi,
    compute_perp_alpha_rank,
    compute_spot_alpha_score,
    compute_spread_bps,
    compute_whale_and_taker_flow,
)


class TestAlphaSignals(unittest.TestCase):
    def test_obi_and_spread(self):
        units = [
            {"bid_price": "100", "bid_size": "30", "ask_price": "100.2", "ask_size": "10"},
            {"bid_price": "99.9", "bid_size": "20", "ask_price": "100.3", "ask_size": "10"},
        ]
        obi = compute_obi(units, top_n=10)
        self.assertGreater(obi, 0.3)
        spread = compute_spread_bps(units)
        self.assertAlmostEqual(spread, 19.98, places=1)

    def test_whale_and_taker_flow(self):
        ticks = [
            {"trade_price": "1000", "trade_volume": "50000", "ask_bid": "BID"},   # 50M whale buy
            {"trade_price": "1000", "trade_volume": "10000", "ask_bid": "ASK"},   # 10M retail sell
            {"trade_price": "1000", "trade_volume": "20000", "ask_bid": "ASK"},   # 20M retail sell
        ]
        fl = compute_whale_and_taker_flow(ticks, whale_threshold_krw=30_000_000)
        self.assertEqual(fl["whale_net_krw"], 50_000_000.0)
        self.assertEqual(fl["whale_imb"], 1.0)
        self.assertGreater(fl["taker_imb"], 0.0)

    def test_spot_alpha_prefers_liquid_whale_buy_over_wide_overheated(self):
        base = 0.05
        good = AlphaMetrics(
            symbol="KRW-SUI", obi=0.35, spread_bps=8.0, taker_imb=0.6,
            whale_imb=0.8, kimp_pct=-0.15, ls_ratio=1.8,
        )
        bad = AlphaMetrics(
            symbol="KRW-ADA", obi=-0.4, spread_bps=57.0, taker_imb=-0.5,
            whale_imb=-0.7, kimp_pct=0.9, ls_ratio=3.5,
        )
        self.assertGreater(
            compute_spot_alpha_score(base, good),
            compute_spot_alpha_score(base, bad),
        )
        self.assertEqual(compute_spot_alpha_score(base, None), base)

    def test_perp_rank_prefers_high_funding_and_avoids_neg_funding_short_trap(self):
        clean_short = compute_perp_alpha_rank(
            signal="short_momentum", ret_6h=Decimal("-0.04"), vol_ratio=Decimal("2.0"),
            funding_rate=Decimal("0.0001"), ls_ratio=3.2, kimp_pct=0.35, obi=-0.4, whale_imb=-0.7,
        )
        trap_short = compute_perp_alpha_rank(
            signal="short_momentum", ret_6h=Decimal("-0.01"), vol_ratio=Decimal("0.5"),
            funding_rate=Decimal("-0.0005"), ls_ratio=1.1, kimp_pct=-0.2, obi=0.3, whale_imb=0.5,
        )
        self.assertGreater(clean_short, trap_short)

        high_carry = compute_perp_alpha_rank(
            signal="funding_carry", ret_6h=Decimal("0.01"), vol_ratio=Decimal("1.0"),
            funding_rate=Decimal("0.0001"), ls_ratio=1.1,
        )
        low_carry = compute_perp_alpha_rank(
            signal="funding_carry", ret_6h=Decimal("0.01"), vol_ratio=Decimal("1.0"),
            funding_rate=Decimal("0.00003"), ls_ratio=3.3,
        )
        self.assertGreater(high_carry, low_carry)


if __name__ == "__main__":
    unittest.main()
