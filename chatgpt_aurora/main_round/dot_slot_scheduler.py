"""Shadow scheduler: exact nominal slots, measured observation times.
Default cash-only; explicit one-holding valuation rehearsal possible.

Not an official competition runner. Explicit rehearsal window only, no
strategy/market order routes. Includes restart recovery for pending FX;
never fabricates an overdue snapshot. A process-wide lease prevents
concurrent schedulers for one candidate journal.
"""
import argparse,fcntl,json,time,os
from datetime import datetime,timedelta,timezone
from pathlib import Path
from contextlib import contextmanager
from preflight import D,SEED_KRW,Blocked,require
from readiness_v2 import RoundWindow,aware,canonical,schedule
from dot_spot_runtime import CapturedSpot,OBSERVATION_LAG
from dot_public_capture import capture_public
from dot_fx_grace import FX_GRACE
from durable_spot import timestamp

REHEARSAL="SHADOW_CASH_ONLY_NO_HOST_APPROVAL"
def now():return datetime.now(timezone.utc)

def validate_window(window,gate=None):
    if gate is not None:
        from host_runtime_gate import Gate
        require(isinstance(gate,Gate),"typed official gate required");gate.validate(window);return
    require(window.approval_ref==REHEARSAL,"only explicit non-scored shadow window")
    require(all(window.ends<=w.starts or window.starts>=w.ends for w in schedule()),"official round windows prohibited")

def sleep_until(at,clock=now,sleep=time.sleep,max_wait=None):
    wait=(at-clock()).total_seconds()
    if max_wait is not None:require(wait<=max_wait,"next slot beyond rehearsal wait limit")
    while wait>0:
        sleep(min(wait,1.0));wait=(at-clock()).total_seconds()

class Scheduler:
    def __init__(self,root,window,*,clock=now,sleep=time.sleep,capture=capture_public,allow_one_holding=False,gate=None):
        validate_window(window,gate)
        self.runner=CapturedSpot(root,window,gate=gate)
        self.root=Path(root);self.window=window
        self.clock=clock;self.sleep=sleep;self.capture=capture;self.allow_one_holding=allow_one_holding

    @contextmanager
    def lease(self):
        with (self.root/"scheduler.lock").open("a") as f:
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:raise Blocked("scheduler already running") from exc
            yield

    def inspect(self):
        with self.runner._locked():
            b,_,slots,pending,rows=self.runner._rebuild()
            if self.allow_one_holding:
                require(not b.pending and all(venue=="upbit" and qty>=0 for (venue,asset),qty in b.balances.items()),
                        "only domestic spot holdings allowed")
                markets=["KRW-"+asset for (venue,asset),qty in b.balances.items() if asset!="KRW" and qty>0]
                require(len(markets)<=1,"held-slot rehearsal supports at most one holding")
            else:
                require(all(asset=="KRW" or qty==0 for (venue,asset),qty in b.balances.items())
                        and b.balance("upbit","KRW")==SEED_KRW and not b.pending and not b.rows,
                        "cash-only scheduler cannot handle a held asset or trade")
                markets=[]
            return slots,pending,rows[-1]["hash"],markets

    def settle(self,target,reference):
        deadline=reference+FX_GRACE
        errors=[]
        while self.clock()<=deadline:
            ref=self.capture(self.runner.archive,"upbit","fx","KRW-USDT",timeout=min(4,max(.1,(deadline-self.clock()).total_seconds())))
            observed=self.clock()
            try:
                result,head=self.runner.settle_fx("fx:"+target,target,ref,observed)
                return dict(finalized=result,head=head,retries=errors)
            except Blocked as exc:
                failure=dict(target=target,reference=reference.isoformat(),ref=ref,observed=observed.isoformat(),reason=str(exc))
                errors.append(failure)
                with (self.root/"scheduler_attempts.jsonl").open("a") as f:
                    f.write(canonical(failure)+"\n");f.flush();os.fsync(f.fileno())
                if self.clock()>=deadline:break
                self.sleep(min(2,max(0,(deadline-self.clock()).total_seconds())))
        raise Blocked("FX grace missed; unresolved mark retained; no backfill")

    def run_next(self,max_wait=180,*,expected_head=None):
        """One nominal slot (or pending FX recovery); no fallback to missed observations."""
        with self.lease():
            slots,pending,head,markets=self.inspect()
            if expected_head is not None:
                require(head==expected_head,"external head mismatch before slot write")
            if pending:
                require(len(pending)==1,"unexpected pending marks")
                target,reference=next(iter(pending.items()))
                out=self.settle(target,reference);out["recovered_pending"]=True
                return out
            remaining=[x for x in self.runner.due(self.window.ends) if x not in slots]
            if not remaining:return dict(complete=True,head=head,score_eligible=False)
            kind,slot=remaining[0]
            sleep_until(slot,self.clock,self.sleep,max_wait)
            observed=self.clock()
            require(timedelta(0)<=observed-slot<=OBSERVATION_LAG,"missed slot; no backfill")
            # Book request must follow slot; actual observation time comes after
            # receipt and is still within the 5-second valuation gate.
            refs=[]
            for market in markets:
                remaining=(slot+OBSERVATION_LAG-self.clock()).total_seconds()
                require(remaining>0,"missed book deadline")
                refs.append(self.capture(self.runner.archive,"upbit","book",market,timeout=min(4,remaining)))
            observed=self.clock()
            require(timedelta(0)<=observed-slot<=OBSERVATION_LAG,"missed slot book; no backfill")
            id="slot:"+kind+":"+slot.isoformat()
            mark,markhead=self.runner.snapshot(id,kind,slot,observed,
                        signal=slot-timedelta(microseconds=1),books=refs,fx=None)
            out=self.settle(id,slot)
            out.update(mark=mark,mark_head=markhead,score_eligible=False,recovered_pending=False)
            return out

class HostMDDShadowScheduler(Scheduler):
    """Opt-in rehearsal of host expiry policy. Legacy shadow evidence preserved."""
    def settle(self,target,reference):
        try:
            return super().settle(target,reference)
        except Blocked as exc:
            if str(exc)!="FX grace missed; unresolved mark retained; no backfill":
                raise
            observed=self.clock()
            require(observed>reference+FX_GRACE,"hold must be after the grace boundary")
            held,head=self.runner.hold_fx("hold:"+target,target,observed)
            return dict(held=held,head=head,score_eligible=False)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root");p.add_argument("--shadow-next-hour",action="store_true");p.add_argument("--window",type=Path)
    p.add_argument("--expected-head");p.add_argument("--max-wait",type=float,default=180)
    p.add_argument("--host-mdd-shadow",action="store_true",help="opt-in rehearsal of 12/30 pending MDD policy")
    p.add_argument("--held-shadow",action="store_true",help="explicit one-holding rehearsal, no new orders")
    a=p.parse_args()
    root=Path(a.root);require(root.name=="aurora-shadow-r1","fixed rehearsal root")
    if a.shadow_next_hour:
        require(not root.exists() and a.window is None,"refuse to overwrite rehearsal")
        st=aware(now()).replace(minute=0,second=0,microsecond=0)+timedelta(hours=1)
        window=RoundWindow(1,st,st+timedelta(hours=1),REHEARSAL)
        validate_window(window)
        require(not (root.parent/"window.json").exists(),"refuse existing window metadata")
        root.mkdir(parents=True)
        with (root.parent/"window.json").open("x") as f:
            f.write(canonical(dict(number=1,starts=window.starts,ends=window.ends,approval_ref=REHEARSAL))+"\n")
            f.flush();os.fsync(f.fileno())
    else:
        require(a.window is not None and a.expected_head is not None
                and (root/"aurora-candidate-r1.jsonl").is_file(),"restart needs existing shadow journal and anchor")
        data=json.loads(a.window.read_text())
        window=RoundWindow(data["number"],timestamp(data["starts"]),timestamp(data["ends"]),data["approval_ref"])
    klass=HostMDDShadowScheduler if a.host_mdd_shadow else Scheduler
    s=klass(root,window,allow_one_holding=a.held_shadow)
    if not a.shadow_next_hour:s.runner.replay(a.expected_head)
    print(canonical(s.run_next(a.max_wait)))

class ValuationShadowScheduler(Scheduler):
    """11:06 host evaluation path. Slot and FX workers are separate.
    The FX worker holds no scheduler/writer lease during network waiting.
    Only explicit non-scored domestic spot shadow is supported.
    """
    from dot_valuation_fx import POLICY as policy

    def run_next(self,max_wait=180,*,expected_head=None):
        POLICY=self.policy
        with self.lease():
            slots,pending,head,markets=self.inspect()
            if expected_head is not None:require(head==expected_head,"external head mismatch before slot write")
            require(all(isinstance(v,dict) for v in pending.values()),"legacy unresolved FX")
            remaining=[x for x in self.runner.due(self.window.ends) if x not in slots]
            if not remaining:return dict(complete=not pending,head=head,pending_count=len(pending),score_eligible=False)
            kind,slot=remaining[0]
            if self.clock()<slot:
                # No blocking until future slot, so trading/risk loop is free.
                return dict(next_slot=slot,head=head,pending_count=len(pending),score_eligible=False)
            observed=self.clock()
            require(timedelta(0)<=observed-slot<=OBSERVATION_LAG,"missed slot; no backfill")
            refs=[]
            for market in markets:
                remaining=(slot+OBSERVATION_LAG-self.clock()).total_seconds()
                require(remaining>0,"missed book deadline")
                refs.append(self.capture(self.runner.archive,"upbit","book",market,timeout=min(4,remaining)))
            observed=self.clock()
            require(timedelta(0)<=observed-slot<=OBSERVATION_LAG,"missed slot book; no backfill")
            id="slot:"+kind+":"+slot.isoformat()
            mark,head=self.runner.snapshot(id,kind,slot,observed,signal=slot-timedelta(microseconds=1),
                       books=refs,fx=None,valuation_policy=POLICY,expected_head=head)
            return dict(mark=mark,head=head,score_eligible=False,pending_count=len(pending)+1)

    def poll_once(self):
        # A separate per-ledger FX lease prevents duplicate competing workers.
        # It never conflicts with the economic scheduler or writer locks.
        with (self.root/"valuation_fx_worker.lock").open("a") as f:
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:raise Blocked("valuation FX worker already running") from exc
            return self._poll_once()

    def run_fx_worker(self,duration=370,interval=2):
        """Dedicated process loop; never invoke on a trading/risk thread.
        Duration is bounded for a rehearsal; no request while no marks pending.
        """
        require(0<duration<=3600 and 0<interval<=10,"invalid FX worker cadence")
        end=self.clock()+timedelta(seconds=duration);results=[]
        while self.clock()<=end:
            results.extend(self.poll_once())
            if self.clock()>=end:break
            self.sleep(min(interval,(end-self.clock()).total_seconds()))
        return results

    def _poll_once(self):
        """Independent bounded FX worker iteration. Never sleeps or owns the
        trade/slot lease during HTTP. All raw polls persist as correction rows.
        Caller runs in a separate worker from trade and liquidation ticks.
        """
        POLICY=self.policy
        pending=self.runner.pending_fx();results=[]
        require(all(v.get("policy")==POLICY for v in pending.values()),"legacy pending FX")
        if not pending:return results
        from dot_fx_1251 import POLICY as PRIOR_POLICY,prior_kind
        for target,v in pending.items():
            if self.clock()>timestamp(v["deadline"]) and POLICY!=PRIOR_POLICY:
                o,h=self.runner.hold_valuation_fx("eval-hold:"+target,target,self.clock())
                results.append(dict(output=o,head=h))
        pending=self.runner.pending_fx()
        if not pending:return results
        # New policy makes per-reference historical queries only after expiry.
        normal=[(target,v) for target,v in pending.items() if self.clock()<=timestamp(v["deadline"]) or POLICY!=PRIOR_POLICY]
        historical=[(target,v) for target,v in pending.items() if (target,v) not in normal]
        if normal:
            ref=self.capture(self.runner.archive,"upbit","fx_eval","KRW-USDT",timeout=4)
            for target,v in normal:
                o,h=self.runner.poll_valuation_fx("eval-poll:"+target+":"+ref[7:],target,ref,self.clock())
                results.append(dict(output=o,head=h))
        for target,v in historical:
            ref=self.capture(self.runner.archive,"upbit",prior_kind(timestamp(v["reference"])),"KRW-USDT",timeout=4)
            o,h=self.runner.poll_valuation_fx("eval-poll:"+target+":"+ref[7:],target,ref,self.clock())
            results.append(dict(output=o,head=h))
        return results

class PriorValuationShadowScheduler(ValuationShadowScheduler):
    """12:51: historical query after expiry, no terminal hold."""
    from dot_fx_1251 import POLICY as policy

if __name__=="__main__":main()
