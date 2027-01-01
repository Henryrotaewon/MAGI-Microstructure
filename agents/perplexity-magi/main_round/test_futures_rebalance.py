"""Unit tests for automatic weakest-first spot rebalance into the 09:00 KST futures sleeve."""
from datetime import datetime
from decimal import Decimal
import unittest

from main_round.ledger import AppendOnlyLedger, QuoteRecord
from main_round.main_round_runner import _maybe_auto_fund_futures_sleeve
from main_round.rules import KST


class TestFuturesAutoRebalance(unittest.TestCase):
    def test_trims_weakest_spot_first_to_fund_full_3m_futures_margin(self):
        ledger = AppendOnlyLedger(initial_capital_krw=Decimal("5000000"))
        # Simulate current state: 340,000 KRW free + ETH (weak: -2%) + SOL (strong: +3%)
        ledger.balances["upbit_krw"] = {
            "KRW": Decimal("340000"),
            "ETH": Decimal("1.5"),   # ~3.2M KRW at 2,140,000
            "SOL": Decimal("17.0"),  # ~1.44M KRW at 84,500
        }
        meta = {
            "positions": {
                "KRW-ETH": {"entry_price": "2185000", "peak_price": "2185000", "opened_ts": "100", "qty": "1.5"},
                "KRW-SOL": {"entry_price": "82100", "peak_price": "84500", "opened_ts": "100", "qty": "17.0"},
            }
        }
        now_kst = datetime(2027, 1, 2, 9, 0, 5, tzinfo=KST)
        now_ts = Decimal(f"{now_kst.timestamp():.6f}")

        def fake_ob(symbols, side):
            out = []
            for s in symbols:
                if s == "KRW-ETH" and side == "sell":
                    out.append(QuoteRecord(
                        exchange="upbit_krw", symbol=s, book_version="eth-rb-1", side="sell",
                        price=Decimal("2140000"), available_qty=Decimal("100"),
                        exchange_ts=now_ts + Decimal("0.1"), received_ts=now_ts + Decimal("0.2"),
                    ))
                elif s == "KRW-SOL" and side == "sell":
                    out.append(QuoteRecord(
                        exchange="upbit_krw", symbol=s, book_version="sol-rb-1", side="sell",
                        price=Decimal("84500"), available_qty=Decimal("1000"),
                        exchange_ts=now_ts + Decimal("0.1"), received_ts=now_ts + Decimal("0.2"),
                    ))
                elif s == "KRW-USDT" and side == "buy":
                    out.append(QuoteRecord(
                        exchange="upbit_krw", symbol=s, book_version="usdt-rb-1", side="buy",
                        price=Decimal("1350"), available_qty=Decimal("100000"),
                        exchange_ts=now_ts + Decimal("0.1"), received_ts=now_ts + Decimal("0.2"),
                    ))
            return out

        res = _maybe_auto_fund_futures_sleeve(
            ledger,
            meta,
            now_dt=now_kst,
            now_kst=now_kst,
            now_ts=now_ts,
            orderbook_fetcher=fake_ob,
            target_krw=Decimal("3000000"),
        )
        self.assertIsNotNone(res)
        self.assertTrue(meta.get("futures_funding_initiated"))
        self.assertEqual(meta["futures_funding_info"]["amount_krw"], "3000000")
        # Weakest (KRW-ETH) was trimmed first; strong (KRW-SOL) remains untouched!
        rb = meta["futures_rebalance_info"]
        self.assertEqual(rb["trimmed"][0]["symbol"], "KRW-ETH")
        self.assertIn("KRW-SOL", meta["positions"])
        self.assertNotIn("KRW-ETH", meta["positions"])


if __name__ == "__main__":
    unittest.main()
