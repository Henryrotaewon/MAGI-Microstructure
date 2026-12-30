"""Bounded, isolated PAPER supervisor rehearsal. Never enables official scoring.
One process lease, independent FX thread, actual clock slots, append-only events.
This controller schedules existing domestic PAPER marks; no strategy promotion,
order route, external capital, real account, or derivative position is enabled.
"""
import argparse,fcntl,json,os,threading,time
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
from pathlib import Path
from preflight import Blocked,require
from readiness_v2 import RoundWindow,canonical,aware
from durable_spot import timestamp
from dot_slot_scheduler import REHEARSAL,PriorValuationShadowScheduler,validate_window
from dot_spot_runtime import CapturedSpot
from round_entrypoint import checked_shadow,verify_shadow

def now():return datetime.now(timezone.utc)

def init(root,start,end):
    root=Path(root);w=RoundWindow(1,aware(start),aware(end),REHEARSAL)
    validate_window(w)
    require(now()<w.starts,"initialize only before future slot")
    require(root.name=="aurora-shadow-r1" and not root.parent.exists(),"fresh isolated parent required")
    root.mkdir(parents=True)
    with (root.parent/"window.json").open("x") as f:
        f.write(canonical(dict(number=1,starts=w.starts,ends=w.ends,approval_ref=REHEARSAL))+"\n")
        f.flush();os.fsync(f.fileno())
    r=CapturedSpot(root,w)
    return dict(head=r.replay()[1],score_eligible=False)

class Supervisor:
    def __init__(self,root,metadata,anchor,*,clock=now,scheduler_factory=PriorValuationShadowScheduler):
        self.root=Path(root);self.metadata=Path(metadata);self.anchor=anchor;self.clock=clock
        self.window=checked_shadow(root,metadata,anchor)
        self.scheduler=scheduler_factory(root,self.window,clock=clock,allow_one_holding=True)
        self.stop=threading.Event();self.log_lock=threading.Lock()
        self.cycles=0;self.fx_errors=0
    def log(self,kind,**data):
        row=dict(at=self.clock(),kind=kind,score_eligible=False,**data)
        with self.log_lock:
            with (self.root/"supervisor_events.jsonl").open("a") as f:
                f.write(canonical(row)+"\n");f.flush();os.fsync(f.fileno())
    @contextmanager
    def lease(self):
        with (self.root/"supervisor.lock").open("a") as f:
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as e:raise Blocked("supervisor already active") from e
            yield
    def fx_loop(self,interval):
        # Network latency and temporary failures do not hold the slot lease.
        while not self.stop.is_set():
            try:
                results=self.scheduler.poll_once()
                if results:self.log("fx_poll",count=len(results),head=results[-1]["head"])
            except Exception as e:
                self.fx_errors+=1;self.log("fx_retry",reason=type(e).__name__+": "+str(e))
            self.stop.wait(interval)
    def run(self,duration,*,slot_interval=.15,fx_interval=2,heartbeat=None):
        require(0<duration<=21600 and .05<=slot_interval<=1 and .2<=fx_interval<=5,"invalid bounded rehearsal cadence")
        require(not self.stop.is_set(),"reuse requires fresh supervisor instance")
        with self.lease():
            self.scheduler.runner.replay(self.anchor)
            self.log("start",external_anchor=self.anchor,duration_s=duration)
            deadline=time.monotonic()+duration;slot_blocked=None
            worker=threading.Thread(target=self.fx_loop,args=(fx_interval,),daemon=True)
            worker.start()
            try:
                while time.monotonic()<deadline:
                    self.cycles+=1
                    # A caller's risk/strategy heartbeat may observe independently;
                    # default rehearsal uses no trading or risk positions.
                    if heartbeat is not None:heartbeat(self.clock())
                    if slot_blocked is None:
                        try:
                            out=self.scheduler.run_next()
                            if "mark" in out:self.log("slot_observed",head=out["head"],mark=out["mark"])
                            if out.get("complete"):
                                self.log("all_slots_complete",head=out["head"]);break
                        except Blocked as exc:
                            msg=str(exc)
                            if "head mismatch" in msg:
                                self.log("slot_retry_anchor_race",reason=msg)
                            else:
                                slot_blocked=msg;self.log("slot_blocked",reason=msg)
                    self.stop.wait(min(slot_interval,max(0,deadline-time.monotonic())))
            finally:
                self.stop.set();worker.join(10)
            require(not worker.is_alive(),"FX worker still acquiring; no final checkpoint")
            _,head=self.scheduler.runner.replay()
            v=verify_shadow(self.root,self.metadata,head)
            # Local head is not an independently published anchor; publish and read back externally before restart.
            report=dict(mode="shadow_supervisor",score_eligible=False,initial_external_anchor=self.anchor,
                        final_local_head=head,cycles=self.cycles,fx_errors=self.fx_errors,slot_blocked=slot_blocked,
                        complete=v["complete"] and slot_blocked is None,verification=v)
            self.log("stop",report=report)
            return report

def main():
    p=argparse.ArgumentParser(description=__doc__);sp=p.add_subparsers(dest="command",required=True)
    a=sp.add_parser("init");a.add_argument("root");a.add_argument("--start",required=True);a.add_argument("--end",required=True)
    a=sp.add_parser("run");a.add_argument("root");a.add_argument("--window",required=True);a.add_argument("--expected-head",required=True);a.add_argument("--duration",type=float,required=True)
    x=p.parse_args()
    if x.command=="init":result=init(x.root,timestamp(x.start),timestamp(x.end))
    else:result=Supervisor(x.root,x.window,x.expected_head).run(x.duration)
    print(canonical(result))
if __name__=="__main__":main()
