"""Non-scored shadow workers, no strategy activation or official state.
Risk/mark, funding and FX use separate threads and never wait on one another's
network requests. Atomic expected-head submit/replay serializes economic state.
No real account API; no entry path in this supervisor.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
from pathlib import Path
import threading,json,time
from preflight import Blocked,require,D
from durable_spot import timestamp,normalize
from readiness_v2 import canonical
from dot_public_capture import capture_public,FX_MARKET
from dot_binance_public import instrument,mark
from dot_binance_shadow_journal import DerivativeShadow,tier_from
from dot_binance_funding_backfill import capture as range_capture
from dot_fx_1251 import cutoff,prior_kind
class ShadowSupervisor:
    def __init__(self,shadow,*,tiers=None,instrument_ref=None,clock=lambda:datetime.now(timezone.utc),
                 capture=capture_public,range_capture_fn=range_capture):
        require(isinstance(shadow,DerivativeShadow),"shadow only")
        self.j=shadow;self.tiers=normalize(tiers);self.instrument_ref=instrument_ref;self.clock=clock;self.capture=capture;self.range=range_capture_fn
        self.stop=threading.Event();self.events=[];self.loglock=threading.Lock();self.fx_cursor=0
    def _log(self,kind,detail):
        with self.loglock:
            row=normalize(dict(at=self.clock(),kind=kind,detail=detail,score_eligible=False))
            self.events.append(row)
            with (self.j.root/"supervisor_events.jsonl").open("a") as f:f.write(canonical(row)+"\n");f.flush()
    def _id(self,prefix):return prefix+":"+self.clock().isoformat()
    def _snap(self):
        return self.j.replay()
    def risk_step(self):
        # Never call history, FX, or external transfer inside the risk loop.
        d=self._snap();p=d["state"]["derivative"]["position"]
        if not p:return "flat"
        require(self.tiers and self.instrument_ref,"tier/spec absent for risk")
        signal=self.clock()
        with ThreadPoolExecutor(max_workers=2) as ex:
            m=ex.submit(self.capture,self.j.archive,"binance","mark","BTCUSDT")
            q=ex.submit(self.capture,self.j.archive,"binance","swap_book","BTCUSDT")
            mr,qr=m.result(),q.result()
        at=self.clock();mp,mt=mark(self.j.archive.read(mr),"BTCUSDT",at);table=tier_from(self.tiers)
        # Read actual persisted position values; mark triggers liquidation, quote
        # determines actual executable fill. A changed head invalidates the attempt.
        eq=D(p["margin"])+p["side"]*D(p["qty"])*(mp-D(p["entry"]))
        mm=table.maintenance(D(p["qty"])*mp)
        if eq<=mm or d["state"]["derivative"]["liquidation_pending"]:
            out,h=self.j.submit(self._id("risk"),"forced",dict(instrument=self.instrument_ref,book=qr,mark=mr,tiers=self.tiers,signal=signal,reason="actual mark threshold or ongoing forced reduction"),at,expected=d["head"])
            # Caller/master must attach immediate post-fill valuation; this
            # shadow does so in a fresh observation, never backdated.
            try:self.valuation_step(kind="post_fill",fill_head=h)
            except Blocked:pass # reduction remains durable; valuation_gap already logged
            return out["fill"]
        # Keep the next funding event registered, without paying an estimate.
        raw=json.loads(self.j.archive.read(mr).raw);due=datetime.fromtimestamp(raw["nextFundingTime"]/1000,timezone.utc)
        state=d["state"].get("funding_schedule",{})
        if due>at and not any(timestamp(x["at"])==due for x in state.get("expected",[])):
            return self.j.submit(self._id("funding-watch"),"funding_plan",dict(mark=mr),at,expected=d["head"])[0]
        return {"equity":str(eq),"maintenance":str(mm)}
    def fx_step(self):
        d=self._snap();items=d["state"]["pending_fx"]
        if not items:return "idle"
        # Each capture outside journal lease. Preserve failed response; a new
        # round of polling retries without overwriting previous evidence.
        keys=list(items);target=keys[self.fx_cursor%len(keys)];self.fx_cursor+=1;x=items[target];reference=timestamp(x["reference"]);t=self.clock()
        kind=prior_kind(reference) if t>cutoff(reference,x["mode"]) else ("fx_eval" if x["mode"]=="valuation" else "fx")
        ref=self.capture(self.j.archive,"upbit",kind,FX_MARKET)
        try:return self.j.submit(self._id("fx"),"fx_poll",dict(target=target,primary=ref),self.clock())[0]
        except Blocked:raise
    def funding_step(self):
        d=self._snap();expected=d["state"].get("funding_schedule",{}).get("expected",[])
        now=self.clock();due=[timestamp(x["at"]) for x in expected if timestamp(x["at"])<=now]
        if not due:return "idle"
        hist=d["state"]["derivative"]["history"];require(hist,"funding without position history")
        start=min(timestamp(x[0]) for x in hist);end=now
        ref=self.range(self.j.root/"funding_ranges",start,end)
        return self.j.submit(self._id("funding-range"),"funding_range",dict(raw=ref),self.clock())[0]
    def valuation_step(self,*,kind="observation",fill_head=None):
        d=self._snap();p=d["state"]["derivative"]["position"];signal=self.clock()
        args=dict(signal=signal)
        if p:
            require(self.instrument_ref,"spec absent")
            args.update(instrument=self.instrument_ref,deriv_book=self.capture(self.j.archive,"binance","swap_book","BTCUSDT"))
        refs={}
        for v,a,q in d["state"]["spot"]["balances"]:
            if v=="upbit" and a!="KRW" and D(q)>0:
                refs[a]=self.capture(self.j.archive,"upbit","book","KRW-"+a)
        if refs:args["spot_books"]=refs
        at=self.clock()
        try:
            result,h=self.j.submit(self._id("mark"),"mark",args,at,expected=d["head"])
            self._log("valuation",dict(kind=kind,fill_head=fill_head,head=h,at=at))
            return result
        except Blocked as exc:
            self._log("valuation_gap",dict(kind=kind,fill_head=fill_head,reason=str(exc)))
            raise
    def _loop(self,name,fn,seconds):
        while not self.stop.is_set():
            try:self._log(name,fn())
            except Exception as exc:self._log(name+"_blocked",type(exc).__name__+":"+str(exc))
            self.stop.wait(seconds)
    def run(self,seconds):
        require(0<seconds<=3600,"bounded non-scored supervisor")
        threads=[threading.Thread(target=self._loop,args=(n,f,i),daemon=True) for n,f,i in (
            ("risk",self.risk_step,1),("fx",self.fx_step,2),("funding",self.funding_step,20))]
        for t in threads:t.start()
        self.stop.wait(seconds);self.stop.set()
        for t in threads:t.join(30)
        require(not any(t.is_alive() for t in threads),"incomplete worker stop")
        return self.j.replay()
