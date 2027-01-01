"""Isolated candidate supervisor, same OKX source throughout, separate risk/FX/funding."""
from concurrent.futures import ThreadPoolExecutor
from preflight import require,Blocked,D
from durable_spot import timestamp
from dot_portfolio_supervisor import PortfolioSupervisor
from dot_okx_exception_portfolio import OKXPortfolio
from dot_okx_public import instrument,tiers,mark,funding,funding_schedule
from dot_okx_exception_ledger import M,tier_for,OKX_LIQ_TAKER
class OKXSupervisor(PortfolioSupervisor):
    def __init__(self,r,**kw):
        require(isinstance(r,OKXPortfolio),"OKX isolated portfolio only")
        super().__init__(r,**kw)
    def _mark_inputs(self,d,signal):
        refs={}
        for v,a,q in d["state"]["spot"]["balances"]:
            if v=="upbit" and a!="KRW" and D(q)>0:refs[a]=self.capture(self.j.archive,"upbit","book","KRW-"+a)
        args=dict(signal=signal,spot_books=refs)
        p=d["state"]["derivative"]["position"]
        if p:args.update(instrument=p["instrument_ref"],deriv_book=self.capture(self.j.archive,"okx","swap_book",M))
        return args
    def ordinary_exit_reason(self,d,p,mp,at):
        adverse=p["side"]*(mp-D(p["entry"]))/D(p["entry"])
        return "candidate protective mark stop" if adverse<=D("-.01") else None
    def risk_step(self):
        d=self.j.status(self.clock());p=d["state"]["derivative"]["position"]
        if not p:return "flat"
        signal=self.clock()
        with ThreadPoolExecutor(max_workers=2) as ex:
            a=ex.submit(self.capture,self.j.archive,"okx","mark",M)
            b=ex.submit(self.capture,self.j.archive,"okx","swap_book",M)
            mr,qr=a.result(),b.result()
        at=self.clock();mp,mt=mark(self.j.archive.read(mr),M,at)
        cap=self.j.archive.read(p["instrument_ref"]);ct=instrument(cap,M,cap.received)
        table=tiers(self.j.archive.read(p["tier_proof"]),M,ct)
        t=tier_for(table,D(p["contracts"]));eq=D(p["margin"])+p["side"]*D(p["qty"])*(mp-D(p["entry"]))
        thresh=D(p["qty"])*mp*(D(t["mmr"])+OKX_LIQ_TAKER)
        base=dict(instrument=p["instrument_ref"],tiers=p["tier_proof"],book=qr,mark=mr,signal=signal)
        if eq<=thresh or d["state"]["derivative"]["liquidation_pending"]:
            return self.j.submit(self._id("okx-forced"),"portfolio_forced",dict(base,reason="OKX maintenance liquidation"),at,expected=d["head"])[0]
        # Protective reduction uses the same venue; deterministic candidate
        # cap, not a return-seeking entry strategy.
        reason=self.ordinary_exit_reason(d,p,mp,at)
        if reason:
            return self.j.submit(self._id("okx-stop"),"portfolio_reduce",dict(base,reason=reason),at,expected=d["head"])[0]
        return dict(equity=str(eq),maintenance_and_liq_fee=str(thresh))
    def funding_step(self):
        d=self.j.status(self.clock());at=self.clock();p=d["state"]["derivative"]["position"]
        hist=d["state"]["derivative"]["history"];expected=d["state"].get("funding_schedule",{}).get("expected",[])
        due=[timestamp(x["at"]) for x in expected if timestamp(x["at"])<=at]
        if not hist:return "idle"
        # A missing rate/history never stops risk checks, which have their own worker.
        raw=self.capture(self.j.archive,"okx","funding_history_wide",M)
        vals=funding(self.j.archive.read(raw),M)
        resolved={timestamp(x["at"]) for x in d["state"].get("funding_schedule",{}).get("resolved",[])}
        known={timestamp(x["at"]) for x in expected}|resolved
        missed=[t for t,_ in vals if t not in known and sum((side*D(q) for h,side,q in hist if timestamp(h)<t),D(0))]
        if missed:
            return self.j.submit(self._id("okx-history-discovered"),"portfolio_funding_plan",dict(history=raw),self.clock())[0]
        for t in sorted(due):
            if any(x==t for x,_ in vals):
                k=f"settle_mark_{int(t.timestamp()*1000)}";mk=self.capture(self.j.archive,"okx",k,M)
                return self.j.submit(self._id("okx-funding"),"portfolio_funding",dict(settled=t,raw=raw,settlement_mark=mk),self.clock())[0]
        if p:
            s=self.capture(self.j.archive,"okx","funding_schedule",M)
            a,b=funding_schedule(self.j.archive.read(s),M,self.clock())
            if a not in known or b not in known:
                return self.j.submit(self._id("okx-schedule"),"portfolio_funding_plan",dict(schedule=s),self.clock())[0]
        return "awaiting actual" if due else "idle"
