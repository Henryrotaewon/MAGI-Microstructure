"""Tests for multi-retry quote recovery, zero-price rejection, Rule 2-7 web fallback, and organizer escalation."""

from decimal import Decimal
import unittest

from main_round.ledger import AppendOnlyLedger, QuoteRecord
from main_round.live_feed import (
    RULE_2_7_WEB_FALLBACK_NOTE,
    parse_upbit_orderbook,
    parse_upbit_web_crix_orderbook,
)
from main_round.main_round_runner import (
    _fetch_valuation_quotes_with_recovery,
    _try_compute_spot_nav_from_quotes,
    _try_compute_spot_nav_krw,
)


def _make_ledger_with_holdings() -> AppendOnlyLedger:
    ledger = AppendOnlyLedger(initial_capital_krw=Decimal("5000000"))
    ledger.balances["upbit_krw"] = {
        "KRW": Decimal("1000000"),
        "ETH": Decimal("1"),
        "XRP": Decimal("100"),
    }
    return ledger


def _make_quote(symbol: str, price: str, qty: str = "1000", book_version: str = "v1") -> QuoteRecord:
    p = Decimal(price)
    q = Decimal(qty)
    return QuoteRecord(
        exchange="upbit_krw",
        symbol=symbol,
        book_version=book_version,
        side="sell",
        price=p,
        available_qty=q,
        exchange_ts=Decimal("1798842600"),
        received_ts=Decimal("1798842600.5"),
        levels=((p, q),),
    )


class TestQuoteRecoveryAndZeroRejection(unittest.TestCase):
    def test_parse_upbit_orderbook_skips_zero_price_and_qty(self) -> None:
        payload = [
            {
                "market": "KRW-ETH",
                "timestamp": 1798842600000,
                "orderbook_units": [{"ask_price": 0, "bid_price": 0, "ask_size": 1, "bid_size": 1}],
            },
            {
                "market": "KRW-XRP",
                "timestamp": 1798842600000,
                "orderbook_units": [{"ask_price": 1001, "bid_price": 1000, "ask_size": 500, "bid_size": 500}],
            },
        ]
        recs = parse_upbit_orderbook(payload, side="sell", received_ts=Decimal("1798842600.5"))
        self.assertEqual([r.symbol for r in recs], ["KRW-XRP"])

    def test_parse_upbit_web_crix_orderbook_flags_missing_exchange_ts(self) -> None:
        payload = [
            {
                "code": "CRIX.UPBIT.KRW-ETH",
                "orderbookUnits": [{"askPrice": 2201000, "bidPrice": 2200000, "askSize": 50, "bidSize": 50}],
            }
        ]
        recs, used_fallback = parse_upbit_web_crix_orderbook(
            payload, side="sell", received_ts=Decimal("1798842601")
        )
        self.assertTrue(used_fallback)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].symbol, "KRW-ETH")
        self.assertEqual(recs[0].price, Decimal("2200000"))

    def test_spot_nav_rejects_zero_price_quote_as_missing(self) -> None:
        ledger = _make_ledger_with_holdings()
        bad_map = {
            "KRW-ETH": _make_quote("KRW-ETH", "0"),
            "KRW-XRP": _make_quote("KRW-XRP", "1000"),
        }
        nav, missing, depth = _try_compute_spot_nav_from_quotes(ledger, bad_map)
        self.assertIsNone(nav)
        self.assertEqual(missing, ["KRW-ETH"])
        self.assertEqual(depth, [])

        nav2, missing2 = _try_compute_spot_nav_krw(
            ledger, {"KRW-ETH": Decimal("0"), "KRW-XRP": Decimal("1000")}
        )
        self.assertIsNone(nav2)
        self.assertEqual(missing2, ["KRW-ETH"])

    def test_per_symbol_retry_recovers_missing_held_asset(self) -> None:
        ledger = _make_ledger_with_holdings()
        calls: list[list[str]] = []

        def fetcher(syms: list[str], side: str) -> list[QuoteRecord]:
            calls.append(list(syms))
            if len(syms) > 1:
                # Batch omits KRW-ETH
                return [_make_quote("KRW-XRP", "1000")]
            # Targeted retry recovers KRW-ETH on 2nd attempt
            eth_calls = sum(1 for c in calls if c == ["KRW-ETH"])
            if eth_calls < 2:
                return []
            return [_make_quote("KRW-ETH", "2200000")]

        bid_map, missing, attempts, err, web_meta = _fetch_valuation_quotes_with_recovery(
            ledger,
            ["KRW-ETH", "KRW-XRP"],
            "sell",
            orderbook_fetcher=fetcher,
            max_retries=2,
            backoff_seconds=(0.0,),
            sleep_fn=lambda _: None,
        )
        self.assertEqual(missing, [])
        self.assertIn("KRW-ETH", bid_map)
        self.assertIn("KRW-XRP", bid_map)
        self.assertEqual(attempts, 3)
        self.assertFalse(web_meta["attempted"])

    def test_rule_2_7_web_fallback_recovers_when_api_fails(self) -> None:
        ledger = _make_ledger_with_holdings()

        def failing_api(syms: list[str], side: str) -> list[QuoteRecord]:
            raise TimeoutError("api timeout")

        def web_fallback(syms: list[str], side: str) -> tuple[list[QuoteRecord], str | None]:
            return [_make_quote(s, "2200000" if s == "KRW-ETH" else "1000") for s in syms], RULE_2_7_WEB_FALLBACK_NOTE

        bid_map, missing, attempts, err, web_meta = _fetch_valuation_quotes_with_recovery(
            ledger,
            ["KRW-ETH", "KRW-XRP"],
            "sell",
            orderbook_fetcher=failing_api,
            web_fallback_fetcher=web_fallback,
            max_retries=1,
            backoff_seconds=(0.0,),
            sleep_fn=lambda _: None,
        )
        self.assertEqual(missing, [])
        self.assertTrue(web_meta["attempted"])
        self.assertEqual(web_meta["note"], RULE_2_7_WEB_FALLBACK_NOTE)
        self.assertEqual(web_meta["recovered_symbols"], ["KRW-ETH", "KRW-XRP"])
        self.assertEqual(bid_map["KRW-ETH"].price, Decimal("2200000"))

    def test_unrecoverable_quote_returns_missing_for_escalation(self) -> None:
        ledger = _make_ledger_with_holdings()

        def failing_api(syms: list[str], side: str) -> list[QuoteRecord]:
            return [_make_quote("KRW-XRP", "1000")] if len(syms) > 1 else []

        def failing_web(syms: list[str], side: str) -> tuple[list[QuoteRecord], str | None]:
            raise RuntimeError("web unreachable")

        bid_map, missing, attempts, err, web_meta = _fetch_valuation_quotes_with_recovery(
            ledger,
            ["KRW-ETH", "KRW-XRP"],
            "sell",
            orderbook_fetcher=failing_api,
            web_fallback_fetcher=failing_web,
            max_retries=1,
            backoff_seconds=(0.0,),
            sleep_fn=lambda _: None,
        )
        self.assertEqual(missing, ["KRW-ETH"])
        self.assertIn("KRW-XRP", bid_map)
        self.assertNotIn("KRW-ETH", bid_map)
        self.assertTrue(web_meta["attempted"])
        self.assertIn("web unreachable", web_meta["error"])


if __name__ == "__main__":
    unittest.main()
