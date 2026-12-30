"""Unit tests for live market-data/FX adapter, hash-chain verifier, and Round 1 scheduler."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import unittest

from main_round.ledger import AppendOnlyLedger
from main_round.live_feed import (
    fetch_fx_candidates_with_failover,
    fetch_upbit_fx_candles,
    parse_bithumb_fx_candles,
    parse_upbit_orderbook,
    verify_ledger_hash_chain,
)
from main_round.main_round_runner import classify_snapshot_kind, is_in_round_window
from main_round.rules import FX_FAILOVER_SOURCE, FX_PRIMARY_SOURCE, KST


class TestLiveFeedAndScheduler(unittest.TestCase):
    def test_parse_upbit_orderbook_buy_and_sell(self) -> None:
        sample = [{
            "market": "KRW-BTC",
            "timestamp": 1798610876182,
            "orderbook_units": [{
                "ask_price": 65627000,
                "bid_price": 65611000,
                "ask_size": 0.5,
                "bid_size": 0.4,
            }],
        }]
        recv = Decimal("1798610876.500000")
        buy_q = parse_upbit_orderbook(sample, side="buy", received_ts=recv)[0]
        sell_q = parse_upbit_orderbook(sample, side="sell", received_ts=recv)[0]
        self.assertEqual(buy_q.exchange, "upbit_krw")
        self.assertEqual(buy_q.price, Decimal("65627000"))
        self.assertEqual(buy_q.available_qty, Decimal("0.5"))
        self.assertEqual(sell_q.price, Decimal("65611000"))
        self.assertEqual(sell_q.available_qty, Decimal("0.4"))
        self.assertEqual(buy_q.exchange_ts, Decimal("1798610876.182"))

    def test_upbit_fx_prior_candle_lookup_when_primary_missing(self) -> None:
        calls: list[str] = []

        def fake_get(url: str, _timeout: float):
            calls.append(url)
            if "to=" in url:
                return [{
                    "market": "KRW-USDT",
                    "candle_date_time_utc": "2026-12-30T06:04:00",
                    "trade_price": 1347.0,
                }]
            # Missing both 06:06 (primary) and <=06:05 in recent batch
            return [{
                "market": "KRW-USDT",
                "candle_date_time_utc": "2026-12-30T06:07:00",
                "trade_price": 1348.0,
            }]

        # ref_ts = 2026-12-30T06:07:10Z -> primary candle is 06:06~06:07
        ref_ts = Decimal(str(int(datetime(2026, 12, 30, 6, 7, 10, tzinfo=timezone.utc).timestamp())))
        candles = fetch_upbit_fx_candles(ref_ts=ref_ts, count=2, http_get=fake_get)
        self.assertEqual(len(calls), 2)
        self.assertIn("to=2026-12-30T06%3A06%3A00Z", calls[1])
        self.assertEqual(len(candles), 2)
        self.assertTrue(all(c.source == FX_PRIMARY_SOURCE for c in candles))
        self.assertEqual(min(c.close_krw_per_usdt for c in candles), Decimal("1347.0"))

    def test_bithumb_failover_requires_outage_evidence(self) -> None:
        payload = {"status": "0000", "data": [[1798598880000, "1349", "1348", "1349", "1348", "100"]]}
        with self.assertRaises(ValueError):
            parse_bithumb_fx_candles(payload, received_ts=Decimal("1798599000"), outage_evidence="")

        def failing_get(url: str, _timeout: float):
            if "upbit.com" in url:
                raise RuntimeError("HTTP 503")
            return payload

        ref_ts = Decimal("1798598950")
        candles, evidence = fetch_fx_candidates_with_failover(ref_ts=ref_ts, http_get=failing_get)
        self.assertIsNotNone(evidence)
        self.assertIn("RuntimeError", evidence or "")
        self.assertEqual(candles[0].source, FX_FAILOVER_SOURCE)
        self.assertEqual(candles[0].outage_evidence, evidence)

    def test_hash_chain_verification_detects_tampering(self) -> None:
        ledger = AppendOnlyLedger()
        ledger.init_cash("upbit_krw")
        ok = verify_ledger_hash_chain(ledger.events)
        self.assertTrue(ok["ok"])
        tampered = [dict(ledger.events[0], amount_krw="9999999")]
        bad = verify_ledger_hash_chain(tampered)
        self.assertFalse(bad["ok"])

    def test_round1_window_and_snapshot_classification_with_drift(self) -> None:
        before = datetime(2027, 1, 2, 23, 59, 59, tzinfo=timezone.utc)
        start = datetime(2027, 1, 3, 0, 0, 0, tzinfo=timezone.utc)
        end = datetime(2027, 1, 10, 0, 0, 0, tzinfo=timezone.utc)
        self.assertFalse(is_in_round_window(before))
        self.assertTrue(is_in_round_window(start))
        self.assertFalse(is_in_round_window(end))

        # GitHub cron drift: 09:04 KST on start day -> START once, then skipped on repeat
        kind, key = classify_snapshot_kind(datetime(2027, 1, 3, 9, 4, tzinfo=KST), set())
        self.assertEqual(kind, "START")
        self.assertEqual(classify_snapshot_kind(datetime(2027, 1, 3, 9, 12, tzinfo=KST), {key}), (None, None))

        # 07:33 KST daily snapshot
        kind_d, _ = classify_snapshot_kind(datetime(2027, 1, 4, 7, 33, tzinfo=KST), set())
        self.assertEqual(kind_d, "DAILY_0730")

        # 09:02 KST round end day
        kind_e, _ = classify_snapshot_kind(datetime(2027, 1, 10, 9, 2, tzinfo=KST), set())
        self.assertEqual(kind_e, "ROUND_END_0900")


if __name__ == "__main__":
    unittest.main()
