"""Non-scored, opportunity-first dynamic OKX 2-2 research adapter.

No actual orders, no official activation, no strategy copying. An admitted
symbol is selected from fresh signals rather than a fixed BTC whitelist.
One shared isolated wallet; per-symbol funding history; no second exposure
or new entry while unresolved settlement/debt exists. Admission evidence
must be preserved and independently reviewed before any future activation.
"""
from datetime import timedelta
from preflight import D,ZERO,require,dec
from dot_okx_public import instrument,book,mark,tiers,funding_schedule,funding,settlement_mark,Contract
from dot_okx_exception_ledger import OKXIsolated,tier_for

class ProductEngine(OKXIsolated):
    def __init__(self,b,market,**kw):
        require(market.endswith("-USDT-SWAP") and market.count("-")==2,"USDT linear swap only")
        super().__init__(b,**kw)
        self.market=market
    def _identity(self,c,q):
        require(isinstance(c,Contract) and c.market==self.market and (q.venue,q.symbol,q.product)==("okx",self.market.removesuffix("-SWAP").replace("-","/"),"linear"),"wrong exact admitted market quote")
    def risk(self,ct,*args,**kw):
        require(ct.market==self.market,"wrong market mark/tier")
        return super().risk(ct,*args,**kw)

class AdaptiveResearch:
    def __init__(self,b,archive):
        self.b=b;self.a=archive;self.e={};self.products={};self.expected={};self.latest={}
    def admit(self,market,instrument_ref,tiers_ref,at,*,normal_fee):
        # Do not assume the nominal common rate if higher actual product fee
        # applies. This adapter uses the already-reviewed .05% fee engine.
        require(dec(normal_fee)==D(".0005"),"unsupported higher/unknown normal fee; needs separate engine")
        ic=self.a.read(instrument_ref);tc=self.a.read(tiers_ref)
        require(timedelta(0)<=at-tc.received<=timedelta(minutes=15),"expired official risk tiers")
        ct=instrument(ic,market,at);table=tiers(tc,market,ct)
        require(market not in self.e or self.e[market].pos is None,"cannot replace position evidence")
        self.products[market]=(ct,table,instrument_ref,tiers_ref)
        self.e.setdefault(market,ProductEngine(self.b,market,self_leverage_cap=D(3)))
        self.expected.setdefault(market,set())
        return dict(market=market,face=ct.face,lot=ct.lot,minimum=ct.minimum,tiers=len(table),instrument=instrument_ref,tier_proof=tiers_ref)
    def due(self,at):
        return [(m,t) for m,items in self.expected.items() for t in sorted(items) if t<=at and t not in self.e[m].funding_done]
    def open(self,market,*,signal,at,book_ref,mark_ref,schedule_ref,side,budget_usdt,leverage,reason):
        require(market in self.products,"unadmitted product")
        require(not self.due(at) and not any(e.pos or e.debt or e.liq_pending or e.settlement_review for e in self.e.values()),"other risk or funding unresolved")
        ct,table,iref,tref=self.products[market]
        require(timedelta(0)<=at-self.a.read(iref).received<=timedelta(minutes=15) and timedelta(0)<=at-self.a.read(tref).received<=timedelta(minutes=15),"expired product evidence")
        q=book(self.a.read(book_ref),ct,signal,at)
        mc=self.a.read(mark_ref);require(mc.requested>signal,"pre-signal mark");mp,mt=mark(mc,market,at)
        sc=self.a.read(schedule_ref);require(sc.requested>signal,"pre-signal funding schedule")
        due,nxt=funding_schedule(sc,market,at)
        levels=q.asks if side==1 else q.bids
        worst=max([mp]+[p for p,z in levels])
        n=ct.floor(min(dec(budget_usdt,positive=True)/worst,sum((z*D(".10") for _,z in levels),ZERO)))
        require(dec(leverage)<=dec(tier_for(table,n)["max_leverage"]),"tier leverage exceeded")
        out=self.e[market].open(ct,table,q,side,n,leverage,mp,mt,signal,at,reason,tref)
        self.expected[market].update((due,nxt));return out
    def reduce(self,market,*,signal,at,book_ref,mark_ref,reason,forced=False):
        require(market in self.e and self.e[market].pos,"no position for requested market")
        ct,t,_,tref=self.products[market];q=book(self.a.read(book_ref),ct,signal,at)
        raw=self.a.read(mark_ref);require(raw.requested>signal,"pre-signal mark");m,mt=mark(raw,market,at)
        return self.e[market].reduce(ct,t,q,m,mt,signal,at,reason,tref,forced=forced)
    def settle(self,market,*,settled,at,history_ref,settlement_mark_ref):
        require(market in self.e and settled in self.expected[market],"unregistered market settlement")
        h=self.a.read(history_ref);actual=[r for t,r in funding(h,market) if t==settled]
        require(len(actual)==1,"missing exact realized funding")
        m=settlement_mark(self.a.read(settlement_mark_ref),market,settled,at)
        return self.e[market].settle_funding(settled,actual[0],m,dict(market=market,history=history_ref,mark=settlement_mark_ref),at)
    def refresh_schedule(self,market,ref,at):
        require(market in self.e and self.e[market].pos,"no position to refresh")
        a,b=funding_schedule(self.a.read(ref),market,at);self.expected[market].update((a,b))
