"""Isolated PAPER 2-2 candidate. Reuses the verified original cash prefix;
OKX contract, tier, marks, quotes, funding, forced settlement are separate.
Only normal market fee and nominal wallet/venue are Binance. No real requests.
"""
from datetime import timedelta
from pathlib import Path
import json
from preflight import require,D,ZERO,dec,age,EXTRA
from durable_spot import timestamp,normalize
from readiness_v2 import common_fee
from dot_public_capture import book as spot_book
from dot_okx_public import instrument,book,mark,tiers,funding,funding_schedule,settlement_mark
from dot_okx_exception_ledger import OKXIsolated,M
from dot_portfolio_migration import PortfolioMigration,copy_prefix,META
class Schedule:
    def __init__(self):self.expected={};self.resolved={}
    def register(self,t,ref,at):
        require(t>at,"future expected settlement")
        if t in self.expected or t in self.resolved:return False
        self.expected[t]=ref;return True
    def pending(self,at):return [k for k in sorted(self.expected) if k<=at]
    def state(self):
        return normalize(dict(expected=[dict(at=t,evidence=r) for t,r in sorted(self.expected.items())],resolved=[dict(at=t,evidence=r) for t,r in sorted(self.resolved.items())]))
def copy_okx_prefix(src,dst,window,head):
    copy_prefix(src,dst,window,head)
    p=Path(dst)/META;m=json.loads(p.read_text());m["engine"]="okx_exception"
    p.write_text(json.dumps(m,sort_keys=True)+"\n")
    return head
class OKXPortfolio(PortfolioMigration):
    ENGINE="okx_exception"
    def _engine(self,b):
        e=OKXIsolated(b,fixture_mode=self.fixture_mode);e.tracker=Schedule();return e
    def _apply(self,b,e,pending,final,uid,command,p,at):
        # Generic economic/FX/transfer commands share existing, verified cash
        # logic. No branch may fall back to a Binance quote/mark/tier parser.
        if command=="funding_plan":
            if p.get("history"):
                h=self.archive.read(p["history"]);require(h.received<=at,"history future")
                for t,_ in funding(h,M):
                    signed=sum((side*q for a,side,q in e.history if a<t),ZERO)
                    if signed and t not in e.tracker.expected and t not in e.tracker.resolved:
                        e.tracker.expected[t]=p["history"]
            else:
                require(e.pos and p.get("schedule"),"no OKX position or schedule")
                c=self.archive.read(p["schedule"]);due,nxt=funding_schedule(c,M,at)
                e.tracker.register(due,p["schedule"],at);e.tracker.register(nxt,p["schedule"],at)
            return self._state(b,e,pending,final)
        if command=="funding":
            due=timestamp(p["settled"]);require(due in e.tracker.expected,"unregistered OKX funding")
            h=self.archive.read(p["raw"]);vals=[rate for t,rate in funding(h,M) if t==due];require(len(vals)==1,"actual realized funding absent")
            c=self.archive.read(p["settlement_mark"]);m=settlement_mark(c,M,due,at)
            out=e.settle_funding(due,vals[0],m,dict(history=p["raw"],mark=p["settlement_mark"],mark_basis="OKX official opening mark of exact settlement minute"),at)
            del e.tracker.expected[due];e.tracker.resolved[due]=p["raw"]
            pending[uid]=normalize(dict(reference=due,mode="execution",usdt_fields={"funding":out["amount"]}))
            return dict(funding=out,state=self._state(b,e,pending,final))
        if command=="funding_range":require(False,"Binance funding range not valid for OKX")
        if command in ("open","reduce","forced"):
            signal=timestamp(p["signal"]);cap=self.archive.read(p["instrument"]);tc=self.archive.read(p["tiers"])
            if command=="open":
                ct=instrument(cap,M,at);require(timedelta(0)<=at-tc.received<=timedelta(minutes=15),"stale OKX tier proof")
            else:
                require(e.pos and p["instrument"]==e.pos["instrument_ref"] and p["tiers"]==e.pos["tier_proof"],"position must retain OKX specification and tier")
                ct=instrument(cap,M,cap.received)
            table=tiers(tc,M,ct);q=book(self.archive.read(p["book"]),ct,signal,at)
            m,mt=mark(self.archive.read(p["mark"]),M,at)
            require(self.archive.read(p["mark"]).requested>signal,"pre-signal mark")
            if command=="open":
                require(not e.tracker.pending(at),"unsettled OKX funding: no new risk")
                f=self.archive.read(p["schedule"]);due,nxt=funding_schedule(f,M,at)
                x=e.open(ct,table,q,p["side"],p["contracts"],p["leverage"],m,mt,signal,at,p["reason"],p["tiers"])
                e.pos["instrument_ref"]=p["instrument"]
                e.tracker.register(due,p["schedule"],at);e.tracker.register(nxt,p["schedule"],at)
            else:x=e.reduce(ct,table,q,m,mt,signal,at,p["reason"],p["tiers"],desired=p.get("contracts"),forced=command=="forced")
            fields={k:x[k] for k in ("notional","taker","extra","pnl","clearance_fee") if k in x}
            pending[uid]=normalize(dict(reference=at,mode="execution",usdt_fields=fields))
            return dict(fill=x,state=self._state(b,e,pending,final))
        if command=="mark" and e.pos:
            signal=timestamp(p["signal"]);krw=b.balance("upbit","KRW")
            refs=dict(p.get("spot_books",{}))
            for (venue,asset),qty in b.balances.items():
                if qty==0 or (venue,asset) in (("upbit","KRW"),("binance","USDT")):continue
                require(venue=="upbit" and asset in refs,"unpriced spot inventory")
                q=spot_book(self.archive,refs[asset],signal,at)
                require((q.venue,q.symbol)==("upbit",asset+"/KRW"),"wrong spot valuation source")
                n=b.depth.plan(q,"sell",qty,at,signal)[2];require(n>=D(5000),"below executable minimum")
                krw+=n*(D(1)-common_fee("upbit","spot","KRW").rate-EXTRA)
            cap=self.archive.read(p["instrument"]);require(p["instrument"]==e.pos["instrument_ref"],"OKX instrument changed")
            ct=instrument(cap,M,cap.received);q=book(self.archive.read(p["deriv_book"]),ct,signal,at)
            usdt=e.executable_usdt(ct,q,at,signal)+sum((u["amount"] for u in b.pending.values()),ZERO)
            reference=timestamp(p["reference"]) if p.get("reference") else at
            require(timedelta(0)<=at-reference<=timedelta(seconds=5),"evaluation outside actual observation")
            pending[uid]=normalize(dict(reference=reference,mode="valuation",krw=krw,usdt_fields={"nav_usdt":usdt}))
            previous=[z["selection"] for z in final.values() if "selection" in z and timestamp(z["selection"]["candle_close"])<=reference and timestamp(z["selection"]["received"])<=reference]
            prior=max(previous,key=lambda x:timestamp(x["candle_close"])) if previous else None
            provisional=None if prior is None else dict(nav_krw=krw+usdt*dec(prior["fx_krw_usdt"]),source=prior,status="provisional_not_final")
            return dict(nav_krw_component=krw,nav_usdt_component=usdt,fx_status="pending",provisional=provisional,funding_pending=bool(e.tracker.pending(at)),state=self._state(b,e,pending,final))
        return super()._apply(b,e,pending,final,uid,command,p,at)
