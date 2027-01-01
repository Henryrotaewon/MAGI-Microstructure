"""Mid-round transfer settlement verification (target: 2027-01-02 09:00 KST).

Validates AppendOnlyLedger transfer locking/settlement and rules.py official
web withdrawal rules verified on 2027-01-01 09:09 KST.
"""
from __future__ import annotations

import unittest
from decimal import Decimal

from main_round.ledger import AppendOnlyLedger
from main_round.rules import (
    FALLBACK_NOTE,
    STANDARD_TRANSFER_ETA_SECONDS,
    resolve_withdrawal_fee_usdt,
    validate_transfer_route,
)


class TestTransferSettlement(unittest.TestCase):
    def _ledger_with_asset(self, exchange: str, asset: str, amount: str) -> AppendOnlyLedger:
        led = AppendOnlyLedger()
        led.init_cash("upbit_krw")
        led.balances.setdefault(exchange, {})[asset] = Decimal(amount)
        return led

    def test_standard_900s_eta_enforced(self) -> None:
        led = self._ledger_with_asset("upbit_krw", "USDT", "1000")
        with self.assertRaises(ValueError):
            led.start_transfer(
                transfer_id="t_bad_short",
                from_exchange="upbit_krw",
                to_exchange="binance",
                asset="USDT",
                amount="100",
                withdrawal_fee="0",
                start_ts="1000",
                eta_seconds="600",
                network="TRC20",
                enforce_standard_eta=True,
            )
        with self.assertRaises(ValueError):
            led.start_transfer(
                transfer_id="t_bad_long",
                from_exchange="upbit_krw",
                to_exchange="binance",
                asset="USDT",
                amount="100",
                withdrawal_fee="0",
                start_ts="1000",
                eta_seconds="1800",
                network="TRC20",
                enforce_standard_eta=True,
            )
        ev = led.start_transfer(
            transfer_id="t_ok",
            from_exchange="upbit_krw",
            to_exchange="binance",
            asset="USDT",
            amount="100",
            withdrawal_fee="0",
            start_ts="1000",
            eta_seconds=STANDARD_TRANSFER_ETA_SECONDS,
            network="TRC20",
            enforce_standard_eta=True,
        )
        self.assertEqual(ev["eta_ts"], "1900")
        with self.assertRaises(ValueError):
            led.settle_transfer(transfer_id="t_ok", now_ts="1899")
        sev = led.settle_transfer(transfer_id="t_ok", now_ts="1900")
        self.assertEqual(sev["credited_amount"], "100")
        with self.assertRaises(KeyError):
            led.settle_transfer(transfer_id="t_ok", now_ts="1901")

    def test_upbit_to_binance_trc20_zero_fee_conservation(self) -> None:
        route = validate_transfer_route("upbit_krw", "binance", "USDT", "Tron (TRC20)", "1000")
        self.assertEqual(route["withdrawal_fee"], Decimal("0"))
        self.assertEqual(route["net_received"], Decimal("1000"))

        led = self._ledger_with_asset("upbit_krw", "USDT", "1000")
        led.start_transfer(
            transfer_id="u2b_trc20",
            from_exchange="upbit_krw",
            to_exchange="binance",
            asset="USDT",
            amount=route["sent_amount"],
            withdrawal_fee=route["withdrawal_fee"],
            start_ts="1798761600",
            network=str(route["network"]),
            enforce_standard_eta=True,
        )
        total_in_transit = (
            led.balances["upbit_krw"].get("USDT", Decimal("0"))
            + led.balances.get("binance", {}).get("USDT", Decimal("0"))
            + sum(t["locked_amount"] for t in led.locked_transfers.values())
        )
        self.assertEqual(led.balances["upbit_krw"]["USDT"], Decimal("0"))
        self.assertEqual(total_in_transit, Decimal("1000"))

        led.settle_transfer(transfer_id="u2b_trc20", now_ts="1798762500")
        self.assertEqual(led.balances["binance"]["USDT"], Decimal("1000"))
        self.assertEqual(len(led.locked_transfers), 0)
        self.assertTrue(led.verify_balances_match_events(led.balances, led.events)["ok"])

    def test_binance_to_upbit_official_routes_fee_once(self) -> None:
        cases = [
            ("TRC20", Decimal("2"), Decimal("998")),
            ("KAIA", Decimal("0.02"), Decimal("999.98")),
            ("APTOS", Decimal("0.1"), Decimal("999.9")),
            ("ERC20", Decimal("0.7"), Decimal("999.3")),
        ]
        for net, expected_fee, expected_net in cases:
            with self.subTest(network=net):
                route = validate_transfer_route("binance", "upbit_krw", "USDT", net, "1000")
                self.assertEqual(route["withdrawal_fee"], expected_fee)
                self.assertEqual(route["net_received"], expected_net)

                fee_info = resolve_withdrawal_fee_usdt("binance", "USDT", net)
                self.assertEqual(fee_info["source_kind"], "official")
                self.assertEqual(fee_info["fee_usdt"], expected_fee)

                led = self._ledger_with_asset("binance", "USDT", "1000")
                led.start_transfer(
                    transfer_id=f"b2u_{net}",
                    from_exchange="binance",
                    to_exchange="upbit_krw",
                    asset="USDT",
                    amount="1000",
                    withdrawal_fee=fee_info["fee_usdt"],
                    start_ts="10000",
                    network=net,
                    enforce_standard_eta=True,
                )
                in_transit = led.locked_transfers[f"b2u_{net}"]["locked_amount"]
                self.assertEqual(in_transit, expected_net)
                self.assertEqual(led.balances["binance"]["USDT"], Decimal("0"))

                led.settle_transfer(transfer_id=f"b2u_{net}", now_ts="10900")
                self.assertEqual(led.balances["upbit_krw"]["USDT"], expected_net)
                self.assertTrue(led.verify_balances_match_events(led.balances, led.events)["ok"])

    def test_roundtrip_upbit_trc20_then_binance_kaia(self) -> None:
        r1 = validate_transfer_route("upbit_krw", "binance", "USDT", "TRC20", "3700")
        r2 = validate_transfer_route("binance", "upbit_krw", "USDT", "KAIA", "3700")
        led = self._ledger_with_asset("upbit_krw", "USDT", "3700")
        led.start_transfer(
            transfer_id="rt_1",
            from_exchange="upbit_krw",
            to_exchange="binance",
            asset="USDT",
            amount=r1["sent_amount"],
            withdrawal_fee=r1["withdrawal_fee"],
            start_ts="20000",
            network="TRC20",
            enforce_standard_eta=True,
        )
        led.settle_transfer(transfer_id="rt_1", now_ts="20900")
        led.start_transfer(
            transfer_id="rt_2",
            from_exchange="binance",
            to_exchange="upbit_krw",
            asset="USDT",
            amount=r2["sent_amount"],
            withdrawal_fee=r2["withdrawal_fee"],
            start_ts="21000",
            network="KAIA",
            enforce_standard_eta=True,
        )
        led.settle_transfer(transfer_id="rt_2", now_ts="21900")
        self.assertEqual(led.balances["upbit_krw"]["USDT"], Decimal("3699.98"))
        self.assertTrue(led.verify_balances_match_events(led.balances, led.events)["ok"])

    def test_min_withdraw_min_deposit_and_bep20_rejected(self) -> None:
        # BEP20 not supported on Upbit USDT
        with self.assertRaises(ValueError):
            validate_transfer_route("binance", "upbit_krw", "USDT", "BEP20", "100")
        # Below Binance TRC20 min_withdraw (5 USDT)
        with self.assertRaises(ValueError):
            validate_transfer_route("binance", "upbit_krw", "USDT", "TRC20", "4.9")
        # Exactly 5 USDT -> net received 3.0 USDT == Upbit min_deposit 3.0 -> passes
        r_ok = validate_transfer_route("binance", "upbit_krw", "USDT", "TRC20", "5")
        self.assertEqual(r_ok["net_received"], Decimal("3"))
        # TRX Upbit -> Binance: min_withdraw 0.9, fee 0.9 -> fails net > 0
        with self.assertRaises(ValueError):
            validate_transfer_route("upbit_krw", "binance", "TRX", "TRC20", "1.5")
        r_trx = validate_transfer_route("upbit_krw", "binance", "TRX", "TRC20", "100")
        self.assertEqual(r_trx["withdrawal_fee"], Decimal("0.9"))
        self.assertEqual(r_trx["net_received"], Decimal("99.1"))

    def test_fallback_2usdt_tagging_for_unknown_route(self) -> None:
        info = resolve_withdrawal_fee_usdt("unknown_ex", "USDT", "TRC20")
        self.assertEqual(info["fee_usdt"], Decimal("2"))
        self.assertEqual(info["source_kind"], "fallback")
        self.assertEqual(info["note"], FALLBACK_NOTE)

    def test_invalid_amounts_and_insufficient_balance_rejected(self) -> None:
        led = self._ledger_with_asset("binance", "USDT", "10")
        with self.assertRaises(ValueError):
            led.start_transfer(
                transfer_id="bad_bal",
                from_exchange="binance",
                to_exchange="upbit_krw",
                asset="USDT",
                amount="11",
                withdrawal_fee="2",
                start_ts="100",
                network="TRC20",
                enforce_standard_eta=True,
            )
        with self.assertRaises(ValueError):
            led.start_transfer(
                transfer_id="bad_fee",
                from_exchange="binance",
                to_exchange="upbit_krw",
                asset="USDT",
                amount="2",
                withdrawal_fee="2",
                start_ts="100",
                network="TRC20",
                enforce_standard_eta=True,
            )
        with self.assertRaises(ValueError):
            led.start_transfer(
                transfer_id="bad_neg_fee",
                from_exchange="binance",
                to_exchange="upbit_krw",
                asset="USDT",
                amount="5",
                withdrawal_fee="-0.1",
                start_ts="100",
                network="TRC20",
                enforce_standard_eta=True,
            )


if __name__ == "__main__":
    unittest.main()
