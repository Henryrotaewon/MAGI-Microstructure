"""End-to-end lifecycle tests for Main Round 1 runner (fixes #1-#4)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from main_round.ledger import FxCandleRecord, QuoteRecord
from main_round.live_feed import verify_ledger_hash_chain
from main_round.main_round_runner import (
    ACTIVE_ROUND,
    is_in_runner_window,
    is_in_trading_window,
    list_due_mandatory_slots,
    run_once,
)
from main_round.rules import FX_PRIMARY_SOURCE, KST


def _make_hourly_candles(*, r6_pct: float = 0.06, r24_pct: float = 0.10, vol_ratio: float = 2.0) -> list[dict]:
    """Build newest-first 36x 60m Upbit-shaped candles triggering strategy.momentum()."""
    base_price = 100_000_000.0
    # Oldest-first 35 closed candles
    closed: list[dict] = []
    for i in range(35):
        if i < 11:
            p = base_price
            v = 100.0
        elif i < 29:
            # 24h ago sits at index 10 (-25); 6h ago sits at index 28 (-7)
            p = base_price * (1.0 + (r24_pct - r6_pct) * ((i - 10) / 18.0))
            v = 100.0
        else:
            p = base_price * (1.0 + (r24_pct - r6_pct) + r6_pct * ((i - 28) / 6.0))
            v = 100.0 * vol_ratio
        closed.append({
            "candle_date_time_utc": f"2027-01-03T0{i % 10}:00:00",
            "trade_price": p,
            "high_price": p * 1.001,
            "candle_acc_trade_price": v,
        })
    forming = {
        "candle_date_time_utc": "2027-01-03T10:00:00",
        "trade_price": closed[-1]["trade_price"],
        "high_price": closed[-1]["trade_price"],
        "candle_acc_trade_price": 50.0,
    }
    return [forming] + list(reversed(closed))


def _flat_hourly_candles() -> list[dict]:
    closed = [{
        "candle_date_time_utc": f"2027-01-03T0{i % 10}:00:00",
        "trade_price": 1_000_000.0,
        "high_price": 1_001_000.0,
        "candle_acc_trade_price": 100.0,
    } for i in range(35)]
    return [dict(closed[-1])] + list(reversed(closed))


def _quote(symbol: str, side: str, price: Decimal, ts: Decimal, ver: str) -> QuoteRecord:
    return QuoteRecord(
        exchange="upbit_krw",
        symbol=symbol,
        book_version=ver,
        side=side,
        price=price,
        available_qty=Decimal("10.0"),
        exchange_ts=ts,
        received_ts=ts + Decimal("0.2"),
    )


def _fx(ref_ts: Decimal, close: str = "1350", recv_offset: int = 10) -> FxCandleRecord:
    end_ts = (ref_ts // Decimal("60")) * Decimal("60")
    start_ts = end_ts - Decimal("60")
    return FxCandleRecord(
        source=FX_PRIMARY_SOURCE,
        candle_start_ts=start_ts,
        candle_end_ts=end_ts,
        close_krw_per_usdt=Decimal(close),
        received_ts=ref_ts + Decimal(str(recv_offset)),
        raw_ref=f"upbit:KRW-USDT:1m:{int(start_ts)}:test",
    )


class TestMainRoundRunnerLifecycle(unittest.TestCase):
    def test_due_slots_include_late_start_hourly_daily_and_round_end(self) -> None:
        # Late start 2027-01-03 09:27 KST -> START must still be due
        due_start = list_due_mandatory_slots(datetime(2027, 1, 3, 9, 27, tzinfo=KST))
        self.assertEqual([k for k, _, _ in due_start], ["START"])

        # After round end 2027-01-10 09:04 KST -> ROUND_END_0900 must be due
        due_end = list_due_mandatory_slots(datetime(2027, 1, 10, 9, 4, tzinfo=KST))
        self.assertEqual(due_end[-1][0], "ROUND_END_0900")
        self.assertTrue(any(k == "DAILY_0730" for k, _, _ in due_end))

    def test_full_lifecycle_late_start_provisional_settle_trade_flatten_and_post_0900_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            state_path = workdir / "round1_ledger.json"

            # Step 1: 2027-01-03 09:27 KST (late start!) with NO FX candle yet -> PROVISIONAL, kept pending
            t1 = datetime(2027, 1, 3, 9, 27, tzinfo=KST).astimezone(timezone.utc)
            ob_ver = [0]

            def ob_fetch(syms: list[str], side: str):
                ob_ver[0] += 1
                ts = Decimal(f"{current_dt[0].timestamp():.6f}")
                p = Decimal("100000000") if side == "buy" else Decimal("99950000")
                return [_quote(s, side, p, ts, f"v{ob_ver[0]}") for s in syms]

            current_dt = [t1]
            r1 = run_once(
                workdir,
                now_utc=t1,
                fx_fetcher=lambda _ref: ([], None),
                orderbook_fetcher=ob_fetch,
                hourly_fetcher=lambda _sym: _flat_hourly_candles(),
            )
            self.assertEqual(r1["pending_fx_slots_count"], 1)
            d1 = json.loads(state_path.read_text(encoding="utf-8"))
            start_snaps = [e for e in d1["events"] if e["type"] == "SNAPSHOT" and e["kind"] == "START"]
            self.assertEqual(len(start_snaps), 1)
            self.assertEqual(start_snaps[0]["fx_status"], "PROVISIONAL")
            self.assertEqual(start_snaps[0]["nav_krw"], "5000000")
            self.assertEqual(d1["meta"]["late_captures"][0]["delay_seconds"], 27 * 60)

            # Step 2: 2027-01-03 09:30 KST -> primary FX arrives, pending START settles FIRST
            t2 = datetime(2027, 1, 3, 9, 30, tzinfo=KST).astimezone(timezone.utc)
            current_dt[0] = t2
            r2 = run_once(
                workdir,
                now_utc=t2,
                fx_fetcher=lambda ref: ([_fx(ref, close="1348", recv_offset=5)], None),
                orderbook_fetcher=ob_fetch,
                hourly_fetcher=lambda _sym: _flat_hourly_candles(),
            )
            self.assertEqual(len(r2["settled_pending"]), 1)
            self.assertEqual(r2["settled_pending"][0]["kind"], "START")
            self.assertEqual(r2["settled_pending"][0]["fx_status"], "SETTLED")
            self.assertEqual(r2["pending_fx_slots_count"], 0)

            # Step 3: 2027-01-03 10:26 KST (late hourly!) + BTC momentum -> records MISSED_SNAPSHOT for 10:00 (no fake backfill) + executes BUY + POST_FILL
            t3 = datetime(2027, 1, 3, 10, 26, tzinfo=KST).astimezone(timezone.utc)
            current_dt[0] = t3

            def hourly_buy(sym: str):
                return _make_hourly_candles() if sym == "KRW-BTC" else _flat_hourly_candles()

            r3 = run_once(
                workdir,
                now_utc=t3,
                fx_fetcher=lambda ref: ([_fx(ref, close="1349", recv_offset=5)], None),
                orderbook_fetcher=ob_fetch,
                hourly_fetcher=hourly_buy,
            )
            self.assertEqual(len(r3["trade_actions"]), 1)
            self.assertEqual(r3["trade_actions"][0]["action"], "BUY")
            self.assertEqual(r3["trade_actions"][0]["symbol"], "KRW-BTC")
            self.assertEqual(r3["trade_actions"][0]["post_fill_snapshot"]["kind"], "POST_FILL")
            self.assertTrue(any(
                m["kind"] == "HOURLY" and m["status"] == "MISSED_SNAPSHOT" and m["delay_seconds"] == 26 * 60
                for m in r3["missed_slots"]
            ))

            # Step 4: 2027-01-10 08:30 KST (cron slot inside T-35m flatten window) -> flattens BTC cleanly + POST_FILL
            t4 = datetime(2027, 1, 10, 8, 30, tzinfo=KST).astimezone(timezone.utc)
            current_dt[0] = t4
            r4 = run_once(
                workdir,
                now_utc=t4,
                fx_fetcher=lambda ref: ([_fx(ref, close="1351", recv_offset=5)], None),
                orderbook_fetcher=ob_fetch,
                hourly_fetcher=lambda _sym: _flat_hourly_candles(),
            )
            self.assertTrue(any(
                a["action"] == "SELL" and a["reason"] == "round_end_flatten"
                for a in r4["trade_actions"]
            ))

            # Step 5: 2027-01-10 09:01 KST (within threshold after 09:00!) -> NO new trades, ROUND_END_0900 IS recorded & SETTLED
            t5 = datetime(2027, 1, 10, 9, 1, tzinfo=KST).astimezone(timezone.utc)
            current_dt[0] = t5
            self.assertFalse(is_in_trading_window(t5, round_spec=ACTIVE_ROUND))
            self.assertTrue(is_in_runner_window(t5, round_spec=ACTIVE_ROUND))
            r5 = run_once(
                workdir,
                now_utc=t5,
                fx_fetcher=lambda ref: ([_fx(ref, close="1352", recv_offset=5)], None),
                orderbook_fetcher=ob_fetch,
                hourly_fetcher=hourly_buy,
            )
            self.assertEqual(r5["trade_actions"], [])
            self.assertTrue(any(
                s["kind"] == "ROUND_END_0900" and s["fx_status"] == "SETTLED"
                for s in r5["recorded_slots"]
            ))

            doc = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertTrue(doc["hash_chain_check"]["ok"])
            self.assertEqual(Decimal(doc["balances"]["upbit_krw"].get("BTC", "0")), Decimal("0"))
            self.assertGreater(len([e for e in doc["events"] if e["type"] == "TRADE"]), 0)
            self.assertEqual(len(doc["meta"]["pending_fx_slots"]), 0)


if __name__ == "__main__":
    unittest.main()
