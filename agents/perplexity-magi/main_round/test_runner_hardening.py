"""Regression tests for main-round runner hardening (items 1-5)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from main_round.ledger import AppendOnlyLedger, FxCandleRecord, QuoteRecord, resolve_trade_fx
from main_round.live_feed import verify_ledger_hash_chain
from main_round.main_round_relay import run_relay_loop
from main_round.main_round_runner import get_round_spec, run_once
from main_round.rules import INITIAL_CAPITAL_KRW, KST, ROUNDS
import subprocess


def _make_rising_candles(
    base_price: float,
    *,
    r6_pct: float = 0.06,
    r24_pct: float = 0.10,
    vol_ratio: float = 2.0,
) -> list[dict]:
    """Newest-first 36x 60m Upbit-shaped candles that trigger strategy.momentum()."""
    closed: list[dict] = []
    for i in range(35):
        if i < 11:
            p = base_price
            v = 100.0
        elif i < 29:
            p = base_price * (1.0 + (r24_pct - r6_pct) * ((i - 10) / 18.0))
            v = 100.0
        else:
            p = base_price * (1.0 + (r24_pct - r6_pct) + r6_pct * ((i - 28) / 6.0))
            v = 100.0 * vol_ratio
        closed.append({
            "candle_date_time_utc": f"2027-01-01T{i % 24:02d}:00:00",
            "trade_price": p,
            "high_price": p * 1.001,
            "candle_acc_trade_price": v,
        })
    forming = {
        "candle_date_time_utc": "2027-01-01T10:00:00",
        "trade_price": closed[-1]["trade_price"],
        "high_price": closed[-1]["trade_price"],
        "candle_acc_trade_price": 50.0,
    }
    return [forming] + list(reversed(closed))


def _make_flat_candles(base_price: float) -> list[dict]:
    closed = [
        {
            "candle_date_time_utc": f"2027-01-01T{i % 24:02d}:00:00",
            "trade_price": base_price,
            "high_price": base_price * 1.001,
            "candle_acc_trade_price": 100.0,
        }
        for i in range(35)
    ]
    return [dict(closed[-1])] + list(reversed(closed))


def _make_fx_candle(ref_ts: Decimal, received_offset_s: Decimal, close_krw: str = "1450") -> FxCandleRecord:
    primary_end = (ref_ts // Decimal("60")) * Decimal("60")
    primary_start = primary_end - Decimal("60")
    return FxCandleRecord(
        source="upbit_krw_usdt_1m",
        candle_start_ts=primary_start,
        candle_end_ts=primary_end,
        close_krw_per_usdt=Decimal(close_krw),
        received_ts=ref_ts + received_offset_s,
        raw_ref=f"test:fx:{int(primary_start)}",
    )


def _make_prior_fx_candle(ref_ts: Decimal, offset_min: int = -1, close_krw: str = "1440") -> FxCandleRecord:
    primary_end = (ref_ts // Decimal("60")) * Decimal("60")
    end_ts = primary_end + Decimal(str(offset_min * 60))
    start_ts = end_ts - Decimal("60")
    return FxCandleRecord(
        source="upbit_krw_usdt_1m",
        candle_start_ts=start_ts,
        candle_end_ts=end_ts,
        close_krw_per_usdt=Decimal(close_krw),
        received_ts=end_ts + Decimal("2"),
        raw_ref=f"test:fx:prior:{int(start_ts)}",
    )


class TestRunnerHardening(unittest.TestCase):
    def _base_time(self) -> datetime:
        # 2027-01-01 10:00:00 KST (inside Round 1)
        return datetime(2027, 1, 1, 10, 0, 0, tzinfo=KST).astimezone(timezone.utc)

    def _quote(
        self,
        symbol: str,
        side: str,
        price: str,
        avail_qty: str,
        now_ts: Decimal,
        age_s: Decimal,
        version: str = "v1",
        recv_offset_s: Decimal = Decimal("0.01"),
    ) -> QuoteRecord:
        ex_ts = now_ts - age_s
        rec_ts = now_ts + recv_offset_s
        return QuoteRecord(
            exchange="upbit_krw",
            symbol=symbol,
            book_version=f"{symbol}-{side}-{version}",
            side=side,
            price=Decimal(price),
            available_qty=Decimal(avail_qty),
            exchange_ts=ex_ts,
            received_ts=rec_ts,
        )

    def _seed_position(self, workdir: Path, now_dt: datetime, symbol: str = "KRW-ETH", entry_price: str = "4000000", qty: str = "0.25") -> None:
        now_ts = Decimal(f"{now_dt.timestamp():.6f}")
        base = symbol.split("-", 1)[1]
        ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
        ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
        # Record real spot buy trade so balances match append-only events
        buy_ts = now_ts - Decimal("3600")
        seed_q = QuoteRecord(
            exchange="upbit_krw",
            symbol=symbol,
            book_version=f"seed-{symbol}",
            side="buy",
            price=Decimal(entry_price),
            available_qty=Decimal(qty) * Decimal("20"),
            exchange_ts=buy_ts,
            received_ts=buy_ts + Decimal("0.2"),
        )
        ledger.execute_spot_trade(
            quote=seed_q,
            qty=Decimal(qty),
            signal_ts=buy_ts - Decimal("0.5"),
            decision_ts=buy_ts + Decimal("0.5"),
            base_asset=base,
            is_exit=False,
        )
        # Record START snapshot
        ledger.record_snapshot(
            kind="START",
            ref_ts=Decimal(f"{ROUNDS[0].start_kst.timestamp():.6f}"),
            nav_krw=INITIAL_CAPITAL_KRW,
            fx_status="SETTLED",
        )
        doc = {
            "initial_capital_krw": str(INITIAL_CAPITAL_KRW),
            "balances": ledger._snapshot_balances(),
            "meta": {
                "round": 1,
                "recorded_slots": [
                    f"{ROUNDS[0].start_kst.strftime('%Y-%m-%dT%H:%M')}::START",
                    f"{now_dt.astimezone(KST).strftime('%Y-%m-%dT%H:%M')}::HOURLY",
                ],
                "pending_fx_slots": [],
                "positions": {
                    symbol: {
                        "entry_price": entry_price,
                        "peak_price": entry_price,
                        "opened_ts": str(now_ts - Decimal("3600")),
                        "qty": qty,
                    }
                },
                "post_fill_seq": 0,
                "fx_errors": [],
            },
            "events": ledger.events,
        }
        (workdir / "round1_ledger.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")

    def test_1_second_entry_quote_5_1s_skips_only_that_symbol_and_saves_other_two(self) -> None:
        now_dt = self._base_time()
        now_ts = Decimal(f"{now_dt.timestamp():.6f}")

        # Three momentum candidates with different scores so order is deterministic:
        # KRW-SOL (highest), KRW-ETH (middle -> stale 5.1s), KRW-BTC (third)
        hourly_map = {
            "KRW-BTC": _make_rising_candles(100_000_000.0, r6_pct=0.05, r24_pct=0.08, vol_ratio=2.0),
            "KRW-ETH": _make_rising_candles(4_000_000.0, r6_pct=0.07, r24_pct=0.11, vol_ratio=2.2),
            "KRW-SOL": _make_rising_candles(200_000.0, r6_pct=0.09, r24_pct=0.14, vol_ratio=2.5),
            "KRW-XRP": _make_flat_candles(3_000.0),
        }
        prices = {
            "KRW-BTC": ("100000000", "10"),
            "KRW-ETH": ("4000000", "100"),
            "KRW-SOL": ("200000", "1000"),
            "KRW-XRP": ("3000", "100000"),
        }

        def ob_fetcher(syms: list[str], side: str) -> list[QuoteRecord]:
            out = []
            for sym in syms:
                if sym not in prices:
                    continue
                px, qty = prices[sym]
                # Make the second entry (KRW-ETH) 5.1s old at decision_ts (rec_offset=0.01 => dec=now+0.011)
                # age = (now_ts + 0.011) - ex_ts = 5.1 -> ex_ts = now_ts - 5.089
                if side == "buy" and sym == "KRW-ETH":
                    out.append(self._quote(sym, side, px, qty, now_ts, age_s=Decimal("5.089")))
                else:
                    out.append(self._quote(sym, side, px, qty, now_ts, age_s=Decimal("1.0")))
            return out

        def fx_fetcher(rts: Decimal):
            return [_make_fx_candle(rts, Decimal("10"))], None

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            res = run_once(
                wd,
                now_utc=now_dt,
                fx_fetcher=fx_fetcher,
                orderbook_fetcher=ob_fetcher,
                hourly_fetcher=lambda sym: hourly_map[sym],
            )
            saved = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))

        trades = [e for e in saved["events"] if e["type"] == "TRADE" and e["side"] == "buy"]
        skipped = [e for e in saved["events"] if e["type"] == "TRADE_SKIPPED" and e["side"] == "buy"]
        self.assertEqual(len(trades), 2, f"expected 2 filled buys, got {trades}")
        self.assertEqual(sorted(t["symbol"] for t in trades), ["KRW-BTC", "KRW-SOL"])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["symbol"], "KRW-ETH")
        self.assertIn("quote_age_exceeds_5s", skipped[0]["reasons"])
        self.assertTrue(verify_ledger_hash_chain(saved["events"])["ok"])
        self.assertEqual(res["status"], "RECORDED")

    def test_2_stop_loss_exit_fills_even_when_quote_is_7s_old(self) -> None:
        now_dt = self._base_time()
        now_ts = Decimal(f"{now_dt.timestamp():.6f}")

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            # Entry 4,000,000; current bid 3,600,000 (-10% -> triggers -7% hard stop)
            self._seed_position(wd, now_dt, symbol="KRW-ETH", entry_price="4000000", qty="0.25")

            def ob_fetcher(syms: list[str], side: str) -> list[QuoteRecord]:
                # 7s old bid quote
                return [self._quote(sym, side, "3600000", "50", now_ts, age_s=Decimal("7.0")) for sym in syms]

            res = run_once(
                wd,
                now_utc=now_dt,
                fx_fetcher=lambda rts: ([_make_fx_candle(rts, Decimal("10"))], None),
                orderbook_fetcher=ob_fetcher,
                hourly_fetcher=lambda _sym: _make_flat_candles(100.0),
            )
            saved = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))

        sells = [e for e in saved["events"] if e["type"] == "TRADE" and e["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["symbol"], "KRW-ETH")
        self.assertTrue(sells[0]["is_exit"])
        self.assertGreaterEqual(Decimal(sells[0]["quote_age_s"]), Decimal("7"))
        self.assertNotIn("KRW-ETH", saved["meta"]["positions"])
        self.assertTrue(verify_ledger_hash_chain(saved["events"])["ok"])
        self.assertTrue(any(a["action"] == "SELL" and a["reason"] == "hard_stop" for a in res["trade_actions"]))

    def test_3_fx_total_failure_allows_stop_loss_and_settles_next_run(self) -> None:
        t1 = self._base_time()
        t1_ts = Decimal(f"{t1.timestamp():.6f}")
        t2 = t1 + timedelta(minutes=30)

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            self._seed_position(wd, t1, symbol="KRW-ETH", entry_price="4000000", qty="0.25")

            def ob_fetcher(syms: list[str], side: str) -> list[QuoteRecord]:
                return [self._quote(sym, side, "3600000", "50", t1_ts, age_s=Decimal("1.0")) for sym in syms]

            def failing_fx(_rts: Decimal):
                raise RuntimeError("both upbit and bithumb fx down")

            # Tick 1: FX completely fails; stop loss must still execute & save as PROVISIONAL
            run_once(
                wd,
                now_utc=t1,
                fx_fetcher=failing_fx,
                orderbook_fetcher=ob_fetcher,
                hourly_fetcher=lambda _sym: _make_flat_candles(100.0),
            )
            saved1 = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))
            sells = [e for e in saved1["events"] if e["type"] == "TRADE" and e["side"] == "sell"]
            self.assertEqual(len(sells), 1)
            self.assertNotIn("KRW-ETH", saved1["meta"]["positions"])
            post_fills_1 = [e for e in saved1["events"] if e["type"] == "SNAPSHOT" and e["kind"] == "POST_FILL"]
            self.assertEqual(len(post_fills_1), 1)
            self.assertEqual(post_fills_1[0]["fx_status"], "PROVISIONAL")
            self.assertIn("peak_krw", post_fills_1[0])
            self.assertIn("drawdown_pct", post_fills_1[0])
            self.assertGreaterEqual(len(saved1["meta"]["pending_fx_slots"]), 1)
            self.assertTrue(verify_ledger_hash_chain(saved1["events"])["ok"])

            # Tick 2: FX recovers; pending PROVISIONAL slot must settle
            t2_ts = Decimal(f"{t2.timestamp():.6f}")

            def recovering_fx(rts: Decimal):
                return [_make_fx_candle(rts, Decimal("10"))], None

            res2 = run_once(
                wd,
                now_utc=t2,
                fx_fetcher=recovering_fx,
                orderbook_fetcher=lambda syms, side: [
                    self._quote(sym, side, "3600000", "50", t2_ts, age_s=Decimal("1.0")) for sym in syms
                ],
                hourly_fetcher=lambda _sym: _make_flat_candles(100.0),
            )
            saved2 = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved2["meta"]["pending_fx_slots"]), 0)
            self.assertTrue(any(s["fx_status"] == "SETTLED" for s in res2["settled_pending"]))
            post_fills_2 = [e for e in saved2["events"] if e["type"] == "SNAPSHOT" and e["kind"] == "POST_FILL"]
            self.assertEqual(post_fills_2[-1]["fx_status"], "SETTLED")
            self.assertTrue(verify_ledger_hash_chain(saved2["events"])["ok"])

    def test_4_exchange_ts_ahead_0_05s_does_not_abort_run(self) -> None:
        now_dt = self._base_time()
        now_ts = Decimal(f"{now_dt.timestamp():.6f}")
        hourly_map = {
            "KRW-BTC": _make_rising_candles(100_000_000.0, r6_pct=0.06, r24_pct=0.10, vol_ratio=2.0),
            "KRW-ETH": _make_flat_candles(4_000_000.0),
            "KRW-SOL": _make_flat_candles(200_000.0),
            "KRW-XRP": _make_flat_candles(3_000.0),
        }

        # Case A: transient 0.05s skew resolved on retry -> fill succeeds
        attempts = {"KRW-BTC": 0}

        def transient_skew_ob(syms: list[str], side: str) -> list[QuoteRecord]:
            out = []
            for sym in syms:
                if side == "buy" and sym == "KRW-BTC":
                    attempts["KRW-BTC"] += 1
                    age = Decimal("-0.05") if attempts["KRW-BTC"] == 1 else Decimal("0.5")
                    out.append(self._quote(sym, side, "100000000", "10", now_ts, age_s=age, version=f"v{attempts['KRW-BTC']}"))
                else:
                    out.append(self._quote(sym, side, "100000000" if sym == "KRW-BTC" else "1000", "10", now_ts, age_s=Decimal("0.5")))
            return out

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            res = run_once(
                wd,
                now_utc=now_dt,
                fx_fetcher=lambda rts: ([_make_fx_candle(rts, Decimal("10"))], None),
                orderbook_fetcher=transient_skew_ob,
                hourly_fetcher=lambda sym: hourly_map[sym],
            )
            saved = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))
        self.assertEqual(attempts["KRW-BTC"], 2)
        self.assertTrue(any(e["type"] == "TRADE" and e["symbol"] == "KRW-BTC" for e in saved["events"]))
        self.assertEqual(res["status"], "RECORDED")

        # Case B: persistent 0.05s skew -> run completes cleanly & records skip reason
        def persistent_skew_ob(syms: list[str], side: str) -> list[QuoteRecord]:
            return [
                self._quote(sym, side, "100000000" if sym == "KRW-BTC" else "1000", "10", now_ts, age_s=Decimal("-0.05"))
                for sym in syms
            ]

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            res_b = run_once(
                wd,
                now_utc=now_dt,
                fx_fetcher=lambda rts: ([_make_fx_candle(rts, Decimal("10"))], None),
                orderbook_fetcher=persistent_skew_ob,
                hourly_fetcher=lambda sym: hourly_map[sym],
            )
            saved_b = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))
        skipped = [e for e in saved_b["events"] if e["type"] == "TRADE_SKIPPED" and e["symbol"] == "KRW-BTC"]
        self.assertEqual(len(skipped), 1)
        self.assertIn("quote_exchange_ts_in_future", skipped[0]["reasons"])
        self.assertTrue(verify_ledger_hash_chain(saved_b["events"])["ok"])
        self.assertEqual(res_b["status"], "RECORDED")

    def test_5_resolve_trade_fx_30s_primary_vs_61s_prior(self) -> None:
        ref_ts = Decimal("1798934400")  # exact minute boundary
        prior = _make_prior_fx_candle(ref_ts, offset_min=-1, close_krw="1440")

        # Received at +30s -> primary candle wins
        primary_30s = _make_fx_candle(ref_ts, Decimal("30"), close_krw="1450")
        res_30 = resolve_trade_fx([primary_30s, prior], ref_ts=ref_ts, now_ts=ref_ts + Decimal("30"))
        self.assertEqual(res_30["status"], "SETTLED")
        self.assertEqual(res_30["candle_role"], "primary")
        self.assertEqual(res_30["fallback_offset_minutes"], 0)
        self.assertEqual(res_30["chosen_candle"].close_krw_per_usdt, Decimal("1450"))

        # Received at +61s -> primary rejected (>60s), prior candle (-1m) wins
        primary_61s = _make_fx_candle(ref_ts, Decimal("61"), close_krw="1455")
        res_61 = resolve_trade_fx([primary_61s, prior], ref_ts=ref_ts, now_ts=ref_ts + Decimal("61"))
        self.assertEqual(res_61["status"], "SETTLED")
        self.assertEqual(res_61["candle_role"], "prior")
        self.assertEqual(res_61["fallback_offset_minutes"], -1)
        self.assertEqual(res_61["chosen_candle"].close_krw_per_usdt, Decimal("1440"))

    def test_6_snapshot_records_peak_and_drawdown_pct(self) -> None:
        ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
        s1 = ledger.record_snapshot(kind="START", ref_ts="100", nav_krw="5000000")
        s2 = ledger.record_snapshot(kind="HOURLY", ref_ts="200", nav_krw="5200000")
        s3 = ledger.record_snapshot(kind="HOURLY", ref_ts="300", nav_krw="4940000")
        self.assertEqual(s1["peak_krw"], "5000000")
        self.assertEqual(Decimal(s1["drawdown_pct"]), Decimal("0"))
        self.assertEqual(s2["peak_krw"], "5200000")
        self.assertEqual(Decimal(s2["drawdown_pct"]), Decimal("0"))
        self.assertEqual(s3["peak_krw"], "5200000")
        self.assertEqual(Decimal(s3["drawdown_pct"]), Decimal("5"))

    def test_7_round2_and_round3_independent_ledgers(self) -> None:
        for rnum in (2, 3):
            spec = get_round_spec(rnum)
            now_dt = (spec.start_kst + timedelta(minutes=10)).astimezone(timezone.utc)
            now_ts = Decimal(f"{now_dt.timestamp():.6f}")
            with tempfile.TemporaryDirectory() as td:
                wd = Path(td)
                run_once(
                    wd,
                    round_spec=spec,
                    now_utc=now_dt,
                    fx_fetcher=lambda rts: ([_make_fx_candle(rts, Decimal("10"))], None),
                    orderbook_fetcher=lambda syms, side: [
                        self._quote(sym, side, "1000", "100", now_ts, age_s=Decimal("1.0")) for sym in syms
                    ],
                    hourly_fetcher=lambda _sym: _make_flat_candles(1000.0),
                )
                ledger_path = wd / f"round{rnum}_ledger.json"
                self.assertTrue(ledger_path.exists())
                saved = json.loads(ledger_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["meta"]["round"], rnum)
                self.assertEqual(Decimal(saved["initial_capital_krw"]), INITIAL_CAPITAL_KRW)
                self.assertTrue(verify_ledger_hash_chain(saved["events"])["ok"])

    def test_8_second_entry_quote_timeout_skips_only_that_symbol_and_saves_other_two(self) -> None:
        now_dt = self._base_time()
        now_ts = Decimal(f"{now_dt.timestamp():.6f}")
        hourly_map = {
            "KRW-BTC": _make_rising_candles(100_000_000.0, r6_pct=0.05, r24_pct=0.08, vol_ratio=2.0),
            "KRW-ETH": _make_rising_candles(4_000_000.0, r6_pct=0.07, r24_pct=0.11, vol_ratio=2.2),
            "KRW-SOL": _make_rising_candles(200_000.0, r6_pct=0.09, r24_pct=0.14, vol_ratio=2.5),
            "KRW-XRP": _make_flat_candles(3_000.0),
        }
        prices = {
            "KRW-BTC": ("100000000", "10"),
            "KRW-ETH": ("4000000", "100"),
            "KRW-SOL": ("200000", "1000"),
            "KRW-XRP": ("3000", "100000"),
        }
        eth_buy_calls = 0

        def ob_fetcher(syms: list[str], side: str) -> list[QuoteRecord]:
            nonlocal eth_buy_calls
            if side == "buy" and syms == ["KRW-ETH"]:
                eth_buy_calls += 1
                raise TimeoutError("upbit orderbook timeout")
            return [self._quote(sym, side, prices[sym][0], prices[sym][1], now_ts, age_s=Decimal("1.0")) for sym in syms if sym in prices]

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            res = run_once(
                wd,
                now_utc=now_dt,
                fx_fetcher=lambda rts: ([_make_fx_candle(rts, Decimal("10"))], None),
                orderbook_fetcher=ob_fetcher,
                hourly_fetcher=lambda sym: hourly_map[sym],
            )
            saved = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))

        self.assertEqual(eth_buy_calls, 3)  # initial + 2 retries
        trades = [e for e in saved["events"] if e["type"] == "TRADE" and e["side"] == "buy"]
        skipped = [e for e in saved["events"] if e["type"] == "TRADE_SKIPPED" and e["side"] == "buy"]
        self.assertEqual(sorted(t["symbol"] for t in trades), ["KRW-BTC", "KRW-SOL"])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["symbol"], "KRW-ETH")
        self.assertTrue(any(r.startswith("quote_fetch_failed:TimeoutError:") for r in skipped[0]["reasons"]))
        self.assertTrue(verify_ledger_hash_chain(saved["events"])["ok"])
        self.assertEqual(res["status"], "RECORDED")

    def test_9_stop_loss_continues_when_one_symbol_exit_quote_fails(self) -> None:
        now_dt = self._base_time()
        now_ts = Decimal(f"{now_dt.timestamp():.6f}")

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            # Seed two open positions both breaching -7% hard stop
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            buy_ts = now_ts - Decimal("3600")
            for sym, base, p, q in [("KRW-BTC", "BTC", "100000000", "0.01"), ("KRW-ETH", "ETH", "4000000", "0.25")]:
                ledger.execute_spot_trade(
                    quote=QuoteRecord(
                        exchange="upbit_krw",
                        symbol=sym,
                        book_version=f"seed-{sym}",
                        side="buy",
                        price=Decimal(p),
                        available_qty=Decimal(q) * Decimal("20"),
                        exchange_ts=buy_ts,
                        received_ts=buy_ts + Decimal("0.2"),
                    ),
                    qty=Decimal(q),
                    signal_ts=buy_ts - Decimal("0.5"),
                    decision_ts=buy_ts + Decimal("0.5"),
                    base_asset=base,
                    is_exit=False,
                )
            ledger.record_snapshot(
                kind="START",
                ref_ts=Decimal(f"{ROUNDS[0].start_kst.timestamp():.6f}"),
                nav_krw=INITIAL_CAPITAL_KRW,
                fx_status="SETTLED",
            )
            doc = {
                "initial_capital_krw": str(INITIAL_CAPITAL_KRW),
                "balances": ledger._snapshot_balances(),
                "meta": {
                    "round": 1,
                    "recorded_slots": [
                        f"{ROUNDS[0].start_kst.strftime('%Y-%m-%dT%H:%M')}::START",
                        f"{now_dt.astimezone(KST).strftime('%Y-%m-%dT%H:%M')}::HOURLY",
                    ],
                    "pending_fx_slots": [],
                    "positions": {
                        "KRW-BTC": {"entry_price": "100000000", "peak_price": "100000000", "opened_ts": str(now_ts - Decimal("3600")), "qty": "0.01"},
                        "KRW-ETH": {"entry_price": "4000000", "peak_price": "4000000", "opened_ts": str(now_ts - Decimal("3600")), "qty": "0.25"},
                    },
                    "post_fill_seq": 0,
                    "fx_errors": [],
                },
                "events": ledger.events,
            }
            (wd / "round1_ledger.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")

            btc_exit_calls = 0

            def ob_fetcher(syms: list[str], side: str) -> list[QuoteRecord]:
                nonlocal btc_exit_calls
                if side == "sell" and syms == ["KRW-BTC"]:
                    btc_exit_calls += 1
                    raise TimeoutError("btc exit quote timeout")
                out = []
                for sym in syms:
                    px = "90000000" if sym == "KRW-BTC" else "3600000"
                    out.append(self._quote(sym, side, px, "50", now_ts, age_s=Decimal("1.0")))
                return out

            run_once(
                wd,
                now_utc=now_dt,
                fx_fetcher=lambda rts: ([_make_fx_candle(rts, Decimal("10"))], None),
                orderbook_fetcher=ob_fetcher,
                hourly_fetcher=lambda _sym: _make_flat_candles(100.0),
            )
            saved = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))

        self.assertEqual(btc_exit_calls, 3)
        sells = [e for e in saved["events"] if e["type"] == "TRADE" and e["side"] == "sell"]
        skipped = [e for e in saved["events"] if e["type"] == "TRADE_SKIPPED" and e["side"] == "sell"]
        self.assertEqual([s["symbol"] for s in sells], ["KRW-ETH"])
        self.assertNotIn("KRW-ETH", saved["meta"]["positions"])
        self.assertIn("KRW-BTC", saved["meta"]["positions"])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["symbol"], "KRW-BTC")
        self.assertTrue(any(r.startswith("quote_fetch_failed:TimeoutError:") for r in skipped[0]["reasons"]))
        self.assertTrue(verify_ledger_hash_chain(saved["events"])["ok"])

    def test_10_batch_quote_error_saves_state_and_defers_valuation_slot(self) -> None:
        now_dt = self._base_time()

        def always_fail(_syms: list[str], _side: str) -> list[QuoteRecord]:
            raise ConnectionError("network unreachable")

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            res = run_once(
                wd,
                now_utc=now_dt,
                fx_fetcher=lambda rts: ([_make_fx_candle(rts, Decimal("10"))], None),
                orderbook_fetcher=always_fail,
                hourly_fetcher=lambda _sym: _make_flat_candles(100.0),
            )
            saved = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))

        q_errs = [e for e in saved["events"] if e["type"] == "QUOTE_FETCH_ERROR"]
        self.assertEqual(len(q_errs), 2)  # strategy_start + valuation
        phases = {e["phase"] for e in q_errs}
        self.assertEqual(phases, {"strategy_start", "valuation"})
        # Deferred HOURLY slot is NOT marked recorded so next run fills it
        self.assertNotIn("2027-01-01T10:00::HOURLY", saved["meta"]["recorded_slots"])
        self.assertIsNotNone(res["valuation_quote_error"])
        self.assertTrue(verify_ledger_hash_chain(saved["events"])["ok"])

    def test_11_relay_commits_and_pushes_even_when_python_cycle_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            origin = root / "origin.git"
            work = root / "work"
            subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
            subprocess.run(["git", "init", "-b", "test-state", str(work)], check=True, capture_output=True)
            subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=str(work), check=True, capture_output=True)

            call_count = 0

            def failing_then_ok(wd: Path):
                nonlocal call_count
                call_count += 1
                ledger_file = wd / "relay_test_ledger.json"
                ledger_file.write_text(json.dumps({"cycle": call_count}), encoding="utf-8")
                if call_count == 1:
                    raise RuntimeError("simulated crash after fill")
                return {"status": "RECORDED", "cycle": call_count}

            summary = run_relay_loop(
                workdir=work,
                round_number=1,
                branch="test-state",
                ledger_filename="relay_test_ledger.json",
                minutes=5,
                interval_seconds=10,
                max_cycles=2,
                allow_outside_window=True,
                commit_label="relay-unit-test:",
                cycle_fn=failing_then_ok,
                sleep_fn=lambda _s: None,
            )

            self.assertEqual(summary["cycles_executed"], 2)
            self.assertEqual(summary["cycle_errors"], 1)
            self.assertEqual(summary["commits_pushed"], 2)

            # Verify bare origin actually has both commits on test-state
            log_out = subprocess.run(
                ["git", "log", "--oneline", "test-state"],
                cwd=str(origin),
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip().splitlines()
            self.assertEqual(len(log_out), 2)
            content = subprocess.run(
                ["git", "show", "test-state:relay_test_ledger.json"],
                cwd=str(origin),
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertEqual(json.loads(content)["cycle"], 2)


if __name__ == "__main__":
    unittest.main()
