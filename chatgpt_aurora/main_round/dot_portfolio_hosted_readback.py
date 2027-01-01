"""Actual-host relay / scheduled assessment only, no derivatives or entries.
Read-only failed probe checkpoint is preserved; fresh candidate branch used.
Do not retry or bypass the Binance or OKX access denial.
"""
import argparse,os,time,json
from datetime import datetime,timezone,timedelta
from pathlib import Path
from preflight import require
from readiness_v2 import schedule,canonical
from durable_spot import timestamp
from dot_portfolio_checkpoint import restore,pack
from dot_portfolio_relay import Relay,restore_head,state_branch
from dot_portfolio_supervisor import PortfolioSupervisor
from dot_remote_checkpoint import run,githead
from dot_portfolio_spot_bridge import PortfolioSpotStrategy
SOURCE="ac203498e7f0c9559e9b38162d55b21398da2101"
HEAD="b3946a032a1b95e7200751db7de65388df1b6ec8460134947fbd7efd79105dbf"
SLOT=datetime(2027,1,1,8,0,tzinfo=timezone.utc)
def now():return datetime.now(timezone.utc)
def event(**p):print(canonical(dict(at=now(),score_eligible=False,**p)),flush=True)
def seed(source,root,co,branch):
    require(githead(source)==SOURCE,"wrong pinned non-scored source")
    w=schedule()[0];root.parent.mkdir(parents=True,exist_ok=True)
    r,replay=restore(source/"portfolio-checkpoint-shadow-state",root,w,HEAD)
    PortfolioSpotStrategy(r).verify_intents(HEAD)
    require(replay["state"]["derivative"]["position"] is None,"expected flat non-scored state")
    co.mkdir();run(co,"init","-b",branch);run(co,"remote","add","origin",os.environ["REHEARSAL_ORIGIN"])
    run(co,"config","user.name","github-actions[bot]");run(co,"config","user.email","41898282+github-actions[bot]@users.noreply.github.com")
    pack(r,co/"portfolio-checkpoint-shadow-state",HEAD)
    run(co,"add",".");run(co,"commit","-m","[skip ci] relay-only seed from exact isolated failed checkpoint")
    run(co,"push","-u","origin","HEAD:refs/heads/"+branch,timeout=40)
    event(stage="first_seed_verified",remote=Relay(co,r,branch=branch).verify(),head=HEAD)
def assess(root,co,branch):
    require(now()<SLOT+timedelta(seconds=2),"scheduled rehearsal began too late; no backdating")
    w=schedule()[0];root.parent.mkdir(parents=True,exist_ok=True);co.parent.mkdir(parents=True,exist_ok=True)
    run(co.parent,"clone","--depth","1","--branch",branch,os.environ["REHEARSAL_ORIGIN"],co.name,timeout=60)
    run(co,"config","user.name","github-actions[bot]");run(co,"config","user.email","41898282+github-actions[bot]@users.noreply.github.com")
    r,replay=restore_head(co,root,w,branch=branch)
    require(replay["head"]==HEAD,"second runner did not restore exact head")
    relay=Relay(co,r,branch=branch);event(stage="second_runner_restored",remote=relay.verify(),head=HEAD)
    wait=(SLOT-timedelta(seconds=8)-now()).total_seconds()
    if wait>0:time.sleep(wait)
    require(now()<SLOT+timedelta(seconds=4),"actual observation window missed")
    sup=PortfolioSupervisor(r)
    sup.run(max(1,(SLOT+timedelta(seconds=95)-now()).total_seconds()))
    # FX selection can legally continue beyond 60 seconds for valuation.
    while r.report()["pending_fx"] and now()<=SLOT+timedelta(seconds=365):
        try:sup.fx_step()
        except Exception as e:event(fx_blocked=str(e))
        time.sleep(1)
    pub=relay.publish();rr=r.report()
    third=co.parent/"third-readback";run(co.parent,"clone","--depth","1","--branch",branch,os.environ["REHEARSAL_ORIGIN"],third.name,timeout=60)
    dest=root.parent/"third"/root.name;dest.parent.mkdir()
    again,rest=restore_head(third,dest,w,branch=branch)
    require(rest==r.replay() and again.report()==rr,"third checkout replay mismatch")
    event(stage="third_readback",checkpoint=pub,report=rr,state=rest["state"])
    require(not rr["pending_fx"] and not rr["missing"] and not rr["pending_postfill"],"assessment not complete")
    latest=rr["samples"][-1];require(timestamp(latest["at"])==SLOT and latest["nav_krw"] in ("5000000","5000000.00000000"),"incorrect 17:00 candidate NAV")
    event(stage="actual_host_relay_and_hourly_pass",head=rest["head"])
def main():
    ap=argparse.ArgumentParser();ap.add_argument("mode",choices=["seed","assess"]);ap.add_argument("root",type=Path);ap.add_argument("checkout",type=Path);ap.add_argument("branch");ap.add_argument("--source",type=Path);a=ap.parse_args()
    require(a.root.name=="aurora-portfolio-shadow-r1","isolated path only")
    state_branch(schedule()[0],a.branch)
    require(a.branch.endswith("-rehearsal-"+os.environ["GITHUB_RUN_ID"]),"run-scoped branch only")
    require(os.environ["REHEARSAL_ORIGIN"]=="https://github.com/Henryrotaewon/MAGI-Microstructure.git","incorrect destination")
    if a.mode=="seed":seed(a.source,a.root,a.checkout,a.branch)
    else:assess(a.root,a.checkout,a.branch)
if __name__=="__main__":main()
