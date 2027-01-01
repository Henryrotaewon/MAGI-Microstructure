"""NON-SCORED real clock old-hour -> stop -> portfolio next-hour rehearsal.
Immutable source; public observations only; no new entries in either worker.
No production branch is ever written by this script.
"""
import argparse,json,os,shutil,time
from pathlib import Path
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from preflight import require,Blocked
from durable_spot import timestamp
from readiness_v2 import schedule,canonical
from dot_remote_checkpoint import Publisher,restore as old_restore,run,githead
from dot_integrated_shadow import GapAwareScheduler,Strategy
from host_runtime_gate import load_gate
from dot_cutover_handoff import inspect_final
from dot_okx_exception_portfolio import OKXPortfolio,copy_okx_prefix
from dot_okx_exception_supervisor import OKXSupervisor
from dot_portfolio_relay import Relay,restore_head
from dot_portfolio_checkpoint import pack
PIN="462d84d8e722cd9db8722636e65ec8cf6de2e367"
SLOT=datetime(2027,1,1,9,0,tzinfo=timezone.utc)
NEXT=SLOT+timedelta(hours=1)
REPO="https://github.com/Henryrotaewon/MAGI-Microstructure.git"
def now():return datetime.now(timezone.utc)
def event(**p):print(canonical(dict(at=now(),score_eligible=False,**p)),flush=True)
def sleep_until(slot):
    while now()<slot:time.sleep(min(.15,(slot-now()).total_seconds()))
def cfg(co):
    run(co,"config","user.name","github-actions[bot]");run(co,"config","user.email","41898282+github-actions[bot]@users.noreply.github.com")
def clone(branch,p):
    run(p.parent,"clone","--depth","1","--branch",branch,REPO,p.name,timeout=80);cfg(p)
def first(source,co,parent,old_branch,approval):
    w=schedule()[0];require(githead(source)==PIN,"unexpected immutable source")
    require(now()<SLOT,"old hour already missed")
    pin=json.loads(approval.read_text())["code_commit"];gate=load_gate(approval,pin,w)
    co.mkdir();run(co,"init","-b",old_branch);run(co,"remote","add","origin",REPO);cfg(co)
    # Exact copy of old checkpoint; publish only to run-isolated rehearsal.
    shutil.copytree(source/"checkpoint",co/"checkpoint")
    shutil.copy2(source/"checkpoint_manifest.json",co/"checkpoint_manifest.json")
    run(co,"add",".");run(co,"commit","-m","[skip ci] isolated old-prefix clock rehearsal");run(co,"push","-u","origin","HEAD:refs/heads/"+old_branch,timeout=45)
    m=old_restore(co,old_branch,parent,gate=gate)
    r=GapAwareScheduler(parent/"aurora-paper-r1",w,allow_one_holding=True,gate=gate)
    Strategy(r.runner).verify_intents(m["journal_head"]);pub=Publisher(co,old_branch,parent,r.runner)
    sleep_until(SLOT)
    mark=r.run_next();require("mark" in mark,"old scheduled slot failed")
    while r.runner.pending_fx() and now()<SLOT+timedelta(minutes=8):
        try:r.poll_once()
        except Blocked as e:event(fx_blocked=str(e))
        time.sleep(.5)
    require(not r.runner.pending_fx(),"old clock FX not finalized")
    final=pub.checkpoint();_,head,details=inspect_final(co,w,SLOT,final["commit"])
    event(stage="old_clock_final_and_quiesced",checkpoint=final,head=head,details=details)
def second(co,oldco,root,old_branch,new_branch):
    w=schedule()[0];clone(old_branch,oldco)
    src,head,proof=inspect_final(oldco,w,SLOT,githead(oldco))
    require(now()<NEXT,"next hour already missed")
    copy_okx_prefix(src,root,w,head);r=OKXPortfolio(root,w)
    _,h=r.submit("clock-rehearsal-attach","portfolio_attach",dict(source_head=head,mode="PAPER_CANDIDATE_ONLY"),now(),expected=head)
    co.mkdir();run(co,"init","-b",new_branch);run(co,"remote","add","origin",REPO);cfg(co)
    pack(r,co/"portfolio-checkpoint-shadow-state",h);run(co,"add",".");run(co,"commit","-m","[skip ci] actual clock rehearsal prefix attach");run(co,"push","-u","origin","HEAD:refs/heads/"+new_branch,timeout=40)
    # Restore a fresh copy, simulating a killed worker after committed attach.
    old_bytes=r.j.path.read_bytes();root2=root.parent/"restored"/root.name;root2.parent.mkdir()
    r2,out=restore_head(co,root2,w,branch=new_branch)
    require(r2.j.path.read_bytes()==old_bytes,"post-attach restart changed economic bytes")
    relay=Relay(co,r2,branch=new_branch);event(stage="combined_restored_no_reseed",old_head=head,new_head=h,proof=proof)
    sleep_until(NEXT-timedelta(seconds=1))
    sup=OKXSupervisor(r2)
    sup.run(max(1,(NEXT+timedelta(seconds=75)-now()).total_seconds()))
    while r2.report()["pending_fx"] and now()<NEXT+timedelta(minutes=8):
        try:sup.fx_step()
        except Blocked as e:event(fx_blocked=str(e))
        time.sleep(.5)
    pub=relay.publish();rep=r2.report()
    require(not rep["missing"] and not rep["pending_fx"] and not rep["pending_postfill"],"clock rehearsal missing/unfinished")
    for slot in (SLOT,NEXT):
        rows=[x for x in rep["samples"] if timestamp(x["at"])==slot and not x["provisional"]]
        require(len(rows)==1 and rows[0]["nav_krw"] in ("5000000","5000000.00000000"),"clock duplicate or incorrect NAV")
    rd=root.parent/"readback"/root.name;rd.parent.mkdir()
    r3,rep3=restore_head(co,rd,w,branch=new_branch);require(rep3==r2.replay() and r3.report()==rep,"third restore discrepancy")
    event(stage="actual_old_hour_and_new_hour_pass",old_hour=SLOT,new_hour=NEXT,checkpoint=pub,report=rep)
def main():
    ap=argparse.ArgumentParser();ap.add_argument("mode",choices=["first","second"]);ap.add_argument("base",type=Path);ap.add_argument("--source",type=Path);ap.add_argument("--approval",type=Path);a=ap.parse_args()
    rid=os.environ["GITHUB_RUN_ID"];require(rid.isdigit(),"missing run id")
    require(os.environ.get("GITHUB_REF")=="refs/heads/aurora-portfolio-rehearsal-20270101","rehearsal branch only")
    old="aurora-paper-runtime-state-rehearsal-"+rid;new="aurora-portfolio-shadow-state-r1-rehearsal-"+rid
    a.base.mkdir()
    if a.mode=="first":first(a.source,a.base/"old",a.base/"old-root",old,a.approval)
    else:second(a.base/"new",a.base/"old-readonly",a.base/"aurora-portfolio-shadow-r1",old,new)
if __name__=="__main__":main()
