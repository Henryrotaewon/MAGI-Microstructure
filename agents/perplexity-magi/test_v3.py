"""Unit tests for Perplexity MAGI Arena v3 upgrades (no network calls)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import strategy as S
import run as R


def test_walk_orderbook_exact():
    units = [
        {"ask_price": 100.0, "ask_size": 10.0, "bid_price": 99.8, "bid_size": 10.0},
        {"ask_price": 100.5, "ask_size": 20.0, "bid_price": 99.5, "bid_size": 20.0},
    ]
    # Buy 2000 KRW: 1000 KRW @ 100 (10 qty) + 1000 KRW @ 100.5 (9.9502487... qty)
    res = S.walk_orderbook(units, 2000.0, side="buy")
    assert res is not None
    expected_qty = 10.0 + 1000.0 / 100.5
    expected_vwap = 2000.0 / expected_qty
    assert abs(res["vwap"] - expected_vwap) < 1e-6
    assert abs(res["filled_ratio"] - 1.0) < 1e-6
    assert res["spread"] < S.MAX_SPREAD
    assert res["impact"] > 0

    # Sell 1500 KRW: 998 KRW @ 99.8 + 502 KRW @ 99.5
    res_s = S.walk_orderbook(units, 1500.0, side="sell")
    assert res_s is not None
    assert abs(res_s["filled_ratio"] - 1.0) < 1e-6
    assert res_s["vwap"] < 99.8

    # Partial fill when order exceeds book depth
    res_p = S.walk_orderbook(units, 10000.0, side="buy")
    assert res_p["filled_ratio"] < 0.5


def test_spread_gate_blocks_thin_book():
    # Mimics KRW-AHT live spread ~0.795%
    units = [
        {"ask_price": 0.758, "ask_size": 10_000_000, "bid_price": 0.752, "bid_size": 10_000_000},
    ]
    res = S.walk_orderbook(units, 2_500_000.0, side="buy")
    assert res["spread"] > S.MAX_SPREAD


def test_closed_bar_features_ignores_forming_candle():
    # Newest-first: cs[0] has an extreme unclosed spike that must be ignored
    cs = []
    for i in range(40):
        cs.append({
            "trade_price": 100.0,
            "candle_acc_trade_price": 1000.0,
            "candle_date_time_utc": f"2026-12-25T{(39-i)%24:02d}:00:00",
        })
    cs[0]["trade_price"] = 999.0  # forming candle spike
    cs[0]["candle_acc_trade_price"] = 999_999.0
    f_closed = S.features(cs, use_closed=True)
    f_open = S.features(cs, use_closed=False)
    assert f_closed is not None
    assert abs(f_closed["r6"]) < 1e-9
    assert f_closed["price"] == 100.0
    assert f_open["r6"] > 5.0


def test_cycle_universe_drop_and_liquidity_gate():
    orig_safe = S.safe_markets
    orig_tk = S.tickers
    orig_bars = S.bars
    orig_b15 = S.bars_15m
    orig_obs = S.orderbooks

    try:
        # 31 markets; KRW-OLD falls outside top-30 turnover -> universe_drop
        mkts = [f"KRW-C{i}" for i in range(30)] + ["KRW-OLD", "KRW-BTC"]
        S.safe_markets = lambda: mkts
        tk = {
            m: {"trade_price": 100.0, "acc_trade_price_24h": 1e9 - i * 1e6}
            for i, m in enumerate(mkts)
        }
        tk["KRW-OLD"]["acc_trade_price_24h"] = 100.0  # outside top 30
        tk["KRW-BTC"]["acc_trade_price_24h"] = 2e9
        S.tickers = lambda ms: tk

        def fake_bars(m, n=48):
            out = []
            for i in range(n):
                p = 100.0
                v = 1000.0
                if m == "KRW-C0" and i in (1, 2, 3, 4, 5, 6):
                    p = 108.0  # +8% closed 6h return
                    v = 3000.0
                if m == "KRW-C1" and i in (1, 2, 3, 4, 5, 6):
                    p = 106.0  # +6% closed 6h return
                    v = 3000.0
                out.append({
                    "trade_price": p,
                    "candle_acc_trade_price": v,
                    "candle_date_time_utc": "2026-12-25T08:00:00",
                })
            return out

        S.bars = fake_bars
        S.bars_15m = lambda m, n=16: [
            {"candle_date_time_utc": "2026-12-25T08:30:00", "high_price": 101.0}
        ]
        S.orderbooks = lambda ms: {
            # KRW-C0 has wide spread (0.80%) -> must be skipped!
            "KRW-C0": [{"ask_price": 100.4, "ask_size": 100_000, "bid_price": 99.6, "bid_size": 100_000}],
            # KRW-C1 has tight spread (0.10%) -> must be bought!
            "KRW-C1": [{"ask_price": 100.05, "ask_size": 100_000, "bid_price": 99.95, "bid_size": 100_000}],
            # KRW-OLD exit book
            "KRW-OLD": [{"ask_price": 100.1, "ask_size": 100_000, "bid_price": 99.9, "bid_size": 100_000}],
        }

        st = {
            "created": "2026-12-25T00:00:00+00:00",
            "initial_capital": 5_000_000.0,
            "cash": 3_000_000.0,
            "positions": {
                "KRW-OLD": {"qty": 20000.0, "entry": 100.0, "cost": 2_000_000.0,
                            "ts": time.time() - 3600, "peak": 100.0, "last": 100.0,
                            "signal": {"r6": 0.05, "r24": 0.05, "vr": 2.0, "rank": 1}},
            },
            "trades": [], "nav_log": [], "daily": {}, "runs": 0, "errors": [],
            "start_ts": time.time() - 3600,
        }

        st, v = R.cycle(st)
        assert st["strategy_version"] == S.STRATEGY_VERSION
        assert len(st["trades"]) == 1
        assert st["trades"][0]["market"] == "KRW-OLD"
        assert st["trades"][0]["why"] == "universe_drop"
        assert st["trades"][0]["exec_mode"] == "orderbook_vwap"
        assert "KRW-C0" not in st["positions"], "wide spread coin should be skipped"
        assert "KRW-C1" in st["positions"], "tight spread coin should be entered"
        assert st["positions"]["KRW-C1"]["exec_mode"] == "orderbook_vwap"
        assert st["ob_nav_est"] > 0
    finally:
        S.safe_markets = orig_safe
        S.tickers = orig_tk
        S.bars = orig_bars
        S.bars_15m = orig_b15
        S.orderbooks = orig_obs


if __name__ == "__main__":
    test_walk_orderbook_exact()
    test_spread_gate_blocks_thin_book()
    test_closed_bar_features_ignores_forming_candle()
    test_cycle_universe_drop_and_liquidity_gate()
    print("ALL v3 TESTS PASSED")
