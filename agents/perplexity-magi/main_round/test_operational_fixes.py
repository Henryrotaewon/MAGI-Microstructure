"""Regression tests for operational fixes on top of commit c679972.

Covers:
1. Smart pre-flight gate (queued cancellations, gate-stopped runs, safety_push success,
   transient gh retry, and blocking genuine unpushed failures).
2. Multi-level orderbook valuation and 10%-per-level exit liquidation (round-end flatten).
3. Relay handoff boundary guard near :00 and 07:30 KST evaluation slots.
4. Workflow YAML consistency across R1-R3 and isolated relay-test workflow.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from main_round.gate_check import evaluate_gate
from main_round.ledger import AppendOnlyLedger, FxCandleRecord, QuoteRecord
from main_round.live_feed import parse_upbit_orderbook
from main_round.main_round_relay import _should_extend_for_eval_boundary
from main_round.main_round_runner import (
    _save_state,
    _try_compute_spot_nav_from_quotes,
    run_once,
)
from main_round.rules import EXTRA_ONE_WAY_COST_RATE, INITIAL_CAPITAL_KRW, KST, ROUNDS, TAKER_FEES


def _fx_for(ref_ts: Decimal) -> list[FxCandleRecord]:
    start = (int(ref_ts) // 60) * 60 - 60
    return [
        FxCandleRecord(
            source="upbit_krw_usdt_1m",
            candle_start_ts=Decimal(start),
            candle_end_ts=Decimal(start + 60),
            close_krw_per_usdt=Decimal("1350"),
            received_ts=ref_ts + Decimal("5"),
            raw_ref="test-fx",
        )
    ]


def _make_jobs(loop_concl: str | None, safety_concl: str | None) -> dict:
    steps = []
    if loop_concl is not None:
        steps.append({
            "name": "Run Main Round 1 relay loop (15m cadence, per-cycle commit & push)",
            "status": "completed",
            "conclusion": loop_concl,
        })
    if safety_concl is not None:
        steps.append({
            "name": "Safety commit & push on any exit",
            "status": "completed",
            "conclusion": safety_concl,
        })
    return {"jobs": [{"steps": steps}]}


class TestOperationalFixes(unittest.TestCase):
    def test_gate_ignores_queued_cancellations_before_success(self) -> None:
        runs = [
            {"databaseId": 103, "conclusion": "cancelled", "url": "https://example/103"},
            {"databaseId": 102, "conclusion": "cancelled", "url": "https://example/102"},
            {"databaseId": 101, "conclusion": "success", "url": "https://example/101"},
        ]

        def fake_gh(args: list[str]) -> str:
            if args[:2] == ["run", "list"]:
                return json.dumps(runs)
            # Both cancelled runs never started the loop step
            return json.dumps({"jobs": []})

        res = evaluate_gate(repo="o/r", workflow="w.yml", current_run_id="104", run_gh=fake_gh, sleep_fn=lambda _: None)
        self.assertTrue(res["allow"])
        self.assertEqual(res["reason"], "prior_run_succeeded")
        self.assertEqual(len(res["skipped_runs"]), 2)

    def test_gate_ignores_gate_stopped_run_and_allows_safety_pushed_failure(self) -> None:
        runs = [
            {"databaseId": 202, "conclusion": "failure", "url": "https://example/202"},
            {"databaseId": 201, "conclusion": "failure", "url": "https://example/201"},
        ]
        jobs_map = {
            "202": _make_jobs(loop_concl=None, safety_concl=None),  # stopped in gate
            "201": _make_jobs(loop_concl="failure", safety_concl="success"),  # python crashed, safety_push ok
        }

        def fake_gh(args: list[str]) -> str:
            if args[:2] == ["run", "list"]:
                return json.dumps(runs)
            rid = args[1].split("/")[-2]
            return json.dumps(jobs_map[rid])

        res = evaluate_gate(repo="o/r", workflow="w.yml", current_run_id="203", run_gh=fake_gh, sleep_fn=lambda _: None)
        self.assertTrue(res["allow"])
        self.assertEqual(res["checked_run_id"], "201")
        self.assertIn("safety_push_succeeded", res["reason"])

    def test_gate_blocks_genuine_unpushed_failure_even_after_gate_stop(self) -> None:
        runs = [
            {"databaseId": 302, "conclusion": "failure", "url": "https://example/302"},
            {"databaseId": 301, "conclusion": "failure", "url": "https://example/301"},
        ]
        jobs_map = {
            "302": _make_jobs(loop_concl="skipped", safety_concl="skipped"),
            "301": _make_jobs(loop_concl="failure", safety_concl="failure"),
        }

        def fake_gh(args: list[str]) -> str:
            if args[:2] == ["run", "list"]:
                return json.dumps(runs)
            rid = args[1].split("/")[-2]
            return json.dumps(jobs_map[rid])

        res = evaluate_gate(repo="o/r", workflow="w.yml", current_run_id="303", run_gh=fake_gh, sleep_fn=lambda _: None)
        self.assertFalse(res["allow"])
        self.assertEqual(res["checked_run_id"], "301")

    def test_gate_retries_transient_gh_error_and_blocks_persistent_error(self) -> None:
        attempts = [0]

        def flaky_gh(args: list[str]) -> str:
            attempts[0] += 1
            if attempts[0] == 1:
                raise RuntimeError("transient 502")
            return json.dumps([{"databaseId": 401, "conclusion": "success", "url": "https://example/401"}])

        res_ok = evaluate_gate(repo="o/r", workflow="w.yml", run_gh=flaky_gh, retries=3, sleep_fn=lambda _: None)
        self.assertTrue(res_ok["allow"])
        self.assertEqual(attempts[0], 2)

        def dead_gh(args: list[str]) -> str:
            raise RuntimeError("API down")

        res_bad = evaluate_gate(repo="o/r", workflow="w.yml", run_gh=dead_gh, retries=3, sleep_fn=lambda _: None)
        self.assertFalse(res_bad["allow"])
        self.assertIn("gh_run_list_failed_after_3_retries", res_bad["reason"])

    def test_parse_upbit_orderbook_captures_multiple_levels(self) -> None:
        payload = [{
            "market": "KRW-BTC",
            "timestamp": 1798934400000,
            "orderbook_units": [
                {"ask_price": 100, "bid_price": 99, "ask_size": 1, "bid_size": 2},
                {"ask_price": 101, "bid_price": 98, "ask_size": 3, "bid_size": 4},
                {"ask_price": 102, "bid_price": 97, "ask_size": 5, "bid_size": 6},
            ],
        }]
        recs = parse_upbit_orderbook(payload, side="sell", received_ts=Decimal("1798934400.1"))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].price, Decimal("99"))
        self.assertEqual(recs[0].levels, (
            (Decimal("99"), Decimal("2")),
            (Decimal("98"), Decimal("4")),
            (Decimal("97"), Decimal("6")),
        ))

    def test_multilevel_nav_and_round_end_flatten_walk_10pct_per_level(self) -> None:
        # 1.25M KRW position: 0.0125 BTC at ~100M KRW/BTC.
        # Level 1 displays only 0.05 BTC (10% = 0.005 BTC usable < 0.0125 BTC held!).
        # Level 2 displays 0.05 BTC (10% = 0.005 BTC usable).
        # Level 3 displays 0.10 BTC (10% = 0.010 BTC usable -> covers remaining 0.0025 BTC).
        t0 = datetime(2027, 1, 10, 8, 30, 5, tzinfo=KST).astimezone(timezone.utc)
        t0_ts = Decimal(f"{t0.timestamp():.6f}")
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            ledger.execute_spot_trade(
                quote=QuoteRecord(
                    exchange="upbit_krw",
                    symbol="KRW-BTC",
                    book_version="entry-seed",
                    side="buy",
                    price=Decimal("100000000"),
                    available_qty=Decimal("10"),
                    exchange_ts=t0_ts - Decimal("3600.2"),
                    received_ts=t0_ts - Decimal("3600.1"),
                ),
                qty=Decimal("0.0125"),
                signal_ts=t0_ts - Decimal("3600.5"),
                decision_ts=t0_ts - Decimal("3600"),
                base_asset="BTC",
                is_exit=False,
            )
            multi_bid = QuoteRecord(
                exchange="upbit_krw",
                symbol="KRW-BTC",
                book_version="multi-l3",
                side="sell",
                price=Decimal("100000000"),
                available_qty=Decimal("0.05"),
                exchange_ts=t0_ts + Decimal("0.1"),
                received_ts=t0_ts + Decimal("0.2"),
                levels=(
                    (Decimal("100000000"), Decimal("0.05")),  # cap 0.005
                    (Decimal("99000000"), Decimal("0.05")),   # cap 0.005
                    (Decimal("98000000"), Decimal("0.10")),   # cap 0.010 (uses 0.0025)
                ),
            )
            nav, missing, thin = _try_compute_spot_nav_from_quotes(ledger, {"KRW-BTC": multi_bid})
            self.assertIsNotNone(nav)
            self.assertEqual(missing, [])
            self.assertEqual(thin, [])
            expected_gross = (
                Decimal("0.005") * Decimal("100000000")
                + Decimal("0.005") * Decimal("99000000")
                + Decimal("0.0025") * Decimal("98000000")
            )
            expected_btc_net = expected_gross * (Decimal("1") - TAKER_FEES["upbit_krw"] - EXTRA_ONE_WAY_COST_RATE)
            expected_nav = ledger.balances["upbit_krw"]["KRW"] + expected_btc_net
            self.assertEqual(nav, expected_nav)

            # Now run round_end_flatten at 08:30:05 KST -> sells ALL 0.0125 BTC across 3 levels!
            start_key = ROUNDS[0].start_kst.strftime("%Y-%m-%dT%H:%M") + "::START"
            meta = {
                "round": 1,
                "recorded_slots": [start_key, "2027-01-10T08:00::HOURLY"],
                "missed_slots": [],
                "pending_fx_slots": [],
                "pending_post_fills": [],
                "unresolved_post_fills": [],
                "positions": {
                    "KRW-BTC": {
                        "entry_price": "100000000",
                        "peak_price": "100000000",
                        "opened_ts": str(t0_ts - Decimal("3600")),
                        "qty": "0.0125",
                    }
                },
                "post_fill_seq": 0,
                "fx_errors": [],
            }
            sp = wd / "round1_ledger.json"
            _save_state(sp, ledger, meta)

            def ob_multi(syms: list[str], side: str):
                return [
                    QuoteRecord(
                        exchange="upbit_krw",
                        symbol=s,
                        book_version="flat-multi",
                        side=side,
                        price=Decimal("100000000"),
                        available_qty=Decimal("0.05"),
                        exchange_ts=t0_ts + Decimal("0.1"),
                        received_ts=t0_ts + Decimal("0.2"),
                        levels=(
                            (Decimal("100000000"), Decimal("0.05")),
                            (Decimal("99000000"), Decimal("0.05")),
                            (Decimal("98000000"), Decimal("0.10")),
                        ),
                    )
                    for s in syms
                ]

            run_once(
                wd,
                now_utc=t0,
                fx_fetcher=lambda r: (_fx_for(r), None),
                orderbook_fetcher=ob_multi,
                hourly_fetcher=lambda _s: [],
            )
            saved = json.loads(sp.read_text(encoding="utf-8"))
            self.assertEqual(Decimal(saved["balances"]["upbit_krw"].get("BTC", "0")), Decimal("0"))
            self.assertEqual(saved["meta"]["positions"], {})

    def test_handoff_boundary_guard(self) -> None:
        # 2 minutes before 10:00:05 KST -> MUST hold and evaluate 10:00:05
        slot_1000 = datetime(2027, 1, 3, 10, 0, 5, tzinfo=KST).timestamp()
        deadline_0958 = datetime(2027, 1, 3, 9, 58, 0, tzinfo=KST).timestamp()
        self.assertTrue(_should_extend_for_eval_boundary(slot_1000, deadline_0958))

        # 2 minutes before 07:30:05 KST -> MUST hold and evaluate 07:30:05
        slot_0730 = datetime(2027, 1, 4, 7, 30, 5, tzinfo=KST).timestamp()
        deadline_0728 = datetime(2027, 1, 4, 7, 28, 0, tzinfo=KST).timestamp()
        self.assertTrue(_should_extend_for_eval_boundary(slot_0730, deadline_0728))

        # 2 minutes before 10:15:05 KST (non-hourly, non-07:30) -> normal handoff
        slot_1015 = datetime(2027, 1, 3, 10, 15, 5, tzinfo=KST).timestamp()
        deadline_1013 = datetime(2027, 1, 3, 10, 13, 0, tzinfo=KST).timestamp()
        self.assertFalse(_should_extend_for_eval_boundary(slot_1015, deadline_1013))

    def test_all_four_workflows_share_gate_check_module(self) -> None:
        wf_dir = Path(__file__).resolve().parents[3] / ".github" / "workflows"
        for fname in (
            "perplexity-main-round.yml",
            "perplexity-main-round-2.yml",
            "perplexity-main-round-3.yml",
            "perplexity-main-round-relay-test.yml",
        ):
            text = (wf_dir / fname).read_text(encoding="utf-8")
            self.assertIn("python3 -m main_round.gate_check", text, fname)
            self.assertIn("steps.gate.outcome == 'success'", text, fname)

    def test_gate_paginates_past_20_skipped_runs_and_blocks_older_unpushed_failure(self) -> None:
        # 20 gate-blocked failures in the first batch, hiding real unpushed failure #1001
        first_20 = [{"databaseId": 1025 - i, "conclusion": "failure"} for i in range(20)]
        older_runs = [{"id": 1025 - i, "conclusion": "failure"} for i in range(20)] + [
            {"id": 1001, "conclusion": "failure"},
        ]

        def fake_gh(args: list[str]) -> str:
            if args[:2] == ["run", "list"]:
                return json.dumps(first_20)
            if args[0] == "api" and "/workflows/" in args[1]:
                return json.dumps({"total_count": 21, "workflow_runs": older_runs})
            rid = args[1].split("/")[-2]
            if rid == "1001":
                return json.dumps(_make_jobs(loop_concl="failure", safety_concl="failure"))
            return json.dumps(_make_jobs(loop_concl="skipped", safety_concl="skipped"))

        res = evaluate_gate(
            repo="o/r",
            workflow="w.yml",
            current_run_id="9999",
            limit=20,
            max_pages=2,
            run_gh=fake_gh,
            sleep_fn=lambda _: None,
        )
        self.assertFalse(res["allow"])
        self.assertEqual(res["checked_run_id"], "1001")
        self.assertEqual(len(res["skipped_runs"]), 20)

    def test_gate_fails_closed_when_pagination_hits_max_pages_without_decisive_run(self) -> None:
        first_20 = [{"databaseId": 2000 - i, "conclusion": "failure"} for i in range(20)]
        page_100 = [{"id": 2000 - i, "conclusion": "failure"} for i in range(100)]

        def fake_gh(args: list[str]) -> str:
            if args[:2] == ["run", "list"]:
                return json.dumps(first_20)
            if args[0] == "api" and "/workflows/" in args[1]:
                # total_count 500 > 100 * max_pages(1), all skipped -> must fail closed!
                return json.dumps({"total_count": 500, "workflow_runs": page_100})
            return json.dumps(_make_jobs(loop_concl="skipped", safety_concl="skipped"))

        res = evaluate_gate(
            repo="o/r",
            workflow="w.yml",
            current_run_id="9999",
            limit=20,
            max_pages=1,
            run_gh=fake_gh,
            sleep_fn=lambda _: None,
        )
        self.assertFalse(res["allow"])
        self.assertIn("gate_scan_exhausted_without_decisive_run", res["reason"])


if __name__ == "__main__":
    unittest.main()
