"""Bounded old-spot final worker for staged expanded PAPER handoff.
It uses the original spot engine and approvals. No new entry near boundary.
No change of old strategy/economic calculations, no order API.
"""
import argparse,json,subprocess,threading,time
from pathlib import Path
from datetime import datetime,timezone,timedelta
from preflight import require
from durable_spot import timestamp
from readiness_v2 import schedule,canonical
from host_runtime_gate import load_gate
from host_okx_midround_gate import CutoverGate
from dot_official_runner import init_or_restore,summarize
from dot_integrated_shadow import Controller
from dot_cutover_handoff import inspect_final
from dot_remote_checkpoint import githead,remotehead

def now():return datetime.now(timezone.utc)
def cutoff_entry(controller,effective,clock=now):
    controller.strategy.allow_entry=lambda:controller.remote_safe.is_set() and clock()<effective-timedelta(seconds=30)

def final_old_worker(controller,effective,*,clock=now,sleep=time.sleep):
    """Wait for old hour and FX; stop all joined workers, checkpoint, then verify.
    Failure cannot authorize a new writer. Old recovery remains safe from its
    own existing checkpoint; no new branch/seed is created here.
    """
    require(clock()<effective+timedelta(minutes=8),"old final worker outside transition window")
    cutoff_entry(controller,effective,clock)
    done=threading.Event();errors=[]
    def watch():
        try:
            while not done.is_set() and clock()<effective+timedelta(minutes=8):
                slots,pending,_,_=controller.scheduler.inspect()
                if ("hourly",effective) in slots and not pending:
                    controller.stop.set();return
                sleep(.2)
        except Exception as e:errors.append(str(e));controller.stop.set()
    watcher=threading.Thread(target=watch,daemon=True);watcher.start()
    try:result=controller.run(max(1,(effective+timedelta(minutes=8)-clock()).total_seconds()))
    finally:done.set();watcher.join(3)
    require(not errors and not watcher.is_alive(),"old final worker monitor failed")
    # An in-flight protective sale may have appended a valuation obligation
    # during shutdown. Complete only the actual pending FX before publishing.
    while controller.scheduler.runner.pending_fx() and clock()<effective+timedelta(minutes=9):
        controller.scheduler.poll_once();sleep(.5)
    require(not controller.scheduler.runner.pending_fx(),"old final valuation unfinished")
    checkpoint=controller.checkpoint()
    require(checkpoint and checkpoint["commit"]==githead(controller.checkout)==remotehead(controller.checkout,controller.branch),"old final checkpoint unverified")
    _,head,proof=inspect_final(controller.checkout,controller.scheduler.window,effective,checkpoint["commit"])
    return dict(checkpoint=checkpoint,head=head,proof=proof,old_worker_stopped=True,mode="PAPER_ONLY")

def main():
    a=argparse.ArgumentParser();a.add_argument("--mode",choices=["bridge","final","fallback","deferred"],default="final");a.add_argument("--old-approval",type=Path,required=True);a.add_argument("--new-approval",type=Path,required=True);a.add_argument("--checkout",type=Path,required=True);a.add_argument("--parent",type=Path,required=True);a.add_argument("--report",type=Path,required=True);x=a.parse_args()
    w=schedule()[0];d=json.loads(x.new_approval.read_text());g=CutoverGate(d["code_commit"],d);g.validate_approval(w,now())
    require(subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()==g.candidate_commit,"wrong approved candidate wrapper")
    old=json.loads(x.old_approval.read_text());og=load_gate(x.old_approval,old["code_commit"],w)
    effective=timestamp(d["effective_at"]);branch=d["source_state_branch"]
    require(remotehead(x.checkout,d["target_state_branch"]) is None,"new portfolio already exists; never restart predecessor")
    if x.mode in ("fallback","deferred"):
        from dot_cutover_fallback import write_deference,verified_old_prefix,CONTROL
        from dot_cutover_routing import query_runs,query_jobs,active_writers,unsafe_prior,OLD_NAMES,NEW_NAMES,deferred_matches
        import os
        repo="Henryrotaewon/MAGI-Microstructure";cur=int(os.environ["GITHUB_RUN_ID"])
        jobs=lambda rid:query_jobs(repo,rid)
        oldruns=[r for r in query_runs(repo,"aurora-official-paper.yml") if r["databaseId"]!=cur]
        active=active_writers(query_runs(repo,"aurora-okx-official-cutover.yml"),jobs,NEW_NAMES)
        require(not active and not unsafe_prior(oldruns,jobs,OLD_NAMES),"unsafe old or active new writer")
        if x.mode=="fallback":write_deference(x.checkout,w,d,now(),active=active,unsafe_old=False)
        else:
            verified_old_prefix(x.checkout,w,branch)
            require(deferred_matches(json.loads((x.checkout/CONTROL).read_text()),d),"current approval not deferred")
        r,h=init_or_restore(x.parent,x.checkout,branch,w,og)
        c=Controller(r.journal.path.parent,w,h,checkout=x.checkout,branch=branch,gate=og)
        from dot_official_runner import duration_to_handoff
        result=c.run(duration_to_handoff(now(),w))
        result["yield_to_final"]=False;result["cutover_deferred"]=True
        result["operational_finished"]=summarize(r,result["head"],og)["operational_finished"]
        x.report.write_text(canonical(result));print(canonical(result));return
    if x.mode=="bridge":
        from dot_official_runner import duration_to_handoff
        require(now()<effective+timedelta(minutes=8),"cutover missed; use clean fallback")
        r,h=init_or_restore(x.parent,x.checkout,branch,w,og)
        c=Controller(r.journal.path.parent,w,h,checkout=x.checkout,branch=branch,gate=og)
        cutoff_entry(c,effective)
        duration=duration_to_handoff(now(),w)
        if now()+timedelta(seconds=duration)>=effective-timedelta(minutes=10):
            # The already-running predecessor owns the boundary. No
            # 08:50 stop or dependence on a new runner provisioning by 09.
            result=final_old_worker(c,effective)
            result["yield_to_final"]=True
        else:
            result=c.run(duration)
            result["yield_to_final"]=False
            result["operational_finished"]=summarize(r,result["head"],og)["operational_finished"]
        x.report.write_text(canonical(result));print(canonical(result));return
    require(0<=(effective-now()).total_seconds()<=1800 or effective<=now()<effective+timedelta(minutes=8),"final worker time wrong")
    r,h=init_or_restore(x.parent,x.checkout,branch,w,og)
    c=Controller(r.journal.path.parent,w,h,checkout=x.checkout,branch=branch,gate=og)
    result=final_old_worker(c,effective);x.report.write_text(canonical(result));print(canonical(result))
if __name__=="__main__":main()
