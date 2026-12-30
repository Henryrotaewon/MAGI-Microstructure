"""Single fail-closed PAPER preflight, shadow restart verification and slot entry.

No official activation or real order routes. This candidate checks local
readiness evidence; it does not assert host authorization from a boolean.
A caller-supplied external head must be independently published/verified.
"""
import argparse,json,re
from datetime import datetime,timezone
from hashlib import sha256
from pathlib import Path

from preflight import D,SEED_KRW,require
from readiness_v2 import canonical,schedule,aware,RoundWindow,HOST_MDD_RULES_VERSION
from run_common_fixture_v2 import run
from run_common_fixture_v4 import run as run_v4
from dot_slot_scheduler import HostMDDShadowScheduler,ValuationShadowScheduler,PriorValuationShadowScheduler,validate_window
from dot_spot_runtime import CapturedSpot
from dot_valuation_fx import POLICY as LEGACY_VALUATION_POLICY
from dot_fx_1251 import POLICY as VALUATION_POLICY
from host_domestic_policy_1548 import POLICY as PRODUCT_POLICY
from durable_spot import timestamp
from dot_browser_public_ingest import inspect as inspect_browser
from dot_web_screen_27 import inspect as inspect_screen, POLICY as SCREEN_POLICY
from host_cost_policy_1626 import (POLICY as COST_POLICY, DEFAULT_MMR, DEFAULT_WITHDRAWAL_USDT,
                                   CIRCULATION as COST_CIRCULATION, withdrawal_params, isolated_assessment)

ROOT=Path(__file__).resolve().parent
FIXTURE_HASH="40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33"
FIXTURE_COMMIT="d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8"
V4_FIXTURE_HASH="17a8c85c8df55d98b25d3c40a5b8d898d693c129137f787ac4f11c32cfc87b90"
SOURCE="https://app.notion.com/p/4441dd2a90778148a25ae4397cb4d651"

def official_preflight(at,number,root=ROOT):
    """Read-only check: actual fixed arithmetic vs pending host/runtime gates."""
    require(number in (1,2,3),"invalid round")
    window=schedule()[number-1];at=aware(at)
    fixture=root/"common_fixture_v3_lean_draft.json"
    require(sha256(fixture.read_bytes()).hexdigest()==FIXTURE_HASH,"official fixture pin mismatch")
    got=run(fixture)
    expected=json.loads((root/"common_fixture_v3_lean_draft_result.json").read_text())
    require(json.loads(canonical(got))==expected and got["draft_passed"]==13,
            "official fixture recheck mismatch")
    report=json.loads((root/"official_v3_aurora_recheck_20261229.json").read_text())
    require(report["fixture_commit"]==FIXTURE_COMMIT and report["source"]==SOURCE
            and report["result"]==expected,"official execution evidence mismatch")
    v4=root/"common_fixture_v4_lean.json"
    require(sha256(v4.read_bytes()).hexdigest()==V4_FIXTURE_HASH,"v4 fixture pin mismatch")
    v4got=run_v4(v4)
    v4expected=json.loads((root/"common_fixture_v4_lean_result.json").read_text())
    require(json.loads(canonical(v4got))==v4expected and v4got["self_passed"]==15 and v4got["delta_passed"]==5,
            "v4 fixture recheck mismatch")
    clock=("before_start" if at<window.starts else "after_end" if at>=window.ends else "within_window")
    # These are explicit blockers, not user-controlled enabling flags.
    # This executable is deliberately not capable of score activation.
    blockers=["independent_cross_audit_pending","official_runtime_deployment_rehearsal_pending",
              "host_start_and_product_scope_approval_pending","official_activation_not_implemented"]
    if clock!="within_window":blockers.append(clock)
    return dict(status="BLOCKED",score_eligible=False,mode="read_only_paper_preflight",
                round=number,window=dict(starts=window.starts,ends=window.ends),clock=clock,
                official_fixture=dict(commit=FIXTURE_COMMIT,sha256=FIXTURE_HASH,aurora_cases=13),
                current_common_fixture=dict(version=v4got["version"],sha256=V4_FIXTURE_HASH,retained_cases=10,delta_cases=5,self_cases=15,independent_crosscheck_pending=True),
                browser_fallback=dict(mode="read_only_document_and_screen_2_7_candidate",rule=SCREEN_POLICY,official_runtime_admitted=False,automatic_24h_feed=False),
                candidate_scope=["upbit_krw_spot"],excluded=["derivatives","cross_venue_transfer","unverified_venues"],
                seed_krw=SEED_KRW,scoring_rules=HOST_MDD_RULES_VERSION,valuation_policy=VALUATION_POLICY,product_policy=PRODUCT_POLICY,
                cost_policy=dict(version=COST_POLICY,source=COST_CIRCULATION,official_first=True,
                                 withdrawal_usdt=DEFAULT_WITHDRAWAL_USDT,mmr=DEFAULT_MMR,
                                 replacement="next_day_09_KST_prospective_only"),
                fee_floors=dict(domestic_krw_spot={"upbit":"0.0005","bithumb":"0.0004","coinone":"0","digitalx":"0"},overseas_spot="0.001",usdt_linear_perpetual="0.0005",higher_official_rate=True,extra="0.0005"),
                added_product_rule="verified+published; next day 09:00 KST; no off-table fee submission deadline; independent participant confirmation",
                blockers=blockers)

def checked_shadow(root,metadata,expected_head):
    root=Path(root);metadata=Path(metadata)
    require(re.fullmatch(r"[0-9a-f]{64}",expected_head or "") is not None,"external head required")
    require(root.is_dir() and not root.is_symlink() and metadata.is_file() and not metadata.is_symlink(),
            "existing isolated rehearsal required")
    require(root.parent.resolve()==metadata.parent.resolve(),"window metadata must belong to same rehearsal")
    d=json.loads(metadata.read_text())
    w=RoundWindow(d["number"],timestamp(d["starts"]),timestamp(d["ends"]),d["approval_ref"])
    validate_window(w)
    require(root.name==f"aurora-shadow-r{w.number}","shadow directory only")
    require((root/f"aurora-candidate-r{w.number}.jsonl").is_file() and
            (root/"raw").is_dir(),"existing journal and evidence required")
    return w

def verify_shadow(root,metadata,expected_head):
    w=checked_shadow(root,metadata,expected_head)
    r=CapturedSpot(root,w)
    state,head=r.replay(expected_head)
    with r._locked():
        _,_,slots,pending,rows=r._rebuild(expected_head=expected_head)
        slots=sorted(slots,key=lambda x:x[1])
        complete=all(s in slots for s in r.due(w.ends))
    mdd=r.host_rank_mdd(complete=complete) if slots else None
    if mdd and mdd.get("missing_nav"):complete=False
    pending_fx=r.pending_fx()
    if any(v.get("policy") in (VALUATION_POLICY,LEGACY_VALUATION_POLICY) for v in pending_fx.values()):complete=False
    # Any concurrent mutation during read-only report assembly invalidates it.
    r.replay(expected_head)
    return dict(mode="shadow_verify",score_eligible=False,head=head,rows=len(rows),state=state,
                complete=complete,pending_fx=pending_fx,rank_mdd=mdd,
                slots=[dict(kind=k,at=t) for k,t in slots])

def step_shadow(root,metadata,expected_head,*,max_wait=180,allow_one_holding=False,valuation_v2=False,valuation_v3=False):
    w=checked_shadow(root,metadata,expected_head)
    s=(PriorValuationShadowScheduler if valuation_v3 else ValuationShadowScheduler if valuation_v2 else HostMDDShadowScheduler)(root,w,allow_one_holding=allow_one_holding)
    # Anchor is checked *under scheduler lease*, before any economic row write.
    out=s.run_next(max_wait,expected_head=expected_head)
    return dict(mode="shadow_step",score_eligible=False,result=out)

def poll_shadow_fx(root,metadata,expected_head,*,duration=None,interval=2):
    w=checked_shadow(root,metadata,expected_head)
    r=CapturedSpot(root,w);r.replay(expected_head)
    policies={v.get("policy") for v in r.pending_fx().values()}
    s=(PriorValuationShadowScheduler if VALUATION_POLICY in policies else ValuationShadowScheduler)(root,w,allow_one_holding=True)
    s.runner.replay(expected_head)
    return dict(mode="valuation_fx_worker",score_eligible=False,results=s.poll_once() if duration is None else s.run_fx_worker(duration,interval))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="cmd",required=True)
    pf=sub.add_parser("preflight");pf.add_argument("--round",type=int,required=True)
    web=sub.add_parser("paper-browser-check",help="offline replay of public rendered document; not scored")
    web.add_argument("root",type=Path);web.add_argument("--probe-intent",required=True)
    screen=sub.add_parser("paper-web-screen-check",help="offline replay official 2-7 receipt-only screen; non-scored")
    screen.add_argument("root",type=Path);screen.add_argument("--probe-intent",required=True)
    for name in ("paper-transfer-cost","paper-isolated-risk"):
        t=sub.add_parser(name,help="offline host 16:26 calculator; never score eligible")
        t.add_argument("inputs",type=Path)
    for name in ("verify-shadow","step-shadow","poll-shadow-fx"):
        t=sub.add_parser(name);t.add_argument("root",type=Path)
        t.add_argument("--window",type=Path,required=True)
        t.add_argument("--expected-head",required=True)
        if name=="poll-shadow-fx":
            t.add_argument("--duration",type=float,help="dedicated FX worker duration in seconds")
            t.add_argument("--interval",type=float,default=2)
        if name=="step-shadow":
            t.add_argument("--max-wait",type=float,default=180)
            t.add_argument("--held-shadow",action="store_true")
            t.add_argument("--valuation-v2",action="store_true",help="historical 11:06 rehearsal")
            t.add_argument("--valuation-v3",action="store_true",help="host 12:51 prior candle")
    a=p.parse_args()
    if a.cmd=="preflight":
        result=official_preflight(datetime.now(timezone.utc),a.round)
    elif a.cmd=="paper-web-screen-check":
        result=inspect_screen(a.root,probe_intent=datetime.fromisoformat(a.probe_intent))
    elif a.cmd=="paper-browser-check":
        result=inspect_browser(a.root,probe_intent=datetime.fromisoformat(a.probe_intent))
    elif a.cmd in ("paper-transfer-cost","paper-isolated-risk"):
        inputs=json.loads(a.inputs.read_text())
        at=timestamp(inputs.pop("at"))
        result=(withdrawal_params if a.cmd=="paper-transfer-cost" else isolated_assessment)(at=at,**inputs)
    elif a.cmd=="verify-shadow":
        result=verify_shadow(a.root,a.window,a.expected_head)
    elif a.cmd=="poll-shadow-fx":
        result=poll_shadow_fx(a.root,a.window,a.expected_head,duration=a.duration,interval=a.interval)
    else:
        result=step_shadow(a.root,a.window,a.expected_head,max_wait=a.max_wait,allow_one_holding=a.held_shadow,valuation_v2=a.valuation_v2,valuation_v3=a.valuation_v3)
    print(canonical(result))

if __name__=="__main__": main()
