"""Candidate 2-2 exception: recorded Binance futures, OKX-only market economics.
Single isolated USDT wallet, actual post-signal order books; no accounts/orders.
The only Binance inputs are normal taker fee and nominal recording venue.
"""
from decimal import ROUND_DOWN
from datetime import timedelta
from preflight import D,ZERO,EXTRA,require,dec,age,funding
from durable_spot import normalize
from dot_okx_public import Contract
M="BTC-USDT-SWAP";SYMBOL="BTC/USDT";WALLET=("binance","USDT")
NORMAL=D(".0005");OKX_LIQ_TAKER=D(".0005")
MAX_SELF_LEV=D(2);MAX_SELF_NOTIONAL=D(10000)
FEE_SOURCE="https://www.okx.com/help/advance-notice-spot-and-futures-trading-taker-fee"
LIQ_SOURCE="https://www.okx.com/help/v-tiered-maintenance-margin-ratio-rules"
PROCESS_SOURCE="https://www.okx.com/en-gb/help/forced-liquidation-faq"
def tier_for(rows,n):
    n=dec(n,positive=True)
    # In a shared endpoint boundary choose the earlier tier for the exact
    # upper limit; lot-sized gaps contain no executable contract quantity.
    for t in rows:
        if dec(t["min_contracts"])<=n<=dec(t["max_contracts"]):return t
    require(False,"contract count outside verified OKX tiers")
def floor_n(n,lot):return (n/lot).to_integral_value(rounding=ROUND_DOWN)*lot
class OKXIsolated:
    def __init__(self,b,*,fixture_mode=False,self_leverage_cap=MAX_SELF_LEV):
        self.self_leverage_cap=dec(self_leverage_cap,positive=True);require(self.self_leverage_cap in (D(2),D(3)),"unknown self leverage cap")
        self.b=b;self.fixture_mode=fixture_mode;self.pos=None;self.history=[];self.funding_done={};self.debt=ZERO;self.liq_pending=False;self.settlement_review=[];self.settlement_evidence=[]
    def _wallet(self):return self.b.balances.get(WALLET,ZERO)
    def _set_cash(self,n):
        require(n>=0,"negative collateral");self.b.balances[WALLET]=n
    def _identity(self,c,q):
        require(isinstance(c,Contract) and c.market==M and (q.venue,q.symbol,q.product)==("okx",SYMBOL,"linear"),"OKX-only contract and quote")
    @staticmethod
    def _common(q,signal,at,n,ct):
        return dict(recorded_venue="binance",price_venue="okx",contract=ct.market,contracts=n,face=ct.face,
                    qty=n*ct.face,quote_id=q.update_id,quote_at=q.venue_at,received=q.receipt,signal=signal,at=at)
    def _threshold(self,ct,rows,n,mark):
        t=tier_for(rows,n)
        notional=n*ct.face*mark;mm=notional*dec(t["mmr"]);fee=notional*OKX_LIQ_TAKER
        return t,mm,fee
    def open(self,ct,rows,q,side,contracts,lev,mark,mark_at,signal,at,reason,proof):
        self.b._check_time(at);self._identity(ct,q);require(type(side) is int and side in (-1,1),"position direction")
        require(not self.pos and not self.liq_pending and not self.settlement_review and not self.debt,"open or unresolved position")
        require(proof and reason,"missing tier/decision evidence");age(at,mark_at);mark=dec(mark,positive=True);lev=dec(lev,positive=True)
        n=floor_n(dec(contracts,positive=True),ct.lot);require(n>=ct.minimum,"minimum contract")
        t,mm,liqfee=self._threshold(ct,rows,n,mark)
        require(lev<=min(dec(t["max_leverage"]),self.self_leverage_cap) and lev>=1 and lev==lev.to_integral_value(),"exchange/self leverage limit")
        plan=self.b.depth.plan(q,"buy" if side==1 else "sell",n*ct.face,at,signal)
        notional=plan[2];entry=notional/(n*ct.face);require(max(notional,n*ct.face*mark)<=MAX_SELF_NOTIONAL,"self notional cap")
        margin=max(notional/lev,notional*dec(t["imr"]));cost=notional*(NORMAL+EXTRA)
        require(margin+side*n*ct.face*(mark-entry)>mm+liqfee,"immediate maintenance breach")
        require(self._wallet()>=margin+cost,"insufficient transferred collateral")
        self._set_cash(self._wallet()-margin-cost);self.b.depth.commit(plan)
        self.pos=dict(side=side,contracts=n,qty=n*ct.face,face=ct.face,entry=entry,margin=margin,lev=lev,opened=at,tier_proof=proof)
        self.history.append((at,side,n*ct.face))
        out=dict(self._common(q,signal,at,n,ct),kind="open",vwap=entry,notional=notional,initial_margin=margin,taker=notional*NORMAL,
                 extra=notional*EXTRA,mark=mark,mark_at=mark_at,tier=t,tier_proof=proof,levels=plan[3],reason=reason)
        self.b._record("okx_exception_open",at,**{k:v for k,v in out.items() if k not in ("at","kind")});return out
    def risk(self,ct,rows,mark,mark_at,at,proof):
        p=self.pos;require(p and proof==p["tier_proof"] and ct.face==p["face"],"position evidence changed")
        age(at,mark_at);m=dec(mark,positive=True);t,mm,fee=self._threshold(ct,rows,p["contracts"],m)
        eq=p["margin"]+p["side"]*p["qty"]*(m-p["entry"])
        return dict(equity=eq,maintenance=mm,liquidation_taker_reserve=fee,trigger=eq<=mm+fee,tier=t,mark=m,mark_at=mark_at)
    def _depth_contracts(self,ct,q,side,target,at,signal):
        q.validate(at,signal);prior=self.b.depth.current.get((q.venue,q.symbol,q.product));used=prior[1] if prior and prior[0].update_id==q.update_id else {}
        levels=q.bids if side=="sell" else q.asks
        avail=sum((max(ZERO,z*D(".10")-used.get((side,p),ZERO)) for p,z in levels),ZERO)/ct.face
        return floor_n(min(target,avail),ct.lot)
    def reduce(self,ct,rows,q,mark,mark_at,signal,at,reason,proof,*,desired=None,forced=False):
        self.b._check_time(at);self._identity(ct,q);p=self.pos
        rr=self.risk(ct,rows,mark,mark_at,at,proof);require(reason,"missing exit reason")
        require(not forced or rr["trigger"] or self.liq_pending,"liquidation not triggered")
        require(forced or not self.liq_pending,"forced reduction still pending")
        side="sell" if p["side"]==1 else "buy"
        if forced:
            # OKX futures tier 1/2 full; tier >=3 reduce two tiers per step.
            # Continue only the planned tier step when depth is insufficient.
            before_tier=rr["tier"]["tier"]
            planned=p.get("liq_remaining_target")
            if planned is None:
                target_remain=ZERO if before_tier<=2 else dec(rows[before_tier-3]["max_contracts"])
                planned=max(ZERO,p["contracts"]-target_remain)
            target=planned
        else:target=p["contracts"] if desired is None else min(p["contracts"],dec(desired,positive=True))
        n=self._depth_contracts(ct,q,side,target,at,signal);require(n>=ct.minimum,"no executable reduction at depth limit")
        qty=n*ct.face;plan=self.b.depth.plan(q,side,qty,at,signal);notional=plan[2];pnl=p["side"]*(notional-p["entry"]*qty)
        taker=notional*(OKX_LIQ_TAKER if forced else NORMAL)
        extra=notional*EXTRA
        # OKX publishes U-margined clearance as face × qty contracts × mark
        # × tier MMR. For an ambiguous tier transition use the higher current
        # tier rate, explicitly conservative and reviewable.
        clearance=qty*rr["mark"]*dec(rr["tier"]["mmr"]) if forced else ZERO
        remains=p["contracts"]-n;release=p["margin"]*n/p["contracts"]
        rest_margin=p["margin"]-release;net=release+pnl-taker-extra-clearance
        credit=max(ZERO,net);deficit=max(ZERO,-net);insurance=ZERO
        if deficit:
            require(forced,"ordinary reduce would exceed isolated margin")
            absorbed=min(deficit,rest_margin);rest_margin-=absorbed;deficit-=absorbed
            if deficit and remains:self.debt+=deficit
            elif deficit:insurance=deficit
        if credit and self.debt:
            repaid=min(credit,self.debt);self.debt-=repaid;credit-=repaid
        if forced and remains:
            rest_margin+=credit;credit=ZERO
        self._set_cash(self._wallet()+credit);self.b.depth.commit(plan)
        self.history.append((at,p["side"],-qty))
        self.pos=None if not remains else dict(p,contracts=remains,qty=remains*ct.face,margin=rest_margin)
        self.liq_pending=False
        if forced and remains:
            left=target-n
            newtier,mm,fee=self._threshold(ct,rows,remains,rr["mark"])
            eq=rest_margin+p["side"]*remains*ct.face*(rr["mark"]-p["entry"])
            if left>0:
                self.pos["liq_remaining_target"]=left;self.liq_pending=True
            else:
                self.pos.pop("liq_remaining_target",None)
                self.liq_pending=eq<=mm+fee
        if forced and (insurance or self.debt):
            rec=normalize(dict(at=at,insurance_deficit_candidate=insurance,debt=self.debt,source=LIQ_SOURCE,
                               position_closed=not bool(remains),settlement_basis="OKX isolated position; no negative wallet or fictitious insurance credit"))
            self.settlement_evidence.append(rec)
            # A completed isolated position with no remaining debt is flat,
            # even when the loss exhausted collateral. Retain the deficit
            # as an audit item; do not credit insurance funds or block NAV.
            if remains or self.debt:self.settlement_review.append(rec)
        if not self.pos and self.debt==0:
            self.settlement_review=[]
        out=dict(self._common(q,signal,at,n,ct),kind="forced" if forced else "reduce",vwap=notional/qty,notional=notional,pnl=pnl,taker=taker,extra=extra,
                 clearance_fee=clearance,clearance_source=LIQ_SOURCE,liquidation_taker_rate=OKX_LIQ_TAKER,
                 normal_fee_source="arena 2-2 Binance",remaining_contracts=remains,remaining_margin=rest_margin,
                 cash_credit=credit,insurance_deficit_candidate=insurance,debt=self.debt,requires_review=bool(self.settlement_review),risk=rr,levels=plan[3],reason=reason)
        self.b._record("okx_exception_"+out["kind"],at,**{k:v for k,v in out.items() if k not in ("at","kind")});return out
    def settle_funding(self,settled,rate,settlement_mark,evidence,at):
        self.b._check_time(at);require(settled<=at and evidence and settled not in self.funding_done,"invalid/duplicate funding")
        require(all(t!=settled for t,_,_ in self.history),"funding boundary ambiguity")
        signed=sum((s*q for t,s,q in self.history if t<settled),ZERO)
        amount=ZERO if not signed else funding(1 if signed>0 else -1,abs(signed),settlement_mark,rate)
        if amount>=0:
            repay=min(self.debt,amount);self.debt-=repay;self._set_cash(self._wallet()+amount-repay)
        else:
            need=-amount;use=min(need,self._wallet());self._set_cash(self._wallet()-use);need-=use
            if self.pos and self.pos["opened"]<settled:
                use=min(need,self.pos["margin"]);self.pos["margin"]-=use;need-=use
            self.debt+=need
        out=dict(recorded_venue="binance",price_venue="okx",settled=settled,at=at,signed_qty=signed,realized_rate=dec(rate),settlement_mark=dec(settlement_mark),amount=amount,evidence=evidence,debt=self.debt)
        if not self.pos and self.debt==0:self.settlement_review=[]
        self.funding_done[settled]=out;self.b._record("okx_exception_funding",at,**{k:v for k,v in out.items() if k!="at"});return out
    def executable_usdt(self,ct,q,at,signal):
        require(not self.debt and not self.liq_pending and not self.settlement_review,"unresolved liability")
        p=self.pos
        if not p:return self._wallet()
        self._identity(ct,q);side="sell" if p["side"]==1 else "buy"
        notional=self.b.depth.plan(q,side,p["qty"],at,signal)[2]
        return self._wallet()+max(ZERO,p["margin"]+p["side"]*(notional-p["entry"]*p["qty"])-notional*(NORMAL+EXTRA))
    def snapshot(self):
        out=dict(position=self.pos,history=self.history,funding=list(self.funding_done.values()),debt=self.debt,liquidation_pending=self.liq_pending,binance_usdt=self._wallet(),price_venue="okx",recorded_venue="binance")
        if self.settlement_review:out["settlement_review"]=self.settlement_review
        if self.settlement_evidence:out["settlement_evidence"]=self.settlement_evidence
        return normalize(out)
