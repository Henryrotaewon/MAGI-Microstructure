"""Hosted, NON-SCORED actual-evidence candidate rehearsal; never production.
Two independent GitHub-hosted jobs use an isolated relay state branch.
Public GETs only, no orders/account keys. The probe trades are not strategy.
"""
from pathlib import Path
import argparse,os,json,shutil,time,hashlib
from datetime import datetime,timezone,timedelta
from concurrent.futures import ThreadPoolExecutor
from preflight import require,Blocked,D
from readiness_v2 import schedule,canonical
from durable_spot import timestamp
from dot_public_capture import capture_public,FX_MARKET
from dot_okx_public import instrument,book,mark,funding,tiers,funding_schedule
from dot_okx_exception_portfolio import OKXPortfolio,copy_okx_prefix
from dot_portfolio_checkpoint import pack
from dot_portfolio_relay import Relay,restore_head,state_branch
from dot_okx_exception_supervisor import OKXSupervisor
from dot_remote_checkpoint import run,githead
from dot_integrated_shadow import Strategy
from dot_spot_runtime import CapturedSpot

PIN="ab337ed33297539328d788d344406f6d7300959d"
PREFIX="7aebaf663f797259019862018c3a19780b30e2f70519d23ceec5e0b81101c8cc"
ROOT=Path(__file__).resolve().parent
M="BTC-USDT-SWAP"
def now():return datetime.now(timezone.utc)
def report(**kwargs):print(canonical(dict(at=now(),score_eligible=False,**kwargs)),flush=True)
def verify_source(source):
    require(githead(source)==PIN,"expected immutable official read-only source")
    m=json.loads((source/"checkpoint_manifest.json").read_text());root=source/"checkpoint"
    require(m["journal_head"]==PREFIX,"source checkpoint unexpected")
    got={str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file() and not p.is_symlink()}
    require(got==m["files"],"source manifest mismatch")
    return root/"aurora-paper-r1"
def cap(r,k):
    ref=capture_public(r.archive,"okx",k,M)
    c=r.archive.read(ref)
    require(c.status not in (403,451),f"ACCESS_DENIED OKX {c.status}; stop without retry or bypass")
    return ref
def fresh_pair(r,iref):
    sig=now()
    with ThreadPoolExecutor(max_workers=2) as ex:
        x=ex.submit(cap,r,"mark");y=ex.submit(cap,r,"swap_book");mr,qr=x.result(),y.result()
    c=r.archive.read(iref);ct=instrument(c,M,c.received)
    q=book(r.archive.read(qr),ct,sig,now());m,t=mark(r.archive.read(mr),M,now())
    return sig,mr,qr
def public_probe(r):
    inst=cap(r,"instrument");c=r.archive.read(inst);report(instrument_http=c.status)
    ct=instrument(c,M,now())
    tier=cap(r,"tiers");table=tiers(r.archive.read(tier),M,ct);require(table[0]["max_leverage"]>=2,"OKX official leverage below self target")
    fs=cap(r,"funding_schedule");funding_schedule(r.archive.read(fs),M,now())
    fr=cap(r,"funding_history_wide");funding(r.archive.read(fr),M)
    fresh_pair(r,inst)
    return inst,tier,fs
def submit(r,uid,cmd,args,at=None):
    x,h=r.submit(uid,cmd,args,at or now(),expected=r.replay()["head"])
    report(command=cmd,id=uid,head=h)
    return x,h
def mark_ready(r,sup,seconds=45):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        st=r.status(now())
        if not st["due"] and not st["obligations"] and not st["state"]["pending_fx"]:
            require(not r.report()["missing"],"unresolved scheduled or post-fill gap")
            return
        try:sup.slot_step()
        except Blocked as e:report(slot_blocked=str(e))
        # When a fresh after-fill observation is still due, prioritize it
        # rather than wait for any existing FX requests.
        if not r.status(now())["obligations"]:
            try:sup.fx_step()
            except Blocked as e:report(fx_blocked=str(e))
        time.sleep(.15)
    st=r.status(now());require(not st["due"] and not st["obligations"] and not st["state"]["pending_fx"],"scheduled/fill evaluation or FX outstanding")
def route():
    return json.loads((ROOT/"evidence/binance_host_route_20270101.json").read_text())
def attach(source,p,co,branch):
    require(not p.exists() and not co.exists(),"fresh isolated paths required")
    source_root=verify_source(source)
    p.parent.mkdir(parents=True,exist_ok=True)
    w=schedule()[0];copy_okx_prefix(source_root,p,w,PREFIX)
    r=OKXPortfolio(p,w)
    _,h=submit(r,"hosted-attach","portfolio_attach",dict(source_head=PREFIX,mode="PAPER_CANDIDATE_ONLY"))
    co.mkdir();run(co,"init","-b",branch);run(co,"remote","add","origin",os.environ["REHEARSAL_ORIGIN"])
    run(co,"config","user.name","github-actions[bot]");run(co,"config","user.email","41898282+github-actions[bot]@users.noreply.github.com")
    pack(r,co/"portfolio-checkpoint-shadow-state",h);run(co,"add",".");run(co,"commit","-m","[skip ci] isolated candidate seed "+h[:12])
    run(co,"push","-u","origin","HEAD:refs/heads/"+branch,timeout=40)
    relay=Relay(co,r,branch=branch)
    sup=OKXSupervisor(r)
    # Do not transfer even candidate collateral if the hosted public data fails.
    try:
        public_probe(r);mark_ready(r,sup)
        require(relay.verify(),"remote baseline missing")
        # Upbit KRW-USDT sometimes returns an old book. Obtain genuinely new
        # signal and quote on every attempt, keep 5s unchanged, never replay
        # a stale book. Stop if actual transfer venue refuses access.
        bought=False
        for a in range(8):
            h=r.replay()["head"];sig=now();q=capture_public(r.archive,"upbit","book",FX_MARKET);c=r.archive.read(q)
            require(c.status not in (403,451),"Upbit access denied; stop")
            try:
                x,h=r.submit("hosted-buy","portfolio_buy_usdt",dict(signal=sig,book=q,qty="100"),now(),expected=h)
                report(command="portfolio_buy_usdt",head=h);bought=True;break
            except Blocked as e:report(upbit_freshness_rejected=str(e),attempt=a)
            time.sleep(.3)
        require(bought,"no valid new Upbit book, no collateral allocation")
        mark_ready(r,sup)
        submit(r,"hosted-transfer","portfolio_transfer",route())
        pub=relay.publish();report(stage="first_writer_committed",checkpoint=pub,report=r.report())
    except Exception as e:
        pub=relay.publish();report(stage="first_writer_failed_closed",error=str(e),checkpoint=pub,report=r.report())
        raise
def resume(p,co,branch):
    require(not p.exists() and not co.exists(),"fresh independent handoff paths")
    co.parent.mkdir(parents=True,exist_ok=True)
    run(co.parent,"clone","--depth","1","--branch",branch,os.environ["REHEARSAL_ORIGIN"],co.name,timeout=60)
    run(co,"config","user.name","github-actions[bot]");run(co,"config","user.email","41898282+github-actions[bot]@users.noreply.github.com")
    p.parent.mkdir(parents=True,exist_ok=True);r,replayed=restore_head(co,p,schedule()[0],branch=branch)
    relay=Relay(co,r,branch=branch);report(stage="fresh_second_writer_restored",head=replayed["head"],remote=relay.verify())
    sup=OKXSupervisor(r)
    s=r.status(now());locked=s["state"]["spot"]["pending"];require(len(locked)==1,"expected single locked transfer")
    # Use existing exact journal input, not a newly calculated transfer clock.
    rows=r.j.replay();tr=next(x for x in rows if x["body"]["payload"].get("id")=="hosted-transfer")
    out=tr["body"]["payload"]["output"]["transfer"];arrival=timestamp(out["arrival"])
    while now()<arrival:
        try:sup.slot_step();sup.fx_step()
        except Blocked as e:report(waiting_blocked=str(e))
        time.sleep(1)
    relay.verify()
    submit(r,"hosted-arrival","portfolio_arrival",dict(transfer_id="hosted-transfer",evidence="host_common_15min_model_shadow_only"))
    mark_ready(r,sup);relay.publish()
    ref,tref,fs=public_probe(r);relay.verify()
    sig,mr,qr=fresh_pair(r,ref)
    x,h=submit(r,"hosted-open","portfolio_open",dict(signal=sig,mark=mr,book=qr,instrument=ref,tiers=tref,schedule=fs,side=1,contracts=".2",leverage="2",reason="NON-SCORED OKX E2E connectivity probe"))
    try:sup.slot_step()
    except Blocked as e:report(postfill_blocked=str(e))
    try:sup.risk_step()
    except Blocked as e:report(risk_blocked=str(e))
    # Transfer ownership at a durable checkpoint while holding the PAPER
    # position. Save prior to another executor; no parallel writers.
    mark_ready(r,sup);pub=relay.publish()
    require(r.status(now())["state"]["derivative"]["position"] is not None,"probe no longer open before handoff")
    report(stage="position_handoff_ready",checkpoint=pub,position=r.replay()["state"]["derivative"]["position"],report=r.report())
def close(p,co,branch):
    require(not p.exists() and not co.exists(),"fresh independent handoff paths")
    co.parent.mkdir(parents=True,exist_ok=True)
    run(co.parent,"clone","--depth","1","--branch",branch,os.environ["REHEARSAL_ORIGIN"],co.name,timeout=60)
    run(co,"config","user.name","github-actions[bot]");run(co,"config","user.email","41898282+github-actions[bot]@users.noreply.github.com")
    p.parent.mkdir(parents=True,exist_ok=True);r,replayed=restore_head(co,p,schedule()[0],branch=branch)
    require(isinstance(r,OKXPortfolio),"wrong venue on restoration")
    relay=Relay(co,r,branch=branch);sup=OKXSupervisor(r)
    p0=r.replay()["state"]["derivative"]["position"]
    require(p0,"open position was not transferred")
    report(stage="open_position_restored",head=replayed["head"],last_at=r.j.replay()[-1]["body"]["at"],remote=relay.verify())
    # Independent risk check first after restart, prior to any ordinary exit.
    report(stage="risk_after_handoff",result=sup.risk_step())
    ref=p0["instrument_ref"];tref=p0["tier_proof"]
    for attempt in range(15):
        if not r.status(now())["state"]["derivative"]["position"]:break
        try:
            sig,mr,qr=fresh_pair(r,ref)
            submit(r,"hosted-close-"+str(attempt),"portfolio_reduce",dict(signal=sig,mark=mr,book=qr,instrument=ref,tiers=tref,reason="NON-SCORED OKX E2E connectivity exit"))
            sup.slot_step()
        except Blocked as e:
            report(close_retry=str(e))
            if "ACCESS_DENIED" in str(e):break
        time.sleep(.3)
    relay.publish()
    require(r.status(now())["state"]["derivative"]["position"] is None,"probe position remains; stop without score")
    mark_ready(r,sup);pub=relay.publish()
    # Verify a distinct third checkout of exact remote files after economic updates.
    third=co.parent/"third-readback"
    run(co.parent,"clone","--depth","1","--branch",branch,os.environ["REHEARSAL_ORIGIN"],third.name,timeout=60)
    dest=p.parent/"third"/p.name;dest.parent.mkdir()
    q,check=restore_head(third,dest,schedule()[0],branch=branch)
    require(check==r.replay(),"third independent remote replay differs")
    report(stage="hosted_roundtrip_complete",checkpoint=pub,report=r.report(),state=r.replay()["state"])
def main():
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["attach","resume","close"]);p.add_argument("root",type=Path);p.add_argument("checkout",type=Path);p.add_argument("branch");p.add_argument("--source",type=Path);a=p.parse_args()
    require(a.root.name=="aurora-portfolio-shadow-r1","non-scored portfolio directory only")
    state_branch(schedule()[0],a.branch);require(a.branch.endswith("-rehearsal-"+os.environ["GITHUB_RUN_ID"]),"only this run's rehearsal branch")
    require(os.environ["REHEARSAL_ORIGIN"].endswith("/Henryrotaewon/MAGI-Microstructure.git"),"unexpected destination")
    if a.mode=="attach":attach(a.source,a.root,a.checkout,a.branch)
    elif a.mode=="resume":resume(a.root,a.checkout,a.branch)
    else:close(a.root,a.checkout,a.branch)
if __name__=="__main__":main()
