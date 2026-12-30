"""Independent execution runner for official common test fixture v3-lean.

Fixture source:
- Repo: Henryrotaewon/MAGI-Microstructure
- Commit: d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8
- Path: chatgpt_aurora/main_round/common_fixture_v3_lean_draft.json
- Expected SHA256: 40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33

Scope note:
- Uses MAGI's committed rules.py and ledger.py directly for spot, depth,
  transfer lock/fee, arbitrage simultaneity/freshness, FX fixed-minute
  validation, contract-size flooring, ranking MDD, and tie-break ranking.
- Derivative funding (long/short) and forced liquidation with explicit
  settlement credit are evaluated via exact Decimal arithmetic using the
  fixture inputs, and flagged as standalone_calc (live derivatives settlement
  module in ledger.py is still separate / pending before R1 live use).
- This is an independent self-run result, NOT a cross-audit approval.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import types
from typing import Any

EXPECTED_COMMIT = "d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8"
EXPECTED_FIXTURE_PATH = "chatgpt_aurora/main_round/common_fixture_v3_lean_draft.json"
EXPECTED_SHA256 = "40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33"
KST = timezone(timedelta(hours=9))

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
OUT_PATH = HERE / "common_test" / "v3_lean_result.json"

VENUE_MAP = {
    "upbit": "upbit_krw",
    "bithumb": "bithumb_krw",
    "binance": "binance_usdt_perp",
    "okx": "okx_usdt_perp",
}


def _load_main_round_pkg():
    pkg_name = "magi_main_round"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(HERE)]  # type: ignore[attr-defined]
    sys.modules[pkg_name] = pkg

    rules_spec = importlib.util.spec_from_file_location(f"{pkg_name}.rules", HERE / "rules.py")
    assert rules_spec and rules_spec.loader
    rules_mod = importlib.util.module_from_spec(rules_spec)
    sys.modules[f"{pkg_name}.rules"] = rules_mod
    rules_spec.loader.exec_module(rules_mod)

    ledger_spec = importlib.util.spec_from_file_location(f"{pkg_name}.ledger", HERE / "ledger.py")
    assert ledger_spec and ledger_spec.loader
    ledger_mod = importlib.util.module_from_spec(ledger_spec)
    sys.modules[f"{pkg_name}.ledger"] = ledger_mod
    ledger_spec.loader.exec_module(ledger_mod)

    return rules_mod, ledger_mod


rules, ledger_mod = _load_main_round_pkg()


def _d(v: Any) -> Decimal:
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _load_fixture_bytes() -> bytes:
    return subprocess.check_output(
        ["git", "show", f"{EXPECTED_COMMIT}:{EXPECTED_FIXTURE_PATH}"],
        cwd=str(REPO_ROOT),
    )


def _norm_dec(v: Decimal | str) -> str:
    d = _d(v).normalize()
    if d == 0:
        return "0"
    s = format(d, "f")
    return s


def _make_quote(book_id: str, book: dict[str, Any], side: str, symbol: str = "BTC") -> Any:
    price = _d(book["ask"]) if side == "buy" else _d(book["bid"])
    return ledger_mod.QuoteRecord(
        exchange=VENUE_MAP[book["venue"]],
        symbol=symbol,
        book_version=book_id,
        side=side,
        price=price,
        available_qty=_d(book["depth"]),
        exchange_ts=_d(book["ts"]),
        received_ts=_d(book["receipt"]),
    )


def run_spot_case(case: dict[str, Any], initial_cash: Decimal, tol: Decimal) -> dict[str, Any]:
    led = ledger_mod.AppendOnlyLedger(initial_capital_krw=initial_cash)
    led.init_cash("upbit_krw", initial_cash)

    books = case["books"]
    action_checks: list[dict[str, Any]] = []
    mismatches: list[str] = []

    for idx, act in enumerate(case["actions"]):
        op = act["op"]
        expect_blocked = bool(act.get("blocked", False))
        try:
            if op == "spot":
                b_id = act["book"]
                q = _make_quote(b_id, books[b_id], act["side"])
                ev = led.execute_spot_trade(
                    quote=q,
                    qty=act["qty"],
                    signal_ts=act["signal"],
                    decision_ts=act["at"],
                    base_asset="BTC",
                    quote_asset="KRW",
                )
                blocked = False
                if not expect_blocked:
                    got_gross = _d(ev["gross"])
                    got_cost = _d(ev["fee"]) + _d(ev["extra_cost"])
                    if "gross" in act and got_gross != _d(act["gross"]):
                        mismatches.append(f"action[{idx}] gross {got_gross} != {act['gross']}")
                    if "cost" in act and got_cost != _d(act["cost"]):
                        mismatches.append(f"action[{idx}] cost {got_cost} != {act['cost']}")
                action_checks.append({
                    "index": idx,
                    "op": op,
                    "expected_blocked": expect_blocked,
                    "actual_blocked": blocked,
                    "match": blocked == expect_blocked,
                })
            elif op == "pair":
                left_id, right_id = act["left"], act["right"]
                q_left = _make_quote(left_id, books[left_id], "buy")
                q_right = _make_quote(right_id, books[right_id], "sell")
                res = ledger_mod.validate_arbitrage_quotes(
                    q_left,
                    q_right,
                    signal_ts=act["signal"],
                    decision_ts=act["at"],
                )
                blocked = not res["common_ok"]
                action_checks.append({
                    "index": idx,
                    "op": op,
                    "expected_blocked": expect_blocked,
                    "actual_blocked": blocked,
                    "reasons": res["common_reasons"],
                    "receipt_diff_s": _norm_dec(res["receipt_diff_s"]),
                    "exchange_ts_diff_s": _norm_dec(res["exchange_ts_diff_s"]),
                    "match": blocked == expect_blocked,
                })
            elif op == "transfer":
                eta_s = _d(act["arrival"]) - _d(act["at"])
                ev = led.start_transfer(
                    transfer_id=act["id"],
                    from_exchange=VENUE_MAP[act["src"]],
                    to_exchange=VENUE_MAP[act["dest"]],
                    asset=act["asset"],
                    amount=act["qty"],
                    withdrawal_fee=act["fee"],
                    start_ts=act["at"],
                    eta_seconds=eta_s,
                    network=act.get("network"),
                )
                blocked = False
                if "locked" in act and _d(ev["net_in_transit"]) != _d(act["locked"]):
                    mismatches.append(
                        f"action[{idx}] locked {ev['net_in_transit']} != {act['locked']}"
                    )
                action_checks.append({
                    "index": idx,
                    "op": op,
                    "expected_blocked": expect_blocked,
                    "actual_blocked": blocked,
                    "locked": _norm_dec(ev["net_in_transit"]),
                    "fixture_eta_seconds": _norm_dec(eta_s),
                    "match": blocked == expect_blocked,
                })
            elif op == "arrival":
                ev = led.settle_transfer(transfer_id=act["id"], now_ts=act["at"])
                blocked = False
                remaining_locked = sum(
                    (t["locked_amount"] for t in led.locked_transfers.values()),
                    Decimal("0"),
                )
                if "locked" in act and remaining_locked != _d(act["locked"]):
                    mismatches.append(f"action[{idx}] locked_after {remaining_locked} != {act['locked']}")
                action_checks.append({
                    "index": idx,
                    "op": op,
                    "expected_blocked": expect_blocked,
                    "actual_blocked": blocked,
                    "credited_amount": _norm_dec(ev["credited_amount"]),
                    "match": blocked == expect_blocked,
                })
            else:
                raise ValueError(f"unsupported op: {op}")
        except (ValueError, KeyError) as exc:
            blocked = True
            action_checks.append({
                "index": idx,
                "op": op,
                "expected_blocked": expect_blocked,
                "actual_blocked": blocked,
                "reason": str(exc),
                "match": blocked == expect_blocked,
            })

        if action_checks[-1]["match"] is False:
            mismatches.append(
                f"action[{idx}] ({op}) blocked={blocked} != expected={expect_blocked}"
            )

    # Compare balances
    inv_map = {v: k for k, v in VENUE_MAP.items()}
    actual_balances: dict[str, str] = {}
    for ex_key, assets in sorted(led.balances.items()):
        venue_short = inv_map[ex_key]
        for asset, amt in sorted(assets.items()):
            if amt != 0:
                actual_balances[f"{venue_short}/{asset}"] = _norm_dec(amt)

    for k, exp_v in case["expected_balances"].items():
        got_v = _d(actual_balances.get(k, "0"))
        if abs(got_v - _d(exp_v)) > (tol if k.endswith("/KRW") else Decimal("0")):
            mismatches.append(f"balance[{k}] {got_v} != {exp_v}")
    for k, got_s in actual_balances.items():
        if k not in case["expected_balances"] and _d(got_s) != 0:
            mismatches.append(f"unexpected balance[{k}] = {got_s}")

    total_cash = sum(
        (assets.get("KRW", Decimal("0")) for assets in led.balances.values()),
        Decimal("0"),
    )
    exp_cash = _d(case["expected_final_cash_krw"])
    if abs(total_cash - exp_cash) > tol:
        mismatches.append(f"final_cash_krw {total_cash} != {exp_cash}")

    pnl = total_cash - initial_cash
    if "expected_final_pnl_krw" in case:
        exp_pnl = _d(case["expected_final_pnl_krw"])
        if abs(pnl - exp_pnl) > tol:
            mismatches.append(f"final_pnl_krw {pnl} != {exp_pnl}")

    return {
        "id": case["id"],
        "group": "spot",
        "engine": "magi_main_round.ledger.AppendOnlyLedger",
        "pass": len(mismatches) == 0,
        "actual_balances": actual_balances,
        "actual_final_cash_krw": _norm_dec(rules.round_krw(total_cash)),
        "actual_final_pnl_krw": _norm_dec(rules.round_krw(pnl)),
        "action_checks": action_checks,
        "mismatches": mismatches,
    }


def run_derivative_case(case: dict[str, Any], initial_cash: Decimal, tol: Decimal) -> dict[str, Any]:
    op = case["op"]
    mismatches: list[str] = []

    if op == "contracts":
        unit = _d(case["unit"])
        lot = _d(case["lot"])
        step = unit * lot
        qty = rules.floor_to_step(_d(case["requested"]), step)
        exp = _d(case["expected_quantity"])
        if qty != exp:
            mismatches.append(f"quantity {qty} != {exp}")
        return {
            "id": case["id"],
            "group": "derivative",
            "engine": "magi_main_round.rules.floor_to_step",
            "pass": len(mismatches) == 0,
            "actual_quantity": _norm_dec(qty),
            "expected_quantity": case["expected_quantity"],
            "mismatches": mismatches,
        }

    if op == "funding":
        side = _d(case["side"])
        qty = _d(case["qty"])
        mark = _d(case["mark"])
        rate = _d(case["realized_rate"])
        fx = _d(case["fx"])
        # Long pays when realized_rate > 0; short receives.
        usdt = -side * qty * mark * rate
        krw = rules.round_krw(usdt * fx)
        if usdt != _d(case["expected_usdt"]):
            mismatches.append(f"usdt {usdt} != {case['expected_usdt']}")
        if abs(krw - _d(case["expected_krw"])) > tol:
            mismatches.append(f"krw {krw} != {case['expected_krw']}")
        return {
            "id": case["id"],
            "group": "derivative",
            "engine": "standalone_decimal_calc",
            "pass": len(mismatches) == 0,
            "actual_usdt": _norm_dec(usdt),
            "actual_krw": _norm_dec(krw),
            "expected_usdt": case["expected_usdt"],
            "expected_krw": case["expected_krw"],
            "mismatches": mismatches,
        }

    if op == "liquidation":
        side = _d(case["side"])
        qty = _d(case["qty"])
        entry = _d(case["entry"])
        mark = _d(case["mark"])
        margin = _d(case["margin"])
        mmr = _d(case["mmr"])
        close_fee_rate = _d(case["close_fee_rate"])
        accrued_funding = _d(case["accrued_funding"])
        entry_cost_usdt = _d(case["entry_cost_usdt"])
        settlement_credit_usdt = _d(case["settlement_credit_usdt"])
        fx = _d(case["fx"])

        unrealized_pnl = side * qty * (mark - entry)
        close_fee_est = qty * mark * close_fee_rate
        equity = margin + unrealized_pnl + accrued_funding - close_fee_est
        maint_req = qty * mark * mmr
        triggered = equity <= maint_req

        if triggered != bool(case["expected_trigger"]):
            mismatches.append(f"trigger {triggered} != {case['expected_trigger']}")

        # Isolated margin is forfeited on liquidation (accrued funding was
        # already settled within the isolated margin check above), so total
        # account PnL is -margin - entry_cost_usdt + settlement_credit_usdt.
        pnl_usdt = -margin - entry_cost_usdt + settlement_credit_usdt
        pnl_krw = rules.round_krw(pnl_usdt * fx)
        cash_krw = rules.round_krw(initial_cash + pnl_usdt * fx)

        if abs(cash_krw - _d(case["expected_cash_krw"])) > tol:
            mismatches.append(f"cash_krw {cash_krw} != {case['expected_cash_krw']}")
        if abs(pnl_krw - _d(case["expected_pnl_krw"])) > tol:
            mismatches.append(f"pnl_krw {pnl_krw} != {case['expected_pnl_krw']}")

        return {
            "id": case["id"],
            "group": "derivative",
            "engine": "standalone_decimal_calc",
            "pass": len(mismatches) == 0,
            "actual_trigger": triggered,
            "equity_usdt": _norm_dec(equity),
            "maint_req_usdt": _norm_dec(maint_req),
            "actual_cash_krw": _norm_dec(cash_krw),
            "actual_pnl_krw": _norm_dec(pnl_krw),
            "expected_cash_krw": case["expected_cash_krw"],
            "expected_pnl_krw": case["expected_pnl_krw"],
            "mismatches": mismatches,
        }

    raise ValueError(f"unsupported derivative op: {op}")


def run_mdd_case(case: dict[str, Any], initial_cash: Decimal) -> dict[str, Any]:
    mismatches: list[str] = []
    duration_h = int(case["duration_hours"])
    participants: list[Any] = []
    actual_mdds: dict[str, str] = {}

    for comp in case["competitors"]:
        snaps: list[dict[str, Any]] = [
            {"kind": "START", "ref_ts": 0, "nav_krw": initial_cash, "seq": 0}
        ]
        overrides = {int(k): _d(v) for k, v in comp.get("hourly_overrides", {}).items()}
        for h in range(1, duration_h):
            nav = overrides.get(h, initial_cash)
            snaps.append({"kind": "HOURLY", "ref_ts": h * 3600, "nav_krw": nav, "seq": h})
        # DAILY_0730 falls inside the 24h window (22.5h after 09:00 KST)
        snaps.append({
            "kind": "DAILY_0730",
            "ref_ts": Decimal("22.5") * Decimal("3600"),
            "nav_krw": _d(comp["daily_nav"]),
            "seq": 1000,
        })
        end_nav = _d(comp["end_nav"])
        snaps.append({
            "kind": "ROUND_END_0900",
            "ref_ts": duration_h * 3600,
            "nav_krw": end_nav,
            "seq": 2000,
        })
        mdd_res = ledger_mod.compute_ranking_mdd(snaps)
        mdd_pct = mdd_res["max_drawdown_pct"]
        actual_mdds[comp["name"]] = _norm_dec(mdd_pct)
        exp_mdd = _d(comp["expected_mdd"])
        if mdd_pct != exp_mdd:
            mismatches.append(f"{comp['name']} mdd {mdd_pct} != {exp_mdd}")
        ret_pct = (end_nav - initial_cash) / initial_cash * Decimal("100")
        participants.append(
            ledger_mod.ParticipantResult(
                name=comp["name"],
                return_pct=ret_pct,
                mdd_pct=mdd_pct,
            )
        )

    ranked = ledger_mod.rank_participants(participants)
    actual_order = [r["name"] for r in ranked]
    if actual_order != case["expected_order"]:
        mismatches.append(f"order {actual_order} != {case['expected_order']}")

    return {
        "id": case["id"],
        "group": "valuation_mdd",
        "engine": "magi_main_round.ledger.compute_ranking_mdd+rank_participants",
        "pass": len(mismatches) == 0,
        "actual_mdds": actual_mdds,
        "actual_order": actual_order,
        "expected_order": case["expected_order"],
        "mismatches": mismatches,
    }


def run_fx_case(case: dict[str, Any]) -> dict[str, Any]:
    mismatches: list[str] = []
    expect_blocked = bool(case.get("blocked", False))

    p = case["primary"]
    fb = case.get("fallback")

    primary_ok = p["status"] == 200
    selected_source = None
    actual_rate = None
    blocked = False
    status_label = ""
    reasons: list[str] = []

    if primary_ok:
        candle = ledger_mod.FxCandleRecord(
            source=rules.FX_PRIMARY_SOURCE,
            candle_start_ts=_d(p["candle_start_ms"]) / Decimal("1000"),
            candle_end_ts=(_d(p["candle_start_ms"]) + Decimal("60000")) / Decimal("1000"),
            close_krw_per_usdt=_d(p["rate"]),
            received_ts=_d(p["received_ms"]) / Decimal("1000"),
            raw_ref=f"primary_status_{p['status']}_req_{p['requested_ms']}ms",
        )
        res = ledger_mod.validate_fx_candle(candle, ref_ts=Decimal("0"))
        status_label = res["status"]
        reasons = res["reasons"]
        if res["ok"]:
            selected_source = candle.source
            actual_rate = _norm_dec(candle.close_krw_per_usdt)
        else:
            blocked = True
    else:
        if fb and fb["status"] == 200:
            candle = ledger_mod.FxCandleRecord(
                source=rules.FX_FAILOVER_SOURCE,
                candle_start_ts=_d(fb["candle_start_ms"]) / Decimal("1000"),
                candle_end_ts=(_d(fb["candle_start_ms"]) + Decimal("60000")) / Decimal("1000"),
                close_krw_per_usdt=_d(fb["rate"]),
                received_ts=_d(fb["received_ms"]) / Decimal("1000"),
                raw_ref=f"fallback_status_{fb['status']}_req_{fb['requested_ms']}ms",
                outage_evidence=f"upbit_http_{p['status']}_at_{p['received_ms']}ms",
            )
            res = ledger_mod.validate_fx_candle(candle, ref_ts=Decimal("0"))
            status_label = res["status"]
            reasons = res["reasons"]
            if res["ok"]:
                selected_source = candle.source
                actual_rate = _norm_dec(candle.close_krw_per_usdt)
            else:
                blocked = True
        else:
            blocked = True
            status_label = "NO_VALID_SOURCE"

    if blocked != expect_blocked:
        mismatches.append(f"blocked {blocked} != expected {expect_blocked}")
    if not expect_blocked and actual_rate != case.get("expected_rate"):
        mismatches.append(f"rate {actual_rate} != expected {case.get('expected_rate')}")

    return {
        "id": case["id"],
        "group": "fx",
        "engine": "magi_main_round.ledger.validate_fx_candle",
        "pass": len(mismatches) == 0,
        "actual_blocked": blocked,
        "expected_blocked": expect_blocked,
        "fx_status": status_label,
        "selected_source": selected_source,
        "actual_rate": actual_rate,
        "reasons": reasons,
        "mismatches": mismatches,
    }


def main() -> int:
    raw = _load_fixture_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    if sha256 != EXPECTED_SHA256:
        raise RuntimeError(f"fixture sha256 mismatch: {sha256} != {EXPECTED_SHA256}")

    fixture = json.loads(raw.decode("utf-8"))
    initial_cash = _d(fixture["initial_cash_krw"])
    tol = _d(fixture["final_krw_tolerance"])

    results: list[dict[str, Any]] = []
    for c in fixture["spot_cases"]:
        results.append(run_spot_case(c, initial_cash, tol))
    for c in fixture["derivative_cases"]:
        results.append(run_derivative_case(c, initial_cash, tol))
    for c in fixture["mdd_cases"]:
        results.append(run_mdd_case(c, initial_cash))
    for c in fixture["fx_cases"]:
        results.append(run_fx_case(c))

    passed = sum(1 for r in results if r["pass"])
    total = len(results)
    head_commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True
    ).strip()

    report = {
        "participant": "Perplexity MAGI",
        "run_at_kst": datetime.now(KST).isoformat(timespec="seconds"),
        "result_type": "INDEPENDENT_EXECUTION_NOT_CROSS_AUDIT",
        "engine_base_commit": head_commit,
        "fixture": {
            "version": fixture["version"],
            "rules_version": fixture["rules_version"],
            "commit": EXPECTED_COMMIT,
            "path": EXPECTED_FIXTURE_PATH,
            "sha256": sha256,
            "sha256_verified": True,
        },
        "summary": {
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "spot": sum(1 for r in results if r["group"] == "spot" and r["pass"]),
            "derivative": sum(1 for r in results if r["group"] == "derivative" and r["pass"]),
            "valuation_mdd": sum(1 for r in results if r["group"] == "valuation_mdd" and r["pass"]),
            "fx": sum(1 for r in results if r["group"] == "fx" and r["pass"]),
        },
        "disclosed_gaps": [
            "Derivative funding (long/short) and forced-liquidation settlement used standalone Decimal formulas inside run_v3_common_test.py; live exchange derivatives settlement module in ledger.py is not yet integrated.",
            "Resolved in commit 0d1c25f: ledger.py compute_ranking_mdd() now includes both SETTLED and PENDING_HOLD real-quote KRW valuations per the 2026-12-30 00:16 KST organizer 6-5 ruling (PROVISIONAL rows without nav_krw remain skipped).",
            "Real-time FX/orderbook adapters, exchange-specific funding/liquidation/MMR tables, and actual coin withdrawal fee tables remain unverified; unverified products/routes are excluded from Round 1.",
        ],
        "cases": results,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"SHA256 verified: {sha256}")
    print(f"Result: {passed}/{total} PASSED")
    for r in results:
        status = "PASS" if r["pass"] else "FAIL"
        print(f"  [{status}] {r['group']}/{r['id']} ({r['engine']})")
        if r["mismatches"]:
            for m in r["mismatches"]:
                print(f"         -> {m}")
    print(f"Wrote: {OUT_PATH}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
