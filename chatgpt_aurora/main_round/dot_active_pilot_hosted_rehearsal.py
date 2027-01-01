"""Actual public-data, isolated non-scored active strategy rehearsal.
No real orders, no host approval or official writes. Only a run-scoped
candidate state branch. No forced signal or historical backdating.
"""
import argparse,json,os,shutil,threading,time
from tempfile import TemporaryDirectory
from pathlib import Path
from hashlib import sha256
from datetime import datetime,timezone,timedelta
from preflight import require,Blocked
from readiness_v2 import canonical,schedule
from dot_active_pilot_policy import ID
from dot_okx_exception_portfolio import OKXPortfolio,copy_okx_prefix
from dot_active_pilot_supervisor import ActivePilotSupervisor
from dot_portfolio_checkpoint import pack
from dot_portfolio_relay import Relay,restore_head
from dot_remote_checkpoint import run,githead
from dot_integrated_shadow import Strategy
from dot_spot_runtime import CapturedSpot
REPO="https://github.com/Henryrotaewon/MAGI-Microstructure.git"
def now():return datetime.now(timezone.utc)
def emit(**x):print(canonical(dict(at=now(),score_eligible=False,official_activation=False,**x)),flush=True)
def run_probe(source,root,co,seconds):
    require(os.environ["GITHUB_REF"]=="refs/heads/aurora-active-pilot-rehearsal-20270101","isolated branch only")
    require(githead(source)==os.environ["SOURCE_SHA"],"pinned old source mismatch")
    w=schedule()[0];m=json.loads((source/"checkpoint_manifest.json").read_text());op=source/"checkpoint"
    actual={str(p.relative_to(op)):sha256(p.read_bytes()).hexdigest() for p in op.rglob("*") if p.is_file() and not p.is_symlink()}
    require(actual==m["files"],"old source evidence mismatch")
    src=op/"aurora-paper-r1"
    with TemporaryDirectory() as tmp:
        d=Path(tmp)/"aurora-shadow-r1";shutil.copytree(src,d)
        old=CapturedSpot(d,w);old.replay(m["journal_head"]);Strategy(old).verify_intents(m["journal_head"])
    copy_okx_prefix(src,root,w,m["journal_head"])
    path=root/"migration_anchor.json";p=json.loads(path.read_text())
    route=json.loads((Path(__file__).parent/"evidence/binance_host_route_20270101.json").read_text())["evidence"]
    # Unlike an official activation manifest this explicit test fixture can
    # be read only under fixture_mode=True. No real host authority claimed.
    p["pilot_fixture"]=dict(effective_at=now().isoformat(),pilot=dict(strategy_id=ID,approved=True,mode="PAPER_ONLY",approval_ref="https://example.test/non-scored-fixture-only",review_commit="0"*40,route_evidence=route))
    path.write_text(canonical(p)+"\n")
    r=OKXPortfolio(root,w,fixture_mode=True)
    _,head=r.submit("active-pilot-rehearsal-attach","portfolio_attach",dict(source_head=m["journal_head"],mode="PAPER_CANDIDATE_ONLY"),now(),expected=m["journal_head"])
    branch="aurora-portfolio-shadow-state-r1-rehearsal-"+os.environ["GITHUB_RUN_ID"]
    co.mkdir();run(co,"init","-b",branch);run(co,"remote","add","origin",REPO)
    run(co,"config","user.name","github-actions[bot]");run(co,"config","user.email","41898282+github-actions[bot]@users.noreply.github.com")
    pack(r,co/"portfolio-checkpoint-shadow-state",head);run(co,"add",".");run(co,"commit","-m","[skip ci] active PAPER fixture source prefix");run(co,"push","-u","origin","HEAD:refs/heads/"+branch,timeout=40)
    relay=Relay(co,r,branch=branch)
    def guard():
        try:
            relay.verify();cp=json.loads((co/"portfolio-checkpoint-shadow-state"/"manifest.json").read_text())
            return cp["journal_head"]==r.replay()["head"]
        except Exception:return False
    sup=ActivePilotSupervisor(r,spot_rehearsal=True,remote_entry_guard=guard)
    def checkpoint():
        while not sup.stop.is_set():
            try:relay.publish()
            except Exception as e:emit(checkpoint_error=str(e))
            sup.stop.wait(15)
    workers=[threading.Thread(target=sup._loop,args=x,daemon=True) for x in (
        ("slot",sup.slot_step,.15),("risk",sup.risk_step,1),("fx",sup.fx_step,2),("funding",sup.funding_step,20),("spot",sup.spot_step,1),("pilot",sup.pilot_step,1))]
    workers.append(threading.Thread(target=checkpoint,daemon=True))
    for t in workers:t.start()
    try:sup.stop.wait(seconds)
    finally:
        sup.stop.set()
        for t in workers:t.join(60)
    require(not any(t.is_alive() for t in workers),"incomplete probe shutdown")
    result=relay.publish();x=r.replay();rep=r.report()
    rd=co.parent/"active-readback";run(rd.parent,"clone","--depth","1","--branch",branch,REPO,rd.name,timeout=80)
    dest=root.parent/"readback"/root.name;dest.parent.mkdir()
    r2,again=restore_head(rd,dest,w,fixture_mode=True,branch=branch)
    require(again==x and r2.report()==rep,"active remote replay discrepancy")
    cmds=[z["body"]["payload"]["command"] for z in r.j.replay()]
    counts={k:cmds.count(k) for k in ("portfolio_buy_usdt","portfolio_transfer","portfolio_arrival","portfolio_pilot_signal","portfolio_open","portfolio_reduce","portfolio_spot_fill")}
    emit(stage="actual_active_probe_verified",remote=result,branch=branch,head=x["head"],counts=counts,state=x["state"],missing=rep["missing"],pending_fx=rep["pending_fx"],report=rep)
def main():
    a=argparse.ArgumentParser();a.add_argument("source",type=Path);a.add_argument("base",type=Path);a.add_argument("--seconds",type=int,default=3000);x=a.parse_args()
    require(0<x.seconds<=3600,"bounded active probe");x.base.mkdir()
    run_probe(x.source,x.base/"aurora-portfolio-shadow-r1",x.base/"state-checkout",x.seconds)
if __name__=="__main__":main()
