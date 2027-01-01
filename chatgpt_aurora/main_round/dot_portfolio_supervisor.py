"""Candidate-only combined scheduler. No official activation.
Preserves legacy slot/economic history, independent risk/funding/FX workers,
late slots and post-fill errors explicitly. Optional isolated spot worker.
"""
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
import threading
from preflight import require,D,Blocked
from durable_spot import timestamp
from dot_portfolio_migration import PortfolioMigration
from dot_binance_shadow_supervisor import ShadowSupervisor
from dot_binance_public import mark
from dot_binance_shadow_journal import tier_from
from dot_fx_1251 import cutoff,prior_kind
from dot_public_capture import FX_MARKET
class PortfolioSupervisor(ShadowSupervisor):
    def __init__(self,runner,*,spot_rehearsal=False,spot_candles=None,remote_entry_guard=lambda:True,**kw):
        require(isinstance(runner,PortfolioMigration),"isolated portfolio only")
        super().__init__(runner,**kw)
        self.spot=None;self.remote_entry_guard=remote_entry_guard
        if spot_rehearsal:
            from dot_portfolio_spot_bridge import PortfolioSpotStrategy
            opts=dict(clock=self.clock,capture=self.capture,allow_entry=self._spot_entry_allowed)
            if spot_candles is not None:opts["candles"]=spot_candles
            self.spot=PortfolioSpotStrategy(runner,**opts)
    def _spot_entry_allowed(self):
        s=self.j.status(self.clock())
        return not s["due"] and not s["obligations"] and self.remote_entry_guard()
    def spot_step(self):
        require(self.spot is not None,"spot rehearsal not enabled")
        return self.spot.tick()
    def fx_step(self):
        d=self.j.status(self.clock());items=d["state"]["pending_fx"]
        if not items:return "idle"
        keys=list(items);target=keys[self.fx_cursor%len(keys)];self.fx_cursor+=1;x=items[target];ref=timestamp(x["reference"])
        kind=prior_kind(ref) if self.clock()>cutoff(ref,x["mode"]) else ("fx_eval" if x["mode"]=="valuation" else "fx")
        raw=self.capture(self.j.archive,"upbit",kind,FX_MARKET)
        return self.j.submit(self._id("portfolio-fx"),"portfolio_fx_poll",dict(target=target,primary=raw),self.clock())[0]
    def funding_step(self):
        d=self.j.status(self.clock());at=self.clock();expected=d["state"].get("funding_schedule",{}).get("expected",[])
        if not any(timestamp(x["at"])<=at for x in expected):return "idle"
        hist=d["state"]["derivative"]["history"];require(hist,"missing funding history")
        r=self.range(self.j.root/"funding_ranges",min(timestamp(x[0]) for x in hist),at)
        return self.j.submit(self._id("portfolio-funding"),"portfolio_funding_range",dict(raw=r),self.clock())[0]
    def _mark_inputs(self,d,signal):
        refs={}
        for v,a,q in d["state"]["spot"]["balances"]:
            if v=="upbit" and a!="KRW" and D(q)>0:refs[a]=self.capture(self.j.archive,"upbit","book","KRW-"+a)
        args=dict(signal=signal,spot_books=refs)
        p=d["state"]["derivative"]["position"]
        if p:
            args.update(instrument=p["instrument_ref"],deriv_book=self.capture(self.j.archive,"binance","swap_book","BTCUSDT"))
        return args
    def slot_step(self):
        d=self.j.status(self.clock());at=self.clock()
        # A pending execution valuation is not an excuse to backdate an hourly mark.
        if d["obligations"]:
            target,t=min(d["obligations"].items(),key=lambda x:x[1])
            if at>t+timedelta(seconds=5):
                return self.j.submit(self._id("portfolio-postfill-missed"),"portfolio_postfill_missed",dict(fill_id=target,reason="post-fill acquisition window expired"),at,expected=d["head"])[0]
            signal=self.clock();p=self._mark_inputs(d,signal)
            return self.j.submit(self._id("portfolio-postfill"),"portfolio_postfill",dict(p,fill_id=target),self.clock(),expected=d["head"])[0]
        if not d["due"]:return "idle"
        kind,slot=d["due"][0]
        if at>slot+timedelta(seconds=5):
            return self.j.submit(self._id("portfolio-missed"),"portfolio_missed",dict(kind=kind,slot=slot,reason="scheduled acquisition window expired"),at,expected=d["head"])[0]
        signal=self.clock();p=self._mark_inputs(d,signal)
        return self.j.submit(self._id("portfolio-snapshot"),"portfolio_snapshot",dict(p,kind=kind,slot=slot),self.clock(),expected=d["head"])[0]
    def risk_step(self):
        d=self.j.status(self.clock());p=d["state"]["derivative"]["position"]
        if not p:return "flat"
        require(self.tiers,"tier absent")
        signal=self.clock()
        with ThreadPoolExecutor(max_workers=2) as ex:
            fm=ex.submit(self.capture,self.j.archive,"binance","mark","BTCUSDT")
            fq=ex.submit(self.capture,self.j.archive,"binance","swap_book","BTCUSDT")
            mr,qr=fm.result(),fq.result()
        at=self.clock();mp,mt=mark(self.j.archive.read(mr),"BTCUSDT",at);table=tier_from(self.tiers)
        eq=D(p["margin"])+p["side"]*D(p["qty"])*(mp-D(p["entry"]))
        mm=table.maintenance(D(p["qty"])*mp)
        if eq<=mm or d["state"]["derivative"]["liquidation_pending"]:
            uid=self._id("portfolio-risk");out,h=self.j.submit(uid,"portfolio_forced",dict(instrument=p["instrument_ref"],book=qr,mark=mr,tiers=self.tiers,signal=signal,reason="mark threshold or ongoing liquidation"),at,expected=d["head"])
            # slot worker must evaluate actual post-fill state. No FX/funding wait.
            return out["fill"]
        import json
        x=json.loads(self.j.archive.read(mr).raw)
        from dot_public_upbit import millis
        due=millis(x["nextFundingTime"])
        if due>at and not any(timestamp(x["at"])==due for x in d["state"].get("funding_schedule",{}).get("expected",[])):
            return self.j.submit(self._id("portfolio-funding-plan"),"portfolio_funding_plan",dict(mark=mr),at,expected=d["head"])[0]
        return dict(equity=str(eq),maintenance=str(mm))
    def run(self,seconds):
        require(0<seconds<=3600,"bounded candidate rehearsal")
        work=[("slot",self.slot_step,.15),("risk",self.risk_step,1),("fx",self.fx_step,2),("funding",self.funding_step,20)]
        if self.spot is not None:work.append(("spot",self.spot_step,1))
        workers=[threading.Thread(target=self._loop,args=(n,f,i),daemon=True) for n,f,i in work]
        for t in workers:t.start()
        self.stop.wait(seconds);self.stop.set()
        for t in workers:t.join(30)
        require(not any(t.is_alive() for t in workers),"worker not stopped")
        return self.j.replay()
