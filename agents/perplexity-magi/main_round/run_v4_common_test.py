"""Independent verifier for official MAGI common test v4 delta cases (5 bundles).

Reference:
- Commit: 6134ca1a09cdd4ad012cd43dadd35d7d4efb3b63
- Fixture: chatgpt_aurora/main_round/common_fixture_v4_lean.json
- Input SHA256: 17a8c85c8df55d98b25d3c40a5b8d898d693c129137f787ac4f11c32cfc87b90

Existing v3 result (13/13 PASSED, v3_lean_result.json) is left untouched.
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import rules  # noqa: E402

EXPECTED_COMMIT = "6134ca1a09cdd4ad012cd43dadd35d7d4efb3b63"
EXPECTED_SHA256 = "17a8c85c8df55d98b25d3c40a5b8d898d693c129137f787ac4f11c32cfc87b90"


def _d(x: Any) -> Decimal:
    return Decimal(str(x))


def _s(x: Decimal) -> str:
    s = format(x, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _venue_key(venue: str, kind: str, quote: str) -> str:
    if kind == "spot":
        return f"{venue}_krw" if quote.upper() == "KRW" else f"{venue}_spot"
    if kind == "linear_perpetual":
        return f"{venue}_{quote.lower()}_perp"
    return f"{venue}_{kind}"


def check_fee_table(case: dict[str, Any]) -> dict[str, Any]:
    notional = _d(case["notional"])
    extra_rate = _d(case["extra_rate"])
    assert extra_rate == rules.EXTRA_ONE_WAY_COST_RATE

    rows_out: list[dict[str, Any]] = []
    all_ok = True
    for r in case["rows"]:
        key = _venue_key(r["venue"], r["kind"], r["quote"])
        base_rule_rate = rules.TAKER_FEES[key]
        official_rate = _d(r["official_rate"])
        # Rule 3-1: apply official higher rate if present
        applied_rate = max(base_rule_rate, official_rate)
        standard_fee = notional * applied_rate
        extra_fee = notional * extra_rate
        total_fee = standard_fee + extra_fee

        exp_std = _d(r["expected_standard"])
        exp_tot = _d(r["expected_total"])
        ok = (standard_fee == exp_std) and (total_fee == exp_tot)
        all_ok = all_ok and ok
        rows_out.append({
            "venue": r["venue"],
            "kind": r["kind"],
            "quote": r["quote"],
            "rule_key": key,
            "rule_base_rate": _s(base_rule_rate),
            "official_rate": _s(official_rate),
            "applied_rate": _s(applied_rate),
            "standard_fee": _s(standard_fee),
            "extra_fee": _s(extra_fee),
            "total_fee": _s(total_fee),
            "expected_standard": r["expected_standard"],
            "expected_total": r["expected_total"],
            "pass": ok,
        })
    return {"id": case["id"], "pass": all_ok, "rows": rows_out}


def check_transfer_15m_fee(case: dict[str, Any]) -> dict[str, Any]:
    assert _d(case["arrival_seconds"]) - _d(case["depart_seconds"]) == rules.STANDARD_TRANSFER_ETA_SECONDS
    buy_price = _d(case["buy_price_krw"])
    sell_price = _d(case["sell_price_krw"])
    qty = _d(case["qty"])
    depth = _d(case["depth"])
    assert qty <= depth * rules.MAX_ORDERBOOK_LEVEL_USAGE

    buy_gross = buy_price * qty
    src_fee_rate = rules.TAKER_FEES[f"{case['src']}_krw"] + rules.EXTRA_ONE_WAY_COST_RATE
    buy_cost = buy_gross * src_fee_rate
    source_cash = rules.INITIAL_CAPITAL_KRW - buy_gross - buy_cost

    # Unavailable official fee -> 2 USDT fallback converted at asset_usdt_price
    fb = rules.resolve_withdrawal_fee_usdt(case["src"], case["asset"], case["network"], official_fee_usdt=None)
    assert fb["source_kind"] == "fallback" and fb["fee_usdt"] == rules.DEFAULT_WITHDRAWAL_FEE_USDT
    fee_asset = _d(fb["fee_usdt"]) / _d(case["asset_usdt_price"])
    locked = qty - fee_asset

    # Early arrival check (902s < depart 3s + 900s = 903s) -> still locked
    early_locked = _d(case["early_arrival_seconds"]) < (_d(case["depart_seconds"]) + rules.STANDARD_TRANSFER_ETA_SECONDS)
    arrived_ok = _d(case["arrival_seconds"]) >= (_d(case["depart_seconds"]) + rules.STANDARD_TRANSFER_ETA_SECONDS)
    assert early_locked and arrived_ok

    # Sell at destination (bithumb KRW 0.04% + extra 0.05% = 0.09%)
    sell_gross = sell_price * locked
    dest_fee_rate = rules.TAKER_FEES[f"{case['dest']}_krw"] + rules.EXTRA_ONE_WAY_COST_RATE
    sell_cost = sell_gross * dest_fee_rate
    dest_cash = sell_gross - sell_cost
    final_cash = source_cash + dest_cash
    pnl = final_cash - rules.INITIAL_CAPITAL_KRW

    # Official zero fee override check
    off = rules.resolve_withdrawal_fee_usdt(case["src"], case["asset"], case["network"], official_fee_usdt=_d(case["official_zero_fee"]))
    net_if_official_zero = qty - (_d(off["fee_usdt"]) / _d(case["asset_usdt_price"]))

    checks = {
        "fee_asset": fee_asset == _d(case["expected_fee_asset"]),
        "locked": locked == _d(case["expected_locked"]),
        "source_cash": source_cash == _d(case["expected_source_cash"]),
        "sell_gross": sell_gross == _d(case["expected_sell_gross"]),
        "sell_cost": sell_cost == _d(case["expected_sell_cost"]),
        "destination_cash": dest_cash == _d(case["expected_destination_cash"]),
        "final_cash_krw": final_cash == _d(case["expected_final_cash_krw"]),
        "pnl_krw": pnl == _d(case["expected_pnl_krw"]),
        "net_if_official_zero": net_if_official_zero == _d(case["expected_net_if_official_zero"]),
        "fallback_tag_present": fb["note"] == rules.FALLBACK_NOTE,
        "early_still_locked": early_locked,
    }
    return {
        "id": case["id"],
        "pass": all(checks.values()),
        "computed": {
            "fee_asset": _s(fee_asset),
            "locked": _s(locked),
            "source_cash": _s(source_cash),
            "sell_gross": _s(sell_gross),
            "sell_cost": _s(sell_cost),
            "destination_cash": _s(dest_cash),
            "final_cash_krw": _s(final_cash),
            "pnl_krw": _s(pnl),
            "net_if_official_zero": _s(net_if_official_zero),
            "fallback_note": fb["note"],
        },
        "checks": checks,
    }


def check_mmr_official_vs_2_5(case: dict[str, Any]) -> dict[str, Any]:
    entry = _d(case["entry"])
    mark = _d(case["mark"])
    qty = _d(case["qty"])
    margin = _d(case["margin"])
    funding = _d(case["funding"])
    liq_fee_rate = _d(case["liquidation_fee_rate"])
    notional = mark * qty

    fb_res = rules.compute_maintenance_margin_usdt(notional, official_mmr=None)
    off_res = rules.compute_maintenance_margin_usdt(
        notional,
        official_mmr=_d(case["official_mmr"]),
        official_deduction_usdt=_d(case["official_deduction"]),
    )
    fb_mm = _d(fb_res["maintenance_margin_usdt"])
    off_mm = _d(off_res["maintenance_margin_usdt"])
    reserve = notional * liq_fee_rate
    equity = margin + (mark - entry) * qty - funding

    fb_trigger = equity <= (fb_mm + reserve)
    off_trigger = equity <= (off_mm + reserve)

    # Next-day 09:00 KST effective boundary
    pub_dt = datetime.fromisoformat(case["published_at"])
    next_day_0900 = (pub_dt.astimezone(rules.KST) + timedelta(days=1)).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    before_dt = datetime.fromisoformat(case["before_effective"])
    eff_dt = datetime.fromisoformat(case["effective"])
    rate_before = _d(fb_res["mmr"]) if before_dt < next_day_0900 else _d(off_res["mmr"])
    rate_after = _d(fb_res["mmr"]) if eff_dt < next_day_0900 else _d(off_res["mmr"])

    checks = {
        "notional": notional == _d(case["expected_notional"]),
        "fallback_maintenance": fb_mm == _d(case["expected_fallback_maintenance"]),
        "official_maintenance": off_mm == _d(case["expected_official_maintenance"]),
        "reserve": reserve == _d(case["expected_reserve"]),
        "equity": equity == _d(case["expected_equity"]),
        "fallback_trigger": fb_trigger == case["expected_fallback_trigger"],
        "official_trigger": off_trigger == case["expected_official_trigger"],
        "rate_before": rate_before == _d(case["expected_rate_before"]),
        "rate_after": rate_after == _d(case["expected_rate_after"]),
        "effective_boundary_exact": eff_dt == next_day_0900,
    }
    return {
        "id": case["id"],
        "pass": all(checks.values()),
        "computed": {
            "notional": _s(notional),
            "fallback_maintenance": _s(fb_mm),
            "official_maintenance": _s(off_mm),
            "reserve": _s(reserve),
            "equity": _s(equity),
            "fallback_trigger": fb_trigger,
            "official_trigger": off_trigger,
            "rate_before": _s(rate_before),
            "rate_after": _s(rate_after),
        },
        "checks": checks,
    }


def check_fx_final_selection(case: dict[str, Any]) -> dict[str, Any]:
    amt = _d(case["settlement_amount_usdt"])
    scenario_results: list[dict[str, Any]] = []
    all_ok = True

    for sc in case["scenarios"]:
        mode = sc["mode"]
        available: dict[int, Decimal] = {}
        sc_ok = True
        step_results: list[dict[str, Any]] = []

        for st in sc["steps"]:
            recv_s = int(st["receive_s"])
            for off, rt in zip(st["offsets"], st["rates"]):
                available[int(off)] = _d(rt)

            sel_kind: str | None = None
            sel_off: int | None = None
            sel_rate: Decimal | None = None

            if mode == "execution":
                if 0 in available and recv_s <= int(rules.FX_GRACE_SECONDS):
                    sel_kind, sel_off, sel_rate = "original", 0, available[0]
                elif recv_s > int(rules.FX_GRACE_SECONDS):
                    priors = [k for k in available if k < 0]
                    if priors:
                        best = max(priors)
                        sel_kind, sel_off, sel_rate = "prior_upbit", best, available[best]
            else:  # valuation
                if 0 in available:
                    sel_kind, sel_off, sel_rate = "original", 0, available[0]
                else:
                    succs = [k for k in available if 1 <= k <= rules.FX_EVAL_FALLBACK_MAX_CANDLES]
                    if succs:
                        best = min(succs)
                        sel_kind, sel_off, sel_rate = "successor", best, available[best]
                    elif recv_s >= int(rules.FX_EVAL_FALLBACK_TOTAL_WAIT_SECONDS):
                        priors = [k for k in available if k < 0]
                        if priors:
                            best = max(priors)
                            sel_kind, sel_off, sel_rate = "prior_upbit", best, available[best]

            ok = sel_kind == st["expected_selection"]
            if sel_kind is not None:
                ok = (
                    ok
                    and sel_off == st["expected_offset"]
                    and sel_rate == _d(st["expected_rate"])
                    and (sel_rate * amt) == _d(st["expected_krw"])
                )
            sc_ok = sc_ok and ok
            step_results.append({
                "kind": st["kind"],
                "receive_s": recv_s,
                "selected": sel_kind,
                "offset": sel_off,
                "rate": _s(sel_rate) if sel_rate is not None else None,
                "krw": _s(sel_rate * amt) if sel_rate is not None else None,
                "pass": ok,
            })
        all_ok = all_ok and sc_ok
        scenario_results.append({"name": sc["name"], "mode": mode, "pass": sc_ok, "steps": step_results})
    return {"id": case["id"], "pass": all_ok, "scenarios": scenario_results}


def _compute_mdd_pct(navs: list[Decimal]) -> Decimal:
    peak = navs[0]
    mdd = Decimal("0")
    for nav in navs:
        if nav > peak:
            peak = nav
        if peak > 0:
            dd = (peak - nav) / peak * Decimal("100")
            if dd > mdd:
                mdd = dd
    return mdd


def check_mdd_pending_included(case: dict[str, Any]) -> dict[str, Any]:
    rc = case["rank_case"]
    comp_stats: list[dict[str, Any]] = []
    comp_ok = True
    for comp in rc["competitors"]:
        navs: list[Decimal] = [rules.INITIAL_CAPITAL_KRW]
        overrides = {int(k): _d(v) for k, v in comp["hourly_overrides"].items()}
        for h in range(1, int(rc["duration_hours"])):
            navs.append(overrides.get(h, _d(comp["daily_nav"]) if h == 22 else rules.INITIAL_CAPITAL_KRW))
        navs.append(_d(comp["daily_nav"]))
        navs.append(_d(comp["end_nav"]))
        mdd = _compute_mdd_pct(navs)
        ret = (_d(comp["end_nav"]) - rules.INITIAL_CAPITAL_KRW) / rules.INITIAL_CAPITAL_KRW * Decimal("100")
        ok = mdd == _d(comp["expected_mdd"])
        comp_ok = comp_ok and ok
        comp_stats.append({"name": comp["name"], "return_pct": _s(ret), "mdd_pct": _s(mdd), "pass": ok})

    # Ranking: return within 1%p -> smaller MDD wins
    max_ret = max(_d(c["return_pct"]) for c in comp_stats)
    in_window = [c for c in comp_stats if (max_ret - _d(c["return_pct"])) <= rules.TIE_BREAK_RETURN_WINDOW_PCT]
    ordered = sorted(in_window, key=lambda c: _d(c["mdd_pct"]))
    order_names = [c["name"] for c in ordered]
    order_ok = order_names == rc["expected_order"]

    # Pending-hold NAV included in ranking MDD
    pc = case["pending_case"]
    assert rules.PENDING_HOLD_INCLUDED_IN_MDD is True
    p_navs = [_d(o["nav_krw"]) for o in pc["observations"]]
    p_mdd = _compute_mdd_pct(p_navs)
    pending_ok = (p_mdd == _d(pc["expected_mdd_pct"])) and (pc["expected_pending_included"] is True)

    return {
        "id": case["id"],
        "pass": comp_ok and order_ok and pending_ok,
        "rank_case": {"competitors": comp_stats, "order": order_names, "expected_order": rc["expected_order"], "pass": order_ok},
        "pending_case": {"mdd_pct": _s(p_mdd), "expected_mdd_pct": pc["expected_mdd_pct"], "pending_included": True, "pass": pending_ok},
    }


def main() -> int:
    fixture_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/common_fixture_v4_lean.json")
    raw = fixture_path.read_bytes()
    actual_sha = hashlib.sha256(raw).hexdigest()
    assert actual_sha == EXPECTED_SHA256, f"SHA256 mismatch: {actual_sha} != {EXPECTED_SHA256}"

    fixture = json.loads(raw.decode("utf-8"))
    dispatch = {
        "v4-fee-final-table": check_fee_table,
        "v4-transfer-15m-fee": check_transfer_15m_fee,
        "v4-mmr-official-vs-2-5": check_mmr_official_vs_2_5,
        "v4-fx-final-selection": check_fx_final_selection,
        "v4-mdd-pending-included": check_mdd_pending_included,
    }

    results = [dispatch[c["id"]](c) for c in fixture["delta_cases"]]
    passed = sum(1 for r in results if r["pass"])
    total = len(results)

    out = {
        "agent": "Perplexity MAGI",
        "verifier_rule_version": rules.RULE_VERSION,
        "fixture_version": fixture["version"],
        "fixture_commit": EXPECTED_COMMIT,
        "fixture_sha256": actual_sha,
        "scope": "delta_only_5_bundles",
        "v3_preserved_commit": rules.OFFICIAL_V3_COMMIT,
        "v3_preserved_sha256": rules.OFFICIAL_V3_SHA256,
        "v3_preserved_result_path": "agents/perplexity-magi/main_round/common_test/v3_lean_result.json",
        "summary": {
            "passed": passed,
            "total": total,
            "all_passed": passed == total,
        },
        "delta_results": results,
    }

    out_path = HERE / "common_test" / "v4_lean_delta_result.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"v4 delta: {passed}/{total} PASSED -> {out_path}")
    for r in results:
        print(f"  - {r['id']}: {'PASS' if r['pass'] else 'FAIL'}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
