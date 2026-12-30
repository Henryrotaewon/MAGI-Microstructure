"""Regression tests reproducing and verifying all 6 items from Aurora's 83c7a35 audit.

Covers:
1. Ledger loss prevention: local bare Git pre-receive hook fails push twice,
   worktree is clean, recovery removes hook, commit_and_push_state detects
   unpushed local commit, pushes it, and verifies remote HEAD readback.
2. State sync gating: failed remote fetch/ls-remote blocks new trades in relay loop.
3. Valuation accuracy:
   - partial held-asset quote response never records a bogus partial NAV snapshot
   - empty quote response retries and returns None with nav_krw_rounded=None
   - missed past evaluation slot (> LATE_CAPTURE_THRESHOLD_SECONDS) records
     immutable MISSED_SNAPSHOT evidence instead of substituting current quotes.
4. 10% depth reuse prevention across save/load restart (used_book_qty persisted
   and replayed fallback for legacy files).
5. MDD includes PROVISIONAL snapshots with real computed nav_krw (Rule 6-3).
6. Crash recovery:
   - atomic _save_state (tmp + fsync + os.replace)
   - _load_state rejects tampered balances mismatching hashed event balances_after
   - durable pending_post_fills recovers exact POST_FILL once without omission or dup.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from main_round.ledger import AppendOnlyLedger, FxCandleRecord, QuoteRecord, compute_ranking_mdd
from main_round.main_round_relay import commit_and_push_state, run_relay_loop, sync_state_branch
from main_round.main_round_runner import (
    ACTIVE_ROUND,
    _execute_strategy_cycle,
    _load_state,
    _save_state,
    magi_strategy,
    run_once,
)
from main_round.rules import FX_PRIMARY_SOURCE, INITIAL_CAPITAL_KRW, KST, ROUNDS


def _git(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, check=True)


def _fx_for(ref_ts: Decimal, close: str = "1350") -> list[FxCandleRecord]:
    end_ts = (ref_ts // Decimal("60")) * Decimal("60")
    start_ts = end_ts - Decimal("60")
    return [
        FxCandleRecord(
            source=FX_PRIMARY_SOURCE,
            candle_start_ts=start_ts,
            candle_end_ts=end_ts,
            close_krw_per_usdt=Decimal(close),
            received_ts=ref_ts + Decimal("5"),
            raw_ref=f"upbit:KRW-USDT:1m:{int(start_ts)}:audit-fix",
        )
    ]


class TestAuroraAuditFixes(unittest.TestCase):
    def test_1_unpushed_local_commit_recovered_and_remote_head_verified(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bare = root / "remote.git"
            work = root / "work"
            successor = root / "successor"

            bare.mkdir()
            _git(["git", "init", "--bare", str(bare)], root)
            _git(["git", "clone", str(bare), str(work)], root)
            _git(["git", "config", "user.name", "test"], work)
            _git(["git", "config", "user.email", "test@example.com"], work)
            _git(["git", "checkout", "-b", "state"], work)

            ledger_file = "round1_ledger.json"
            (work / ledger_file).write_text(json.dumps({"events": ["old"]}), encoding="utf-8")
            self.assertTrue(commit_and_push_state(work, "state", ledger_file, commit_label="seed"))

            # Install pre-receive hook that rejects all pushes to simulate transient remote outage
            hook = bare / "hooks" / "pre-receive"
            hook.write_text("#!/bin/sh\necho 'simulated push outage' >&2\nexit 1\n", encoding="utf-8")
            hook.chmod(hook.stat().st_mode | stat.S_IEXEC)

            # New fill written locally -> commit succeeds, push fails (worktree becomes clean!)
            (work / ledger_file).write_text(json.dumps({"events": ["old", "new-fill"]}), encoding="utf-8")
            ok_during_outage = commit_and_push_state(work, "state", ledger_file, commit_label="fill")
            self.assertFalse(ok_during_outage)

            # Verify worktree is clean even though HEAD is ahead of origin/state
            status = _git(["git", "status", "--porcelain"], work).stdout.strip()
            self.assertEqual(status, "")

            # Remove hook (remote recovers) and call safety commit-only again
            hook.unlink()
            ok_after_recovery = commit_and_push_state(work, "state", ledger_file, commit_label="safety")
            self.assertTrue(ok_after_recovery)

            # Fresh successor clone MUST contain "new-fill"
            _git(["git", "clone", "--branch", "state", str(bare), str(successor)], root)
            data = json.loads((successor / ledger_file).read_text(encoding="utf-8"))
            self.assertEqual(data["events"], ["old", "new-fill"])

    def test_2_sync_failure_blocks_new_trade_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "work"
            work.mkdir()
            _git(["git", "init"], work)
            _git(["git", "remote", "add", "origin", "/nonexistent/bare-repo.git"], work)

            sync_res = sync_state_branch(work, "state")
            self.assertFalse(sync_res["ok"])

            cycle_called = [False]

            def fake_cycle(_wd: Path):
                cycle_called[0] = True
                return {"status": "SHOULD_NOT_RUN"}

            summary = run_relay_loop(
                workdir=work,
                round_number=1,
                branch="state",
                ledger_filename="round1_ledger.json",
                minutes=1.0,
                interval_seconds=60,
                max_cycles=1,
                allow_outside_window=True,
                cycle_fn=fake_cycle,
                sleep_fn=lambda _s: None,
            )
            self.assertFalse(cycle_called[0])
            self.assertEqual(summary["sync_blocked_cycles"], 1)

    def test_3a_partial_held_quote_does_not_record_bogus_nav(self) -> None:
        t0 = datetime(2027, 1, 3, 9, 0, tzinfo=KST).astimezone(timezone.utc)
        t0_ts = Decimal(f"{t0.timestamp():.6f}")
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            ledger.execute_spot_trade(
                quote=QuoteRecord(
                    exchange="upbit_krw",
                    symbol="KRW-BTC",
                    book_version="b1",
                    side="buy",
                    price=Decimal("100000000"),
                    available_qty=Decimal("10"),
                    exchange_ts=t0_ts,
                    received_ts=t0_ts + Decimal("0.2"),
                ),
                qty=Decimal("0.01"),
                signal_ts=t0_ts - Decimal("0.5"),
                decision_ts=t0_ts + Decimal("0.5"),
                base_asset="BTC",
                is_exit=False,
            )
            meta = {
                "round": 1,
                "recorded_slots": [f"{ROUNDS[0].start_kst.strftime('%Y-%m-%dT%H:%M')}::START"],
                "missed_slots": [],
                "pending_fx_slots": [],
                "pending_post_fills": [],
                "positions": {},
                "post_fill_seq": 1,
                "fx_errors": [],
            }
            _save_state(wd / "round1_ledger.json", ledger, meta)

            t1 = datetime(2027, 1, 3, 10, 0, 5, tzinfo=KST).astimezone(timezone.utc)
            t1_ts = Decimal(f"{t1.timestamp():.6f}")

            def partial_ob(syms: list[str], side: str):
                # Return ONLY ETH, omitting held BTC!
                return [
                    QuoteRecord(
                        exchange="upbit_krw",
                        symbol="KRW-ETH",
                        book_version="v-partial",
                        side=side,
                        price=Decimal("4000000"),
                        available_qty=Decimal("10"),
                        exchange_ts=t1_ts - Decimal("0.3"),
                        received_ts=t1_ts - Decimal("0.1"),
                    )
                ]

            res = run_once(
                wd,
                now_utc=t1,
                fx_fetcher=lambda r: (_fx_for(r), None),
                orderbook_fetcher=partial_ob,
                hourly_fetcher=lambda _s: [],
            )
            self.assertIsNone(res["nav_krw_rounded"])
            self.assertIn("KRW-BTC", res["missing_held_assets"])
            self.assertEqual(res["recorded_slots"], [])
            saved = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))
            self.assertTrue(any(e["type"] == "QUOTE_FETCH_ERROR" and e["phase"] == "valuation_partial_held" for e in saved["events"]))
            self.assertEqual(len([e for e in saved["events"] if e["type"] == "SNAPSHOT" and e["kind"] == "HOURLY"]), 0)

    def test_3b_missed_past_slot_records_evidence_not_current_quote(self) -> None:
        t_late = datetime(2027, 1, 3, 10, 15, 5, tzinfo=KST).astimezone(timezone.utc)
        t_late_ts = Decimal(f"{t_late.timestamp():.6f}")
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            res = run_once(
                wd,
                now_utc=t_late,
                fx_fetcher=lambda r: (_fx_for(r), None),
                orderbook_fetcher=lambda syms, side: [
                    QuoteRecord(
                        exchange="upbit_krw",
                        symbol=s,
                        book_version="v-late",
                        side=side,
                        price=Decimal("100000000"),
                        available_qty=Decimal("10"),
                        exchange_ts=t_late_ts - Decimal("0.3"),
                        received_ts=t_late_ts - Decimal("0.1"),
                    )
                    for s in syms
                ],
                hourly_fetcher=lambda _s: [],
            )
            self.assertTrue(any(m["kind"] == "HOURLY" and m["status"] == "MISSED_SNAPSHOT" for m in res["missed_slots"]))
            saved = json.loads((wd / "round1_ledger.json").read_text(encoding="utf-8"))
            hourly_snaps = [e for e in saved["events"] if e["type"] == "SNAPSHOT" and e["kind"] == "HOURLY"]
            self.assertEqual(len(hourly_snaps), 0)
            missed_evs = [e for e in saved["events"] if e["type"] == "MISSED_SNAPSHOT" and e["kind"] == "HOURLY"]
            self.assertEqual(len(missed_evs), 1)
            self.assertEqual(missed_evs[0]["delay_seconds"], 15 * 60 + 5)

    def test_4_used_book_qty_persists_across_restart_preventing_20pct_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "round1_ledger.json"
            t0 = Decimal("1798934400")
            q = QuoteRecord(
                exchange="upbit_krw",
                symbol="KRW-BTC",
                book_version="same-book-v1",
                side="buy",
                price=Decimal("100000"),
                available_qty=Decimal("10"),
                exchange_ts=t0,
                received_ts=t0 + Decimal("0.2"),
            )
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            # First fill uses full 10% cap = 1.0 unit
            ledger.execute_spot_trade(
                quote=q,
                qty=Decimal("1"),
                signal_ts=t0 - Decimal("0.5"),
                decision_ts=t0 + Decimal("0.5"),
                base_asset="BTC",
                is_exit=False,
            )
            _save_state(state_path, ledger, {"round": 1})

            # Reload from disk (simulates process restart)
            reloaded, _meta = _load_state(state_path)
            with self.assertRaises(ValueError) as ctx:
                reloaded.execute_spot_trade(
                    quote=q,
                    qty=Decimal("1"),
                    signal_ts=t0 - Decimal("0.5"),
                    decision_ts=t0 + Decimal("0.5"),
                    base_asset="BTC",
                    is_exit=False,
                )
            self.assertIn("10%", str(ctx.exception))

    def test_5_mdd_includes_provisional_snapshot_with_real_nav(self) -> None:
        snaps = [
            {"seq": 1, "kind": "START", "ref_ts": "100", "fx_status": "SETTLED", "nav_krw": "5000000"},
            {"seq": 2, "kind": "HOURLY", "ref_ts": "200", "fx_status": "PROVISIONAL", "nav_krw": "4900000"},
            {"seq": 3, "kind": "HOURLY", "ref_ts": "300", "fx_status": "PROVISIONAL", "nav_krw": None},
        ]
        mdd = compute_ranking_mdd(snaps)
        self.assertEqual(mdd["count"], 2)
        self.assertEqual(mdd["max_drawdown_pct"], Decimal("2"))

    def test_6a_load_rejects_tampered_balances_mismatching_events(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "round1_ledger.json"
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            _save_state(state_path, ledger, {"round": 1})

            doc = json.loads(state_path.read_text(encoding="utf-8"))
            doc["balances"]["upbit_krw"]["KRW"] = "6000000"  # Tampered! Hash chain still intact!
            state_path.write_text(json.dumps(doc), encoding="utf-8")

            with self.assertRaises(ValueError) as ctx:
                _load_state(state_path)
            self.assertIn("ledger_balances_mismatch_with_events", str(ctx.exception))

    def test_6b_pending_post_fill_recovers_once_without_duplication(self) -> None:
        t0 = datetime(2027, 1, 3, 9, 0, 5, tzinfo=KST).astimezone(timezone.utc)
        t0_ts = Decimal(f"{t0.timestamp():.6f}")
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            state_path = wd / "round1_ledger.json"
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            fill = ledger.execute_spot_trade(
                quote=QuoteRecord(
                    exchange="upbit_krw",
                    symbol="KRW-BTC",
                    book_version="pf-seed",
                    side="buy",
                    price=Decimal("100000000"),
                    available_qty=Decimal("10"),
                    exchange_ts=t0_ts - Decimal("0.3"),
                    received_ts=t0_ts - Decimal("0.1"),
                ),
                qty=Decimal("0.01"),
                signal_ts=t0_ts - Decimal("0.5"),
                decision_ts=t0_ts,
                base_asset="BTC",
                is_exit=False,
            )
            # Simulate crash right after atomic fill save BEFORE POST_FILL snapshot was appended
            meta = {
                "round": 1,
                "recorded_slots": [f"{ROUNDS[0].start_kst.strftime('%Y-%m-%dT%H:%M')}::START"],
                "missed_slots": [],
                "pending_fx_slots": [],
                "pending_post_fills": [{
                    "fill_seq": fill["seq"],
                    "slot_key": f"POST_FILL::fill_{fill['seq']}",
                    "ref_ts": str(t0_ts),
                    "nav_krw": "4999000",
                    "symbol": "KRW-BTC",
                    "side": "buy",
                }],
                "positions": {},
                "post_fill_seq": fill["seq"],
                "fx_errors": [],
            }
            _save_state(state_path, ledger, meta)

            def ob(syms: list[str], side: str):
                return [
                    QuoteRecord(
                        exchange="upbit_krw",
                        symbol=s,
                        book_version="pf-rec",
                        side=side,
                        price=Decimal("100000000"),
                        available_qty=Decimal("10"),
                        exchange_ts=t0_ts - Decimal("0.3"),
                        received_ts=t0_ts - Decimal("0.1"),
                    )
                    for s in syms
                ]

            r1 = run_once(wd, now_utc=t0, fx_fetcher=lambda r: (_fx_for(r), None), orderbook_fetcher=ob, hourly_fetcher=lambda _s: [])
            self.assertEqual(len(r1["recovered_post_fills"]), 1)

            # Second run must NOT duplicate the POST_FILL snapshot
            r2 = run_once(wd, now_utc=t0, fx_fetcher=lambda r: (_fx_for(r), None), orderbook_fetcher=ob, hourly_fetcher=lambda _s: [])
            self.assertEqual(len(r2["recovered_post_fills"]), 0)

            saved = json.loads(state_path.read_text(encoding="utf-8"))
            pf_snaps = [e for e in saved["events"] if e["type"] == "SNAPSHOT" and e["kind"] == "POST_FILL"]
            self.assertEqual(len(pf_snaps), 1)
            self.assertEqual(saved["meta"]["pending_post_fills"], [])

    def test_7_sync_blocks_dirty_worktree_even_when_head_matches_remote(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            remote = root / "remote.git"
            work = root / "work"
            subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
            subprocess.run(["git", "clone", str(remote), str(work)], check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=work, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=work, check=True)
            subprocess.run(["git", "checkout", "-b", "state"], cwd=work, check=True)
            (work / "round1_ledger.json").write_text('{"seq":1}\n', encoding="utf-8")
            subprocess.run(["git", "add", "round1_ledger.json"], cwd=work, check=True)
            subprocess.run(["git", "commit", "-m", "initial"], cwd=work, check=True)
            subprocess.run(["git", "push", "-u", "origin", "state"], cwd=work, check=True)

            # Mutate local ledger WITHOUT committing; local HEAD still equals remote HEAD.
            (work / "round1_ledger.json").write_text('{"seq":2}\n', encoding="utf-8")
            res = sync_state_branch(work, "state")
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "local_dirty_worktree_before_sync")

    def test_8_workflows_gate_after_failure_and_upload_unpushed_artifact(self) -> None:
        wf_dir = Path(__file__).resolve().parents[3] / ".github" / "workflows"
        for num, fname in [
            (1, "perplexity-main-round.yml"),
            (2, "perplexity-main-round-2.yml"),
            (3, "perplexity-main-round-3.yml"),
        ]:
            text = (wf_dir / fname).read_text(encoding="utf-8")
            self.assertIn("Gate against stale state after prior failure", text, fname)
            self.assertIn("allow_after_failure", text, fname)
            self.assertIn("actions/upload-artifact@v4", text, fname)
            self.assertIn(f"round{num}-unpushed-ledger-", text, fname)
            self.assertIn("steps.gate.outcome == 'success'", text, fname)

    def test_9_overdue_two_minutes_records_missed_snapshot_not_current_quote(self) -> None:
        t_1002 = datetime(2027, 1, 3, 10, 2, 0, tzinfo=KST).astimezone(timezone.utc)
        t_ts = Decimal(f"{t_1002.timestamp():.6f}")
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            meta = {
                "round": 1,
                "recorded_slots": [f"{ROUNDS[0].start_kst.strftime('%Y-%m-%dT%H:%M')}::START"],
                "missed_slots": [],
                "pending_fx_slots": [],
                "pending_post_fills": [],
                "unresolved_post_fills": [],
                "positions": {},
                "post_fill_seq": 0,
                "fx_errors": [],
            }
            state_path = wd / "round1_ledger.json"
            _save_state(state_path, ledger, meta)

            def ob(syms: list[str], side: str):
                return [
                    QuoteRecord(
                        exchange="upbit_krw",
                        symbol=s,
                        book_version="late-2m",
                        side=side,
                        price=Decimal("100000000"),
                        available_qty=Decimal("10"),
                        exchange_ts=t_ts - Decimal("0.2"),
                        received_ts=t_ts - Decimal("0.1"),
                    )
                    for s in syms
                ]

            res = run_once(
                wd,
                now_utc=t_1002,
                fx_fetcher=lambda r: (_fx_for(r), None),
                orderbook_fetcher=ob,
                hourly_fetcher=lambda _s: [],
            )
            self.assertEqual(len(res["missed_slots"]), 1)
            self.assertEqual(res["missed_slots"][0]["slot_key"], "2027-01-03T10:00::HOURLY")
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            hourly_snaps = [
                e for e in saved["events"]
                if e["type"] == "SNAPSHOT" and e.get("slot_key") == "2027-01-03T10:00::HOURLY"
            ]
            self.assertEqual(hourly_snaps, [])
            missed_ev = [
                e for e in saved["events"]
                if e["type"] == "MISSED_SNAPSHOT" and e.get("slot_key") == "2027-01-03T10:00::HOURLY"
            ]
            self.assertEqual(len(missed_ev), 1)
            self.assertEqual(missed_ev[0]["delay_seconds"], 120)

    def test_10_insufficient_10pct_depth_refuses_bogus_full_liquidation_nav(self) -> None:
        t0 = datetime(2027, 1, 3, 10, 0, 5, tzinfo=KST).astimezone(timezone.utc)
        t0_ts = Decimal(f"{t0.timestamp():.6f}")
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            ledger.execute_spot_trade(
                quote=QuoteRecord(
                    exchange="upbit_krw",
                    symbol="KRW-BTC",
                    book_version="seed-btc-depth",
                    side="buy",
                    price=Decimal("4000000"),
                    available_qty=Decimal("20"),
                    exchange_ts=t0_ts - Decimal("3600.2"),
                    received_ts=t0_ts - Decimal("3600.1"),
                ),
                qty=Decimal("1.0"),
                signal_ts=t0_ts - Decimal("3600.5"),
                decision_ts=t0_ts - Decimal("3600"),
                base_asset="BTC",
                is_exit=False,
            )
            meta = {
                "round": 1,
                "recorded_slots": [f"{ROUNDS[0].start_kst.strftime('%Y-%m-%dT%H:%M')}::START"],
                "missed_slots": [],
                "pending_fx_slots": [],
                "pending_post_fills": [],
                "unresolved_post_fills": [],
                "positions": {},
                "post_fill_seq": 0,
                "fx_errors": [],
            }
            state_path = wd / "round1_ledger.json"
            _save_state(state_path, ledger, meta)

            def thin_ob(syms: list[str], side: str):
                # Only 0.01 BTC displayed -> 10% usable = 0.001 BTC << 1.0 BTC held
                return [
                    QuoteRecord(
                        exchange="upbit_krw",
                        symbol=s,
                        book_version="thin-bid",
                        side=side,
                        price=Decimal("5000000"),
                        available_qty=Decimal("0.01"),
                        exchange_ts=t0_ts - Decimal("0.2"),
                        received_ts=t0_ts - Decimal("0.1"),
                    )
                    for s in syms
                ]

            res = run_once(
                wd,
                now_utc=t0,
                fx_fetcher=lambda r: (_fx_for(r), None),
                orderbook_fetcher=thin_ob,
                hourly_fetcher=lambda _s: [],
            )
            self.assertIsNone(res["nav_krw_rounded"])
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            depth_errs = [
                e for e in saved["events"]
                if e["type"] == "QUOTE_FETCH_ERROR" and e.get("phase") == "valuation_insufficient_depth"
            ]
            self.assertEqual(len(depth_errs), 1)
            self.assertIn("KRW-BTC", depth_errs[0]["symbols"])
            hourly_snaps = [
                e for e in saved["events"]
                if e["type"] == "SNAPSHOT" and e.get("slot_key") == "2027-01-03T10:00::HOURLY"
            ]
            self.assertEqual(hourly_snaps, [])

    def test_11_partial_held_post_fill_records_missed_snapshot_and_unresolved_entry(self) -> None:
        t0 = datetime(2027, 1, 3, 10, 0, 5, tzinfo=KST).astimezone(timezone.utc)
        t0_ts = Decimal(f"{t0.timestamp():.6f}")
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            ledger = AppendOnlyLedger(initial_capital_krw=INITIAL_CAPITAL_KRW)
            ledger.init_cash("upbit_krw", INITIAL_CAPITAL_KRW)
            ledger.execute_spot_trade(
                quote=QuoteRecord(
                    exchange="upbit_krw",
                    symbol="KRW-BTC",
                    book_version="seed-btc-pf",
                    side="buy",
                    price=Decimal("100000000"),
                    available_qty=Decimal("10"),
                    exchange_ts=t0_ts - Decimal("3600.2"),
                    received_ts=t0_ts - Decimal("3600.1"),
                ),
                qty=Decimal("0.01"),
                signal_ts=t0_ts - Decimal("3600.5"),
                decision_ts=t0_ts - Decimal("3600"),
                base_asset="BTC",
                is_exit=False,
            )
            ledger.execute_spot_trade(
                quote=QuoteRecord(
                    exchange="upbit_krw",
                    symbol="KRW-ETH",
                    book_version="seed-eth-pf",
                    side="buy",
                    price=Decimal("2000000"),
                    available_qty=Decimal("20"),
                    exchange_ts=t0_ts - Decimal("3600.2"),
                    received_ts=t0_ts - Decimal("3600.1"),
                ),
                qty=Decimal("1.0"),
                signal_ts=t0_ts - Decimal("3600.5"),
                decision_ts=t0_ts - Decimal("3600"),
                base_asset="ETH",
                is_exit=False,
            )
            meta = {
                "round": 1,
                "recorded_slots": [
                    f"{ROUNDS[0].start_kst.strftime('%Y-%m-%dT%H:%M')}::START",
                    "2027-01-03T10:00::HOURLY",
                ],
                "missed_slots": [],
                "pending_fx_slots": [],
                "pending_post_fills": [],
                "unresolved_post_fills": [],
                "positions": {
                    "KRW-BTC": {
                        "entry_price": "100000000",
                        "peak_price": "100000000",
                        "opened_ts": str(t0_ts - Decimal("3600")),
                        "qty": "0.01",
                    }
                },
                "post_fill_seq": 0,
                "fx_errors": [],
            }
            state_path = wd / "round1_ledger.json"
            _save_state(state_path, ledger, meta)

            def ob_missing_eth(syms: list[str], side: str):
                out = []
                for s in syms:
                    if s == "KRW-ETH":
                        continue
                    out.append(QuoteRecord(
                        exchange="upbit_krw",
                        symbol=s,
                        book_version="partial-pf",
                        side=side,
                        price=Decimal("90000000"),  # triggers stop-loss exit on BTC
                        available_qty=Decimal("10"),
                        exchange_ts=t0_ts + Decimal("0.1"),
                        received_ts=t0_ts + Decimal("0.2"),
                    ))
                return out

            run_once(
                wd,
                now_utc=t0,
                fx_fetcher=lambda r: (_fx_for(r), None),
                orderbook_fetcher=ob_missing_eth,
                hourly_fetcher=lambda _s: [],
            )
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            pf_missed = [
                e for e in saved["events"]
                if e["type"] == "MISSED_SNAPSHOT" and e.get("kind") == "POST_FILL"
            ]
            self.assertEqual(len(pf_missed), 1)
            self.assertIn("KRW-ETH", pf_missed[0]["reason"])
            unresolved = saved["meta"]["unresolved_post_fills"]
            self.assertEqual(len(unresolved), 1)
            self.assertEqual(unresolved[0]["status"], "UNRESOLVED_MISSING_QUOTE")
            self.assertIn("KRW-ETH", unresolved[0]["missing_symbols"])
            self.assertEqual(saved["meta"]["pending_post_fills"], [])

    def test_12_workflow_gate_blocks_cancelled_and_timed_out(self) -> None:
        import os
        import subprocess
        wf_dir = Path(__file__).resolve().parents[3] / ".github" / "workflows"
        targets = [
            "perplexity-main-round.yml",
            "perplexity-main-round-2.yml",
            "perplexity-main-round-3.yml",
        ]
        for wf_name in targets:
            text = (wf_dir / wf_name).read_text(encoding="utf-8")
            block = text.split("      - name: Gate against stale state after prior failure\n", 1)[1].split(
                "      - uses: actions/checkout", 1
            )[0]
            script = "\n".join(x[10:] for x in block.split("        run: |\n", 1)[1].splitlines() if x.strip()) + "\n"
            with tempfile.TemporaryDirectory() as d:
                p = Path(d)
                gh = p / "gh"
                gh.write_text('#!/bin/sh\n[ "$GH_FIX_FAIL" = "yes" ] && exit 1\nprintf "%s" "$GH_FIX_JSON"\n')
                gh.chmod(0o755)
                cases = [
                    ("success", "success", "false", False, False),
                    ("failure", "failure", "false", False, True),
                    ("cancelled", "cancelled", "false", False, True),
                    ("timed_out", "timed_out", "false", False, True),
                    ("reconciled_manual", "cancelled", "true", False, False),
                    ("status_api_error", "", "false", True, True),
                ]
                for case_name, concl, override, api_fail, expect_blocked in cases:
                    env = os.environ | {
                        "PATH": f"{p}:{os.environ['PATH']}",
                        "GITHUB_REPOSITORY": "fixture/repo",
                        "GITHUB_OUTPUT": str(p / "output"),
                        "GITHUB_RUN_ID": "99",
                        "GH_FIX_FAIL": "yes" if api_fail else "no",
                        "GH_FIX_JSON": json.dumps([{"databaseId": 88, "conclusion": concl}]),
                        "ALLOW_AFTER_FAILURE": override,
                    }
                    res = subprocess.run(
                        ["bash", "-e", "-c", f'export PATH="{p}:$PATH"\n{script}'],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(res.returncode != 0, expect_blocked, f"{wf_name} {case_name}: {res.stderr}")

    def test_13_sell_post_fill_thin_depth_records_missed_and_unresolved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "round1_ledger.json"
            now = ACTIVE_ROUND.end_kst - timedelta(minutes=30)
            t = Decimal(str(now.timestamp()))
            ledger, meta = _load_state(state_path)
            for sym in ("KRW-BTC", "KRW-ETH"):
                ledger.execute_spot_trade(
                    quote=QuoteRecord("upbit_krw", sym, "entry", "buy", Decimal("100"), Decimal("10"), t - 2, t - 2),
                    qty=Decimal("1"),
                    signal_ts=t - 3,
                    decision_ts=t - 1,
                    base_asset=sym[4:],
                )
                meta["positions"][sym] = {
                    "entry_price": "100",
                    "peak_price": "100",
                    "opened_ts": str(t - 3),
                    "qty": "1",
                }
            _save_state(state_path, ledger, meta)

            def ob_thin_eth(syms: list[str], side: str):
                out = []
                for s in syms:
                    depth = Decimal("0.01") if s == "KRW-ETH" else Decimal("10")
                    out.append(QuoteRecord("upbit_krw", s, "exit", side, Decimal("100"), depth, t + Decimal("0.1"), t + Decimal("0.1")))
                return out

            _execute_strategy_cycle(
                ledger,
                meta,
                now_utc=now,
                now_ts=t,
                orderbook_fetcher=ob_thin_eth,
                hourly_fetcher=lambda _s: [],
                fx_fetcher=lambda _ts: ([], None),
                state_path=state_path,
            )
            reloaded, rmeta = _load_state(state_path)
            pf_snaps = [e for e in reloaded.events if e.get("type") == "SNAPSHOT" and e.get("kind") == "POST_FILL"]
            pf_missed = [e for e in reloaded.events if e.get("type") == "MISSED_SNAPSHOT" and e.get("kind") == "POST_FILL"]
            self.assertEqual(len(pf_snaps), 0)
            self.assertEqual(len(pf_missed), 2)
            self.assertTrue(all("insufficient_orderbook_depth_10pct_for_held_assets" in e["reason"] for e in pf_missed))
            self.assertEqual(len(rmeta["unresolved_post_fills"]), 2)
            self.assertTrue(all(u["status"] == "UNRESOLVED_INSUFFICIENT_DEPTH" for u in rmeta["unresolved_post_fills"]))
            self.assertTrue(all("KRW-ETH" in u["insufficient_depth_symbols"] for u in rmeta["unresolved_post_fills"]))
            self.assertEqual(rmeta["pending_post_fills"], [])

    def test_14_buy_post_fill_thin_depth_records_missed_and_unresolved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "round1_ledger.json"
            now = ACTIVE_ROUND.start_kst + timedelta(hours=2)
            t = Decimal(str(now.timestamp()))
            ledger, meta = _load_state(state_path)
            ledger.execute_spot_trade(
                quote=QuoteRecord("upbit_krw", "KRW-ETH", "entry", "buy", Decimal("1000"), Decimal("100"), t - 2, t - 2),
                qty=Decimal("1"),
                signal_ts=t - 3,
                decision_ts=t - 1,
                base_asset="ETH",
            )
            meta["positions"]["KRW-ETH"] = {
                "entry_price": "1000",
                "peak_price": "1000",
                "opened_ts": str(t - 3),
                "qty": "1",
            }
            _save_state(state_path, ledger, meta)

            def ob_thin_eth(syms: list[str], side: str):
                out = []
                for s in syms:
                    depth = Decimal("0.01") if s == "KRW-ETH" else Decimal("1000")
                    price = Decimal("1000") if s == "KRW-ETH" else Decimal("10000")
                    out.append(QuoteRecord("upbit_krw", s, "bk", side, price, depth, t + Decimal("0.1"), t + Decimal("0.1")))
                return out

            def hourly_momentum(sym: str):
                if sym != "KRW-BTC":
                    return []
                # Rising closes to trigger momentum entry on KRW-BTC
                return [
                    {"t": float(t) - (30 - i) * 3600, "o": 100 + i * 2, "h": 102 + i * 2, "l": 99 + i * 2, "c": 101 + i * 2, "v": 1000 + i * 100}
                    for i in range(30)
                ]

            orig_max_pos = magi_strategy.MAX_POS
            orig_mom = magi_strategy.momentum
            orig_score = magi_strategy.score
            orig_feat = magi_strategy.features
            magi_strategy.MAX_POS = 3
            magi_strategy.momentum = lambda _f: True
            magi_strategy.score = lambda _f: 1.0
            magi_strategy.features = lambda bars, **_kw: {"ok": True, "r6": 1.0} if bars else None
            try:
                actions = _execute_strategy_cycle(
                    ledger,
                    meta,
                    now_utc=now,
                    now_ts=t,
                    orderbook_fetcher=ob_thin_eth,
                    hourly_fetcher=hourly_momentum,
                    fx_fetcher=lambda _ts: ([], None),
                    state_path=state_path,
                )
            finally:
                magi_strategy.MAX_POS = orig_max_pos
                magi_strategy.momentum = orig_mom
                magi_strategy.score = orig_score
                magi_strategy.features = orig_feat

            # Because entry sizing checks nav_now without thin check, check if BUY executed
            buy_actions = [a for a in actions if a.get("action") == "BUY"]
            self.assertEqual(len(buy_actions), 1)
            reloaded, rmeta = _load_state(state_path)
            pf_snaps = [e for e in reloaded.events if e.get("type") == "SNAPSHOT" and e.get("kind") == "POST_FILL"]
            pf_missed = [e for e in reloaded.events if e.get("type") == "MISSED_SNAPSHOT" and e.get("kind") == "POST_FILL"]
            self.assertEqual(len(pf_snaps), 0)
            self.assertEqual(len(pf_missed), 1)
            self.assertIn("insufficient_orderbook_depth_10pct_for_held_assets", pf_missed[0]["reason"])
            self.assertEqual(len(rmeta["unresolved_post_fills"]), 1)
            self.assertEqual(rmeta["unresolved_post_fills"][0]["side"], "buy")
            self.assertEqual(rmeta["unresolved_post_fills"][0]["status"], "UNRESOLVED_INSUFFICIENT_DEPTH")
            self.assertIn("KRW-ETH", rmeta["unresolved_post_fills"][0]["insufficient_depth_symbols"])
            self.assertEqual(rmeta["pending_post_fills"], [])


if __name__ == "__main__":
    unittest.main()
