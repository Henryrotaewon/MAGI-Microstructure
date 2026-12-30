"""Explicit non-scored 11:06 policy live-public-data rehearsal, no real orders."""
from datetime import datetime,timedelta,timezone
from pathlib import Path
import json,subprocess,sys,time
from readiness_v2 import RoundWindow,canonical
from dot_slot_scheduler import REHEARSAL
from dot_spot_runtime import CapturedSpot
from preflight import KST
def now():return datetime.now(KST)
def until(t):
    while now()<t:time.sleep(min(.2,max(0,(t-now()).total_seconds())))
def main():
    p=Path("valuation_fx_live_20261230_1200");p.mkdir(exist_ok=False);root=p/"aurora-shadow-r1";m=p/"window.json"
    start=datetime(2026,12,30,12,tzinfo=KST);w=RoundWindow(1,start,start+timedelta(hours=1),REHEARSAL)
    m.write_text(canonical(dict(number=1,starts=w.starts,ends=w.ends,approval_ref=w.approval_ref))+"\n")
    r=CapturedSpot(root,w);gen=r.replay()[1]
    def head():return CapturedSpot(root,w).replay()[1]
    def args(script,extra,h):
        return [sys.executable,script,*extra,str(root),"--window",str(m),"--expected-head",h]
    def run(label,argv):
        f=subprocess.run(argv,capture_output=True,text=True);(p/(label+".json")).write_text(canonical(dict(at=now(),exit=f.returncode,stdout=f.stdout,stderr=f.stderr))+"\n")
        if f.returncode:raise RuntimeError(label+" failed "+f.stderr[-500:])
        return json.loads(f.stdout)
    until(start)
    x=run("start",args("round_entrypoint.py",["step-shadow"],gen)+["--valuation-v2","--held-shadow"])
    markhead=x["result"]["head"];assert x["result"]["mark"]["fx_status"]=="pending"
    with (p/"worker_stdout.json").open("w") as out,(p/"worker_stderr.txt").open("w") as err:
        worker=subprocess.Popen(args("round_entrypoint.py",["poll-shadow-fx"],markhead)+["--duration","370","--interval","2"],stdout=out,stderr=err)
        try:
            until(start+timedelta(seconds=15))
            buy=run("buy",args("dot_paper_trade_loop.py",[],head())+["--rehearsal-side","buy","--valuation-v2"])
            until(start+timedelta(seconds=30))
            sell=run("sell",args("dot_paper_trade_loop.py",[],head())+["--rehearsal-side","sell","--valuation-v2"])
            # Actual FX may resolve before 5m; don't invent delayed data. Monitor
            # until all marks settle or all their actual deadlines pass.
            while now()<start+timedelta(seconds=390):
                if worker.poll() is not None:break
                if not r.pending_fx():break
                time.sleep(2)
            if r.pending_fx() and worker.poll() is None:worker.wait(timeout=30)
        finally:
            if worker.poll() is None:
                worker.terminate();worker.wait(timeout=10)
            (p/"worker_state.json").write_text(canonical(dict(exit=worker.returncode, pending=r.pending_fx(),at=now(),note="worker stopped after all targets resolved or error; raw poll rows in journal"))+"\n")
    h=head();out=run("verify",args("round_entrypoint.py",["verify-shadow"],h))
    run("verify_intents",args("dot_paper_trade_loop.py",[],h))
    print(canonical(dict(head=h,pending=r.pending_fx(),state=out["state"],rank_mdd=out["rank_mdd"],score_eligible=False)))
if __name__=="__main__":main()
