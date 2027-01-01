"""Staged expanded-scope gated migration/runtime, not self-activating.

The existing official spot approval and workflow are untouched. A future
host-approved workflow may call this entry point only with exact new approval,
a read-only final predecessor checkpoint, and proof no earlier worker writes.
Default derivative policy is cash/no entry (safe until a declared pilot).
Original spot Strategy is retained. No actual account/real orders.
"""
import argparse,json,subprocess
from pathlib import Path
from datetime import datetime,timedelta,timezone
from concurrent.futures import ThreadPoolExecutor
import threading,time,shutil
from tempfile import TemporaryDirectory
from hashlib import sha256
from preflight import require,Blocked
from readiness_v2 import schedule,canonical
from durable_spot import timestamp
from host_okx_midround_gate import load_cutover,CutoverGate
from dot_okx_exception_portfolio import OKXPortfolio,copy_okx_prefix
from dot_okx_exception_supervisor import OKXSupervisor
from dot_portfolio_checkpoint import pack,restore
from dot_portfolio_spot_bridge import PortfolioSpotStrategy
from dot_spot_runtime import CapturedSpot
from dot_integrated_shadow import Strategy
from dot_portfolio_relay import Relay
from dot_remote_checkpoint import run,githead,remotehead

def now():return datetime.now(timezone.utc)
def verify_predecessor(source,window,gate,at,*,handoff,remote_commit,old_writer_active):
    from dot_cutover_handoff import inspect_final
    src,head,details=inspect_final(source,window,timestamp(gate.m["effective_at"]),remote_commit)
    gate.validate(window,at,handoff=handoff,source_remote_commit=remote_commit,source_head=head,old_writer_active=old_writer_active)
    require(handoff.get("source_prefix_sha256")==details["source_prefix_sha256"] and handoff.get("source_rows")==details["source_rows"],"handoff bytes mismatch")
    return src,head

class OfficialPortfolioRelay(Relay):
    """Official target is accepted only by a separately host-gated caller."""
    def __init__(self,co,r,gate,*,handoff,old_writer_active,source_remote_commit,source_head,clock=now):
        require(isinstance(r,OKXPortfolio) and isinstance(gate,CutoverGate),"approved OKX portfolio only")
        self.co=Path(co);self.r=r;self.gate=gate;self.clock=clock
        self.ev=dict(handoff=handoff,source_remote_commit=source_remote_commit,source_head=source_head,old_writer_active=old_writer_active)
        self.branch=gate.m["target_state_branch"];self._check_branch()
        self.remote=remotehead(self.co,self.branch)
        require(self.remote==githead(self.co),"unreconciled target remote")
        self._clean();self._prefix()
    def _check_branch(self):
        at=self.clock()
        self.gate.validate(self.r.window,at,**self.ev)
        require(self.branch==f"aurora-paper-runtime-portfolio-state-round{self.r.window.number}",
                "wrong official expanded target")
        actual=remotehead(self.co,self.gate.m["source_state_branch"])
        require(actual==self.ev["source_remote_commit"],"old spot branch changed after cutover")
        require(run(self.co,"branch","--show-current").stdout.strip()==self.branch,"wrong checkout branch")
    def entry_allowed(self):
        try:
            require(self.clock()>=timestamp(self.gate.m["effective_at"]),"pre-effective entry blocked")
            self.verify()
            m=json.loads((self.co/"portfolio-checkpoint-shadow-state"/"manifest.json").read_text())
            # New entry cannot happen while a previous economic row is still
            # uncheckpointed. Risk exit, FX and assessment remain independent.
            return self.r.runtime_head()==m["journal_head"]
        except (Blocked,ValueError,OSError,subprocess.SubprocessError):return False

def seed(source,root,co,window,gate,*,handoff,source_remote_commit,old_writer_active,clock=now):
    root=Path(root);co=Path(co)
    require(not root.exists() and not co.exists(),"fresh gated migration only")
    src,head=verify_predecessor(source,window,gate,clock(),handoff=handoff,remote_commit=source_remote_commit,old_writer_active=old_writer_active)
    root.parent.mkdir(parents=True,exist_ok=True)
    copy_okx_prefix(src,root,window,head)
    meta=root/"migration_anchor.json";a=json.loads(meta.read_text())
    a["host_activation"]=dict(code_commit=gate.candidate_commit,approval_ref=gate.m["host_approval_ref"],effective_at=gate.m["effective_at"],source_checkpoint_commit=source_remote_commit,handoff=handoff)
    if gate.m.get("pilot") is not None:a["host_activation"]["pilot"]=gate.m["pilot"]
    meta.write_text(json.dumps(a,sort_keys=True)+"\n")
    r=OKXPortfolio(root,window)
    # Preserve original starting 5M, exact original economic records and evidence.
    # New engine attach is an explicit append, not an independent genesis.
    _,new=r.submit("host-approved-midround-okx-attach","portfolio_attach",
                  dict(source_head=head,mode="PAPER_CANDIDATE_ONLY"),clock(),expected=head)
    branch=gate.m["target_state_branch"]
    co.mkdir();run(co,"init","-b",branch)
    origin=run(source,"remote","get-url","origin").stdout.strip()
    require(origin=="https://github.com/Henryrotaewon/MAGI-Microstructure.git","wrong official repository remote")
    run(co,"remote","add","origin",origin)
    require(remotehead(co,branch) is None,"target already exists; restore instead of reseeding")
    run(co,"config","user.name","github-actions[bot]");run(co,"config","user.email","41898282+github-actions[bot]@users.noreply.github.com")
    pack(r,co/"portfolio-checkpoint-shadow-state",new)
    run(co,"add",".");run(co,"commit","-m","[skip ci] approved portfolio prefix "+head[:12])
    run(co,"push","-u","origin","HEAD:refs/heads/"+branch,timeout=40)
    relay=OfficialPortfolioRelay(co,r,gate,handoff=handoff,old_writer_active=old_writer_active,source_remote_commit=source_remote_commit,source_head=head,clock=clock)
    return r,relay
def resume(root,co,window,gate,*,handoff,source_remote_commit,source_head,old_writer_active,clock=now):
    root,co=map(Path,(root,co));branch=gate.m["target_state_branch"]
    at=clock()
    gate.validate(window,at,handoff=handoff,source_remote_commit=source_remote_commit,source_head=source_head,old_writer_active=old_writer_active)
    require(run(co,"branch","--show-current").stdout.strip()==branch and githead(co)==remotehead(co,branch),"target remote mismatch")
    require(not run(co,"status","--porcelain").stdout.strip(),"dirty target checkout")
    m=json.loads((co/"portfolio-checkpoint-shadow-state"/"manifest.json").read_text())
    require(m["source_prefix"]==source_head and m.get("engine")=="okx_exception","wrong preserved source")
    root.parent.mkdir(parents=True,exist_ok=True)
    r,state=restore(co/"portfolio-checkpoint-shadow-state",root,window,m["journal_head"])
    require(r.meta.get("host_activation",{}).get("pilot")==gate.m.get("pilot"),"active strategy approval/immutable target mismatch")
    PortfolioSpotStrategy(r).verify_intents(state["head"])
    relay=OfficialPortfolioRelay(co,r,gate,handoff=handoff,old_writer_active=old_writer_active,source_remote_commit=source_remote_commit,source_head=source_head,clock=clock)
    return r,relay
def run_controller(r,relay,seconds):
    require(0<seconds<=20000,"bounded relay duration")
    if r.pilot_enabled:
        from dot_active_pilot_supervisor import ActivePilotSupervisor
        sup=ActivePilotSupervisor(r,spot_rehearsal=True,remote_entry_guard=relay.entry_allowed)
    else:sup=OKXSupervisor(r,spot_rehearsal=True,remote_entry_guard=relay.entry_allowed)
    errors=[]
    def checkpoint():
        while not sup.stop.is_set():
            try:getattr(relay,"publish_runtime",relay.publish)()
            except Exception as e:errors.append(type(e).__name__+":"+str(e))
            sup.stop.wait(10)
    workers=[threading.Thread(target=sup._loop,args=(n,f,i),daemon=True) for n,f,i in
             (("slot",sup.slot_step,.15),("risk",sup.risk_step,1),("fx",sup.fx_step,2),("funding",sup.funding_step,20),("spot",sup.spot_step,1))]
    if r.pilot_enabled:workers.append(threading.Thread(target=sup._loop,args=("pilot",sup.pilot_step,1),daemon=True))
    workers.append(threading.Thread(target=checkpoint,daemon=True))
    for t in workers:t.start()
    try:sup.stop.wait(seconds)
    finally:
        sup.stop.set()
        for t in workers:t.join(45)
    require(not any(t.is_alive() for t in workers),"incomplete worker shutdown; do not hand over")
    final=relay.publish();rep=r.report();x=r.replay()
    d=r.status(now());due=[z for z in d["due"] if z[1]<=r.window.ends]
    pending_fund=[f for f in d["state"].get("funding_schedule",{}).get("expected",[]) if timestamp(f["at"])<=r.window.ends]
    finished=now()>=r.window.ends and not due and not rep["pending_fx"] and not rep["pending_postfill"] and not d["state"]["derivative"]["position"] and not d["state"]["spot"]["pending"] and not pending_fund and not (r.pilot_enabled and d["state"]["pilot"].get("spot_pos"))
    return dict(mode="official_gated_PAPER",derivative_strategy=r.meta["host_activation"]["pilot"]["strategy_id"] if r.pilot_enabled else "cash_no_entry_initial",round=r.window.number,head=x["head"],remote=final,
                state=x["state"],rank=rep,checkpoint_errors=errors,operational_finished=finished,
                score_eligible=False,requires_host_review=bool(rep["missing"] or (now()>=r.window.ends and not finished)))

def verify_old_disabled(old_approval,round_number,*,active_runs,routing_disabled=False):
    a=json.loads(Path(old_approval).read_text())
    require(a.get("approved") is True and a.get("mode")=="PAPER_ONLY" and a.get("scope")==["upbit_krw_spot"] and isinstance(a.get("rounds"),list),"invalid old scope manifest")
    require(round_number not in a["rounds"] or routing_disabled is True,"old spot scope still admits round; no cutover")
    require(not active_runs,"existing OLD economic writer active; no cutover")
    return True

def old_workflow_active_runs():
    from dot_cutover_routing import query_runs,query_jobs,active_writers,OLD_NAMES
    repo="Henryrotaewon/MAGI-Microstructure"
    return active_writers(query_runs(repo,"aurora-official-paper.yml"),lambda rid:query_jobs(repo,rid),OLD_NAMES)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--approval",required=True,type=Path);ap.add_argument("--old-approval",required=True,type=Path)
    ap.add_argument("--handoff",required=True,type=Path);ap.add_argument("--old-job-id",required=True,type=int);ap.add_argument("--old-workflow",required=True,type=Path);ap.add_argument("--code-commit",required=True);ap.add_argument("--round",required=True,type=int,choices=(1,2,3))
    ap.add_argument("--source-checkout",required=True,type=Path);ap.add_argument("--target-checkout",required=True,type=Path)
    ap.add_argument("--root",required=True,type=Path);ap.add_argument("--report",required=True,type=Path);a=ap.parse_args()
    w=schedule()[a.round-1];require(a.root.name==f"aurora-portfolio-shadow-r{w.number}","isolated physical runtime directory")
    actual=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    require(actual==a.code_commit,"running code differs from approved pin")
    require(a.approval.is_file() and not a.approval.is_symlink(),"expanded host approval absent")
    manifest=json.loads(a.approval.read_text())
    # Old scope must have been explicitly removed by host approval and all
    # queued/running old jobs must have drained. Never stop or cancel them here.
    active=old_workflow_active_runs()
    routing_disabled=sha256(a.old_workflow.read_bytes()).hexdigest()==manifest.get("old_routing_guard_sha256")
    verify_old_disabled(a.old_approval,a.round,active_runs=active,routing_disabled=routing_disabled)
    from dot_cutover_fallback import CONTROL
    from dot_cutover_routing import deferred_matches,fresh_approval_after_defer,query_runs,query_jobs,unsafe_prior,NEW_NAMES
    deference=a.source_checkout/CONTROL
    dr=json.loads(deference.read_text()) if deference.exists() else None
    require(not deferred_matches(dr,manifest),"this dated cutover was deferred; new host approval required")
    import os
    repo="Henryrotaewon/MAGI-Microstructure";cur=int(os.environ["GITHUB_RUN_ID"])
    prior=unsafe_prior([r for r in query_runs(repo,"aurora-okx-official-cutover.yml") if r["databaseId"]!=cur],lambda rid:query_jobs(repo,rid),NEW_NAMES)
    require(not prior or fresh_approval_after_defer(dr,manifest,target_exists=a.target_checkout.exists()),"prior actual combined writer failed; reconcile")
    source_sha=githead(a.source_checkout)
    m=json.loads((a.source_checkout/"checkpoint_manifest.json").read_text());source_head=m["journal_head"]
    remote_sha=remotehead(a.source_checkout,f"aurora-paper-runtime-state-round{w.number}")
    require(source_sha==remote_sha,"predecessor checkout is stale")
    if not a.target_checkout.exists():
        require(now()<timestamp(manifest["effective_at"])+timedelta(minutes=8),"initial handoff deadline expired; defer to safe old spot")
    if a.handoff.exists():
        handoff=json.loads(a.handoff.read_text())
    elif a.target_checkout.exists():
        # On every successor, restore the *original* observed handoff from
        # immutable target metadata, not from a fresh manufactured receipt.
        x=json.loads((a.target_checkout/"portfolio-checkpoint-shadow-state"/"checkpoint"/"migration_anchor.json").read_text())
        handoff=x["host_activation"]["handoff"]
    else:
        from dot_cutover_handoff import make_handoff
        job=json.loads(subprocess.check_output(["gh","api",f"repos/Henryrotaewon/MAGI-Microstructure/actions/jobs/{a.old_job_id}"],text=True))
        require(job["name"] in ("Old spot writer","Old spot final evaluation and checkpoint"),"unexpected predecessor job")
        from dot_cutover_routing import writing_started
        require(writing_started(job),"predecessor writer step never started")
        old_run=dict(databaseId=job["id"],status=job["status"],conclusion=job["conclusion"],updatedAt=job["completed_at"])
        handoff=make_handoff(a.source_checkout,w,CutoverGate(actual,manifest),now(),old_run=old_run,active_runs=active)
        a.handoff.write_text(canonical(handoff))
    require(handoff["old_run_id"]==a.old_job_id,"predecessor job mismatch")
    gate=load_cutover(a.approval,actual,w,now(),handoff=handoff,source_remote_commit=source_sha,source_head=source_head,old_writer_active=False)
    verify_predecessor(a.source_checkout,w,gate,now(),handoff=handoff,remote_commit=source_sha,old_writer_active=False)
    if a.target_checkout.exists():
        r,relay=resume(a.root,a.target_checkout,w,gate,handoff=handoff,source_remote_commit=source_sha,source_head=source_head,old_writer_active=False)
    else:
        r,relay=seed(a.source_checkout,a.root,a.target_checkout,w,gate,handoff=handoff,source_remote_commit=source_sha,old_writer_active=False)
    from dot_official_runner import duration_to_handoff
    report=run_controller(r,relay,min(20000,duration_to_handoff(now(),w)))
    a.report.write_text(canonical(report));print(canonical(report))
if __name__=="__main__":main()
