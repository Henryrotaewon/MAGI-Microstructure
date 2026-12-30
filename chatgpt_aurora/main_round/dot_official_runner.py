"""Gated competition PAPER runner. No execution until exact approved manifest.
Official scoring is derived only after complete independent evidence replay;
raw journal rows remain unscored observations and are never backdated.
"""
import argparse,json,re,subprocess,time,os
from datetime import datetime,timedelta,timezone
from pathlib import Path
from preflight import require,Blocked
from readiness_v2 import schedule,canonical
from dot_integrated_shadow import Controller,Strategy,atomic
from dot_spot_runtime import CapturedSpot
from dot_remote_checkpoint import restore,remotehead,githead
from host_runtime_gate import load_gate
from round_entrypoint import official_preflight

def now():return datetime.now(timezone.utc)
def select_round(at,requested=None):
    w=schedule()
    if requested is not None:return w[requested-1]
    # Scheduler starts in the pre-open period. At most 6 hours later, the
    # bounded relay will continue pending close settlements only.
    return next((x for x in w if x.starts-timedelta(hours=6)<=at<x.ends+timedelta(hours=6)),None)

def init_or_restore(parent,checkout,branch,w,gate,*,clock=now,sleep=time.sleep):
    parent=Path(parent);checkout=Path(checkout)
    require(not parent.exists(),"official state must start from independently restored remote only")
    if remotehead(checkout,branch) is not None:
        m=restore(checkout,branch,parent,gate=gate)
        runner=CapturedSpot(parent/f"aurora-paper-r{w.number}",w,gate=gate)
        Strategy(runner).verify_intents(m["journal_head"])
        return runner,m["journal_head"]
    # No fresh official seed is written until the opening clock, and never after
    # an already ended round. Prior failed workflow is screened externally.
    require(githead(checkout) is None,"unexpected branch history")
    require(clock()<w.ends and clock()>=w.starts-timedelta(hours=6),"outside opening preparation window")
    while clock()<w.starts:sleep(min(.25,(w.starts-clock()).total_seconds()))
    parent.mkdir();atomic(parent/"window.json",dict(number=w.number,starts=w.starts,ends=w.ends,approval_ref=w.approval_ref))
    runner=CapturedSpot(parent/f"aurora-paper-r{w.number}",w,gate=gate);return runner,runner.replay()[1]

def summarize(runner,anchor,gate):
    gate.validate(runner.window);state,head=runner.replay(anchor)
    with runner._locked():
        _,_,slots,pending,rows=runner._rebuild(head)
    expected=set(runner.due(runner.window.ends))
    all_accounted=expected<=slots
    valid_report=runner.host_rank_mdd(complete=all_accounted) if slots else None
    late_open=any(x["body"]["payload"].get("output",{}).get("late_open_cash") for x in rows)
    incomplete=not all_accounted or bool(pending) or late_open or not valid_report or bool(valid_report.get("missing_nav"))
    score=not incomplete
    return dict(round=runner.window.number,mode="official_gated_PAPER",head=head,state=state,
         score_eligible=score,all_slots_accounted=all_accounted,pending_fx_count=len(pending),
         late_open_cash=late_open,rank=valid_report,requires_host_review=bool(late_open or (valid_report and valid_report.get("missing_nav"))),
         operational_finished=all_accounted and not pending)

def duration_to_handoff(at,w):
    """Nominal stop away from :00/:30; don't stop inside final FX grace."""
    cap=at+timedelta(hours=5,minutes=10)
    end=w.ends+timedelta(minutes=7)
    if at>=w.ends:return 300
    stop=min(cap,end)
    if stop==cap:
        while not (5<=stop.minute<17 or 35<=stop.minute<47):stop-=timedelta(minutes=1)
    return max(1,min(21600,(stop-at).total_seconds()))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--approval",required=True);p.add_argument("--code-commit",required=True)
    p.add_argument("--round",type=int,choices=[1,2,3],required=True)
    p.add_argument("--state-parent",required=True);p.add_argument("--state-checkout",required=True)
    p.add_argument("--state-branch",required=True);p.add_argument("--report",required=True)
    a=p.parse_args();w=schedule()[a.round-1]
    require(a.state_branch==f"aurora-paper-runtime-state-round{a.round}","wrong official state branch")
    actual=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    require(a.code_commit==actual,"running code differs from approved commit")
    gate=load_gate(a.approval,actual,w);official_preflight(now(),a.round)
    runner,anchor=init_or_restore(a.state_parent,a.state_checkout,a.state_branch,w,gate)
    prior=summarize(runner,anchor,gate)
    if not prior["operational_finished"]:
        c=Controller(runner.journal.path.parent,w,anchor,checkout=a.state_checkout,branch=a.state_branch,gate=gate)
        result=c.run(duration_to_handoff(now(),w));anchor=result["head"]
    report=summarize(runner,anchor,gate)
    atomic(a.report,report);print(canonical(report))
if __name__=="__main__":main()
