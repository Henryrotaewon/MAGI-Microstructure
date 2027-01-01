"""Non-scored isolated BTCUSDT PAPER candidate. No order/account APIs.
Shares the existing single PaperLedger cash and depth, never seeds a second wallet.
Not an admission or complete official runtime. The caller must bind each input
to authenticated public raw evidence and persist/replay every accepted command.
"""
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_DOWN
import re
from preflight import D, ZERO, EXTRA, dec, require, age, funding
from durable_spot import normalize
from dot_binance_public import Contract

MARKET="BTCUSDT"
SYMBOL="BTC/USDT"
TAKER=D(".0005")
WALLET=("binance","USDT")
MAX_SELF_LEVERAGE=D("3")  # own conservative cap, not exchange cap
MAX_SELF_NOTIONAL=D("10000")
HOST_LIQ_POLICY="2027-01-01 15:58:47 KST: actual quote priority; next real quote for residual; separate evidenced insurance settlement"

@dataclass(frozen=True)
class Tier:
    lower:D
    upper:D
    max_leverage:D
    mmr:D
    deduction:D

@dataclass(frozen=True)
class TierTable:
    market:str
    checked_at:object
    source:str
    evidence:str
    tiers:tuple
    mmr_fallback:bool=False
    source_kind:str='unverified'
    def __post_init__(self):
        require(self.market==MARKET and self.source.startswith("https://") and self.evidence and self.tiers,"missing tier source")
        lower=ZERO
        prev=None
        for t in self.tiers:
            require(t.lower==lower and t.upper>lower and t.max_leverage>=1 and ZERO<t.mmr<1 and 0<=t.deduction<=t.mmr*lower,"tier geometry")
            if prev:
                require(prev.max_leverage>=t.max_leverage and prev.mmr<=t.mmr,"tier order")
                require(prev.mmr*lower-prev.deduction==t.mmr*lower-t.deduction,"maintenance discontinuity")
            if self.mmr_fallback: require(t.mmr==D(".025") and t.deduction==0,"invalid host fallback")
            prev=t;lower=t.upper
    def at(self,notional):
        n=dec(notional,positive=True)
        for t in self.tiers:
            if t.lower<n<=t.upper:return t
        raise ValueError("notional outside verified tier table")
    def maintenance(self,notional):
        t=self.at(notional)
        return dec(notional)*t.mmr-t.deduction
    def assert_official(self,fixture_mode=False):
        if fixture_mode and self.source_kind=="fixture":return
        require(self.source_kind=="official_screen" and self.source.startswith("https://www.binance.com/") and
                bool(re.fullmatch(r"sha256:[0-9a-f]{64}",self.evidence)),
                "official product-specific leverage-limit evidence required; comparison/fallback cannot authorize leverage")
    def assert_fresh(self,at):
        require(timedelta(0)<=at-self.checked_at<=timedelta(days=1),"tier evidence stale")

class IsolatedBTC:
    def __init__(self,book,*,fixture_mode=False):
        self.fixture_mode=fixture_mode;self.b=book;self.pos=None;self.history=[];self.funding_done={};self.debt=ZERO;self.liq_pending=False;self.settlement_review=[]
    def _wallet(self):
        return self.b.balances.get(WALLET,ZERO)
    def _set_cash(self,v):
        v=dec(v);require(v>=0,"negative Binance wallet")
        self.b.balances[WALLET]=v
    def _identity(self,c,q):
        require(c.market==MARKET and (q.venue,q.symbol,q.product)==("binance",SYMBOL,"linear"),"wrong derivative or quote venue")
    def _side(self,s):
        require(type(s) is int and s in (-1,1),"invalid position side")
    def _amount(self,c,desired,mark):
        return c.quantity(desired,mark)
    def _position(self):
        require(self.pos is not None,"no position")
        return self.pos
    def open(self,c,table,q,side,desired,leverage,mark,mark_at,signal,at,reason):
        self.b._check_time(at);self._identity(c,q);self._side(side)
        require(self.pos is None and not self.liq_pending and self.debt==0 and not self.settlement_review,"existing position or unresolved liability")
        require(isinstance(reason,str) and reason,"strategy reason required")
        table.assert_official(self.fixture_mode);table.assert_fresh(at);age(at,mark_at);m=dec(mark,positive=True);lev=dec(leverage,positive=True)
        qty=self._amount(c,desired,m)
        plan=self.b.depth.plan(q,"buy" if side==1 else "sell",qty,at,signal)
        n=plan[2];entry=n/qty;t=table.at(max(n,qty*m))
        require(n>=c.min_notional and n<=MAX_SELF_NOTIONAL and qty*m<=MAX_SELF_NOTIONAL and lev==lev.to_integral_value() and 1<=lev<=min(t.max_leverage,MAX_SELF_LEVERAGE),"notional/leverage gate")
        margin=n/lev;cost=n*(TAKER+EXTRA)
        require(margin+side*qty*(m-entry)>table.maintenance(qty*m),"immediate maintenance breach")
        require(self._wallet()>=margin+cost,"insufficient arrived USDT collateral")
        self._set_cash(self._wallet()-margin-cost);self.b.depth.commit(plan)
        self.pos=dict(side=side,qty=qty,entry=entry,margin=margin,lev=lev,opened=at,tier_evidence=table.evidence,tier_source=table.source)
        self.history.append((at,side,qty))
        result=dict(kind="open",qty=qty,vwap=entry,notional=n,initial_margin=margin,
                    taker=n*TAKER,extra=n*EXTRA,levels=plan[3],mark=m,mark_at=mark_at,tier=t.__dict__,source=table.source,
                    tier_checked_at=table.checked_at,tier_evidence=table.evidence,
                    mmr_fallback=table.mmr_fallback,quote_id=q.update_id,quote_at=q.venue_at,received=q.receipt,signal=signal,at=at,reason=reason)
        self.b._record("derivative_open",at,**{k:v for k,v in result.items() if k not in ("at","kind")});return result
    def risk(self,table,mark,mark_at,at):
        p=self._position();table.assert_official(self.fixture_mode);require((p["tier_evidence"],p["tier_source"])==(table.evidence,table.source),"position tier evidence changed");age(at,mark_at);mark=dec(mark,positive=True)
        equity=p["margin"]+p["side"]*p["qty"]*(mark-p["entry"])
        mm=table.maintenance(p["qty"]*mark)
        return dict(equity=equity,maintenance=mm,trigger=equity<=mm,
                    mark=mark,mark_at=mark_at,qty=p["qty"])
    def _available(self,c,q,side,qty,at,signal):
        q.validate(at,signal)
        prior=self.b.depth.current.get((q.venue,q.symbol,q.product))
        used=prior[1] if prior and prior[0].update_id==q.update_id else {}
        levels=q.bids if side=="sell" else q.asks
        budget=sum((max(ZERO,z*D(".10")-used.get((side,p),ZERO)) for p,z in levels),ZERO)
        maximum=min(qty,budget,c.max_qty)
        return (maximum/c.market_step).to_integral_value(rounding=ROUND_DOWN)*c.market_step
    def reduce(self,c,table,q,mark,mark_at,signal,at,reason,*,desired=None,forced=False):
        self.b._check_time(at);self._identity(c,q);p=self._position()
        r=self.risk(table,mark,mark_at,at)
        require(not forced or r["trigger"] or self.liq_pending,"liquidation not triggered")
        require(forced or not self.liq_pending,"liquidation path pending")
        require(isinstance(reason,str) and reason,"missing exit reason")
        side="sell" if p["side"]==1 else "buy"
        qty=p["qty"] if desired is None else min(p["qty"],dec(desired,positive=True))
        qty=self._available(c,q,side,qty,at,signal)
        require(qty>=c.min_qty,"no executable reduction depth")
        plan=self.b.depth.plan(q,side,qty,at,signal);n=plan[2]
        pnl=p["side"]*(n-p["entry"]*qty)
        standard=n*TAKER;extra=n*EXTRA
        remains=p["qty"]-qty;released=p["margin"]*qty/p["qty"]
        before_clearance=released+pnl-standard-extra
        quoted_clearance=n*c.liquidation_fee if forced else ZERO
        # Binance's official protocol exempts bankrupt positions from its
        # clearance fee. A fully executed position already insolvent before
        # that fee is demonstrably bankrupt. Do not charge a fictitious fee.
        # A partial/fee-induced bankruptcy is not settled on an assumed
        # insurance price; preserve the provisional calculation for review.
        clear_waived=bool(forced and remains==0 and before_clearance-self.debt<ZERO)
        clearance=ZERO if clear_waived else quoted_clearance
        total=pnl-standard-extra-clearance
        remaining_margin=p["margin"]-released
        net=released+total;credit=max(ZERO,net)
        deficit=max(ZERO,-net);insurance=ZERO
        if forced and credit and self.debt:
            repayment=min(credit,self.debt);self.debt-=repayment;credit-=repayment
        if forced and remains and credit:
            # Keep collateral locked through the arena's continued liquidation.
            remaining_margin+=credit;credit=ZERO
        if deficit:
            require(forced,"ordinary reduction would create isolated deficit")
            absorb=min(deficit,remaining_margin);remaining_margin-=absorb;deficit-=absorb
            # Do not fabricate an insurance settlement for a still-open remainder.
            if deficit and remains:
                self.debt+=deficit
            elif deficit:
                insurance=deficit
        self._set_cash(self._wallet()+credit);self.b.depth.commit(plan)
        self.history.append((at,p["side"],-qty))
        self.pos=None if remains==0 else dict(p,qty=remains,margin=remaining_margin)
        self.liq_pending=bool(forced and remains)
        # Venue bankruptcy/insurance and arena real-depth restrictions need
        # reconciliation. Retain all actual fills, but never certify score
        # or admit new risk while a liquidation result is unconfirmed.
        if forced:
            if remains or insurance or self.debt or clear_waived or (before_clearance>=0 and before_clearance<quoted_clearance):
                self.settlement_review.append(normalize(dict(at=at,quote=q.update_id,filled=qty,remaining=remains,
                    fee_candidate=quoted_clearance,fee_applied=clearance,fee_waived=clear_waived,
                    insurance_deficit_candidate=insurance,debt=self.debt,policy=HOST_LIQ_POLICY,
                    reason="partial, insurance, or clearing reconciliation pending")))
            else:
                # Actual quotes fully executed and no unproved insurance
                # amount remains: no missing settlement to invent.
                self.settlement_review=[]
        result=dict(kind="liquidation_ioc" if forced else "reduce",qty=qty,remaining=remains,
                    vwap=n/qty,notional=n,pnl=pnl,taker=standard,extra=extra,clearance_fee=clearance,clearance_fee_candidate=quoted_clearance,clearance_waived=clear_waived,
                    released_margin=released,cash_credit=credit,unresolved_deficit=self.debt,
                    insurance_deficit_candidate=insurance,remaining_margin=remaining_margin,
                    risk=r,quote_id=q.update_id,quote_at=q.venue_at,received=q.receipt,signal=signal,at=at,
                    levels=plan[3],reason=reason,requires_review=bool(self.settlement_review))
        if forced:result["liquidation_policy"]=HOST_LIQ_POLICY
        self.b._record(result["kind"],at,**{k:v for k,v in result.items() if k not in ("at","kind")});return result
    def settle_funding(self,settled,rate,settlement_mark,evidence,at):
        self.b._check_time(at)
        require(settled<=at and evidence,"future or missing funding proof")
        require(settled not in self.funding_done,"duplicate funding")
        # Binance settlement is timestamped by the official realized history;
        # position changes at exactly that instant are deliberately ambiguous.
        require(all(t!=settled for t,_,_ in self.history),"funding boundary ambiguity")
        signed=sum((s*q for t,s,q in self.history if t<settled),ZERO)
        amount=ZERO if not signed else funding(1 if signed>0 else -1,abs(signed),settlement_mark,rate)
        if amount>=0:
            repay=min(self.debt,amount);self.debt-=repay;self._set_cash(self._wallet()+amount-repay)
        else:
            need=-amount;use=min(need,self._wallet());self._set_cash(self._wallet()-use);need-=use
            # Only use margin from the same still-open position that held the
            # obligation. Never take a later unrelated position's margin.
            if self.pos and self.pos["opened"]<settled:
                use=min(need,self.pos["margin"]);self.pos["margin"]-=use;need-=use
            self.debt+=need
        out=dict(settled=settled,at=at,signed_qty=signed,realized_rate=dec(rate),settlement_mark=dec(settlement_mark),amount=amount,evidence=evidence,debt=self.debt)
        self.funding_done[settled]=out
        self.b._record("derivative_funding",at,**{k:v for k,v in out.items() if k!="at"})
        return out
    def executable_usdt(self,c,q,at,signal):
        # Do not mutate depth for hypothetical liquidation. Residual below min
        # or insufficient executable depth is an explicit blocked NAV.
        p=self.pos;cash=self._wallet()
        require(self.debt==0 and not self.liq_pending and not self.settlement_review,"unresolved liquidation/funding liability")
        if p is None:return cash
        self._identity(c,q);side="sell" if p["side"]==1 else "buy"
        plan=self.b.depth.plan(q,side,p["qty"],at,signal);n=plan[2]
        return cash+max(ZERO,p["margin"]+p["side"]*(n-p["entry"]*p["qty"])-n*(TAKER+EXTRA))
    def snapshot(self):
        out=dict(position=self.pos,history=self.history,funding=list(self.funding_done.values()),
                 debt=self.debt,liquidation_pending=self.liq_pending,binance_usdt=self._wallet())
        if self.settlement_review:out["settlement_review"]=self.settlement_review
        return normalize(out)
