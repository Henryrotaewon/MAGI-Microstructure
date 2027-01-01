"""Active BTC PAPER pilot: actual approved public data, one durable funding
cycle, real 15-minute model lock, actual post-signal quote and OKX execution.
No real trading API, no account keys. Existing independent risk/FX/funding.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import ROUND_DOWN
from preflight import D,ZERO,require,Blocked
from durable_spot import timestamp
from dot_active_pilot_signal import ID,M,MAX_SIGNAL,cutoff_of,signal_id,capture as capture_signal
from dot_active_pilot_policy import validate_pilot,spot_exposed,opening_allowed,LEVERAGE,risk_profile,spot_exit_reason as spot_reason,futures_exit_reason as future_reason
from dot_okx_exception_supervisor import OKXSupervisor
from dot_okx_public import instrument,book,tiers,mark,funding_schedule
from dot_public_capture import FX_MARKET,book as spot_book
from dot_forward_probe import quantity_for_cash
from dot_upbit_route_status import capture as capture_route,read as read_route

def balance(s,v,a):
    return sum((D(q) for v0,a0,q in s["spot"]["balances"] if v0==v and a0==a),ZERO)
def contracts_for(cap,wallet,fx,ct,q,mp,side,leverage=LEVERAGE):
    """Worst displayed price and 10% available depth bound; floor contract lot.
    Engine independently enforces actual unused depth, fees, mark and tier.
    """
    require(side in (-1,1) and cap>0 and wallet>0 and fx>0,"bad active sizing")
    levels=q.asks if side==1 else q.bids
    worst=max([mp]+[p for p,_ in levels])
    notional=min(cap/fx,wallet/(D(1)/leverage+D(".001")))
    qty=min(notional/worst,sum((z*D(".10") for _,z in levels),ZERO))
    return ct.floor(qty)
class ActivePilotSupervisor(OKXSupervisor):
    def __init__(self,r,*,signal_capture=capture_signal,route_capture=capture_route,**kw):
        require(r.pilot_enabled,"unauthorized active pilot")
        self.cfg=r.pilot_activation["pilot"];self.profile=risk_profile(self.cfg)
        self.signal_capture=signal_capture;self.route_capture=route_capture;self.last_funding_attempt=None;self.last_signal_attempt=None
        super().__init__(r,**kw)
        r.runtime_clock=self.clock
    def _spot_entry_allowed(self):
        # Preserve old spot risk exits, not overlapping new directional risk.
        return False
    def spot_step(self):
        # Original spot risk logic only for a legacy holding preserved at
        # cutover; active spot positions have their own risk worker.
        s=self.j.status(self.clock())["state"]
        if s["pilot"].get("spot_pos"):return "pilot spot risk owns exit"
        if not spot_exposed(s["spot"]["balances"]):return "no legacy spot holding"
        return super().spot_step()
    def _safe_new(self,d):
        s=d["state"]
        return (not d["due"] and not d["obligations"] and not s["pending_fx"] and
                not spot_exposed(s["spot"]["balances"]) and d["pilot_limits"]["ready"] and
                self.remote_entry_guard())
    def _cap(self,k):
        ref=self.capture(self.j.archive,"okx",k,M);c=self.j.archive.read(ref)
        require(c.status not in (403,451),"OKX access denied; stop, no bypass")
        return ref
    def _fresh(self,signal,iref):
        with ThreadPoolExecutor(max_workers=2) as ex:
            fm=ex.submit(self._cap,"mark");fq=ex.submit(self._cap,"swap_book");mr,qr=fm.result(),fq.result()
        at=self.clock();cap=self.j.archive.read(iref);ct=instrument(cap,M,cap.received)
        q=book(self.j.archive.read(qr),ct,signal,at);mp,mt=mark(self.j.archive.read(mr),M,at)
        return mr,qr,q,mp,ct
    def pilot_step(self):
        at=self.clock();w=self.j.window
        if at>=w.ends:return "round ended"
        d=self.j.status(at);s=d["state"];p=s["pilot"];limits=d["pilot_limits"]
        # Arrival is not new risk, remains independent of funding/FX.
        if p["transfer"] and not p["arrival"]:
            if at>=timestamp(p["transfer"]["arrival"]):
                if not self.remote_entry_guard():return "arrival awaits verified prefix"
                return self.j.submit("pilot-capital-arrival","portfolio_arrival",
                    dict(transfer_id="pilot-capital-transfer",evidence="host_common_15min_model_shadow_only"),self.clock(),expected=d["head"])[0]
            return "15-minute collateral lock"
        if at>=w.ends-timedelta(minutes=30) and not p["arrival"]:return "too late to allocate collateral"
        # One-time capital allocation. No topup, no overlapping spot holdings.
        if not p["buy"] or not p["transfer"]:
            if self.last_funding_attempt and at-self.last_funding_attempt<timedelta(seconds=15):return "funding retry cooldown"
            if not self._safe_new(d):return "funding prerequisites"
            self.last_funding_attempt=at;validate_pilot(self.cfg,at,route_current=True)
            proof={}
            if self.profile.id=="target100-v2":
                ref=self.route_capture(self.j.root/"pilot_candles")
                read_route(self.j.root/"pilot_candles",ref,self.clock())
                proof["withdrawal_status"]=ref
            if not p["buy"]:
                sig=self.clock();ref=self.capture(self.j.archive,"upbit","book",FX_MARKET)
                q=spot_book(self.j.archive,ref,sig,self.clock())
                budget=min(limits["margin_cap"],balance(s,"upbit","KRW"))
                require(budget>D(5000),"pilot collateral insufficient")
                qty=quantity_for_cash(q,budget)
                return self.j.submit("pilot-capital-buy","portfolio_buy_usdt",dict(signal=sig,book=ref,qty=qty,**proof),self.clock(),expected=d["head"])[0]
            qty=balance(s,"upbit","USDT");require(qty>0,"pilot collateral not acquired")
            return self.j.submit("pilot-capital-transfer","portfolio_transfer",dict(src="upbit",dest="binance",asset="USDT",network="TRC20",qty=qty,evidence=self.cfg["route_evidence"],**proof),self.clock(),expected=d["head"])[0]
        # Collect every timely quarter-hour decision after arrival; no need
        # to block protective exits if capture/FX fail.
        cutoff=cutoff_of(at);sid=signal_id(cutoff)
        if at>cutoff+MAX_SIGNAL:return "await next quarter-hour"
        latest=p["latest"]
        if sid not in d["ids"]:
            if self.last_signal_attempt and at-self.last_signal_attempt<timedelta(seconds=12):return "signal retry cooldown"
            if d["due"] or d["obligations"]:return "scheduled or fill valuation first"
            self.last_signal_attempt=at;refs=self.signal_capture(self.j.root/"pilot_candles",cutoff)
            return self.j.submit(sid,"portfolio_pilot_signal",dict(cutoff=cutoff,refs=refs),self.clock(),expected=d["head"])[0]
        if s["derivative"]["position"] or p.get("spot_pos"):return "position risk worker owns exits"
        if not latest or latest["id"]!=sid or latest["side"]==0:return "no aligned directional signal"
        if "pilot-open:"+sid in d["ids"] or "pilot-spot-open:"+sid in d["ids"]:return "signal already traded"
        if not opening_allowed(p["opens"],p["last_exit"],at,self.profile) or at>=w.ends-timedelta(minutes=15):return "cooldown or close boundary"
        if not self._safe_new(d):return "new risk blocked"
        if latest["product"]=="spot":
            sig=self.clock();ref=self.capture(self.j.archive,"upbit","book",latest["symbol"])
            q=spot_book(self.j.archive,ref,sig,self.clock());budget=min(limits["spot_cap"],balance(s,"upbit","KRW"))
            require(budget>D(5000),"pilot spot cash insufficient")
            qty=quantity_for_cash(q,budget)
            return self.j.submit("pilot-spot-open:"+sid,"portfolio_spot_fill",
                dict(signal=sig,book=ref,qty=qty,side="buy",reason="pilot-spot:"+sid,risk_reduction=False),
                self.clock(),expected=d["head"])[0]
        require(latest["product"]=="linear","unsupported pilot route")
        # Fresh official contract, tier and funding schedule, no stale cache.
        with ThreadPoolExecutor(max_workers=3) as ex:
            fi=ex.submit(self._cap,"instrument");ft=ex.submit(self._cap,"tiers");ff=ex.submit(self._cap,"funding_schedule")
            iref,tref,fref=fi.result(),ft.result(),ff.result()
        at=self.clock();ct=instrument(self.j.archive.read(iref),M,at);table=tiers(self.j.archive.read(tref),M,ct)
        require(table[0]["max_leverage"]>=self.profile.leverage,"approved leverage not allowed by verified OKX tier")
        funding_schedule(self.j.archive.read(fref),M,at)
        sig=self.clock();mr,qr,q,mp,ct=self._fresh(sig,iref)
        n=contracts_for(limits["notional_cap"],D(s["derivative"]["binance_usdt"]),limits["fx"],ct,q,mp,latest["side"],self.profile.leverage)
        return self.j.submit("pilot-open:"+sid,"portfolio_open",dict(signal=sig,mark=mr,book=qr,instrument=iref,tiers=tref,schedule=fref,side=latest["side"],contracts=n,leverage=self.profile.leverage,reason="pilot:"+sid),self.clock(),expected=d["head"])[0]
    def risk_step(self):
        d=self.j.status(self.clock());s=d["state"];p=s["pilot"].get("spot_pos")
        if not p:return super().risk_step()
        # No funding or valuation dependency on spot protective reduction.
        sig=self.clock();ref=self.capture(self.j.archive,"upbit","book",p["market"]);at=self.clock()
        q=spot_book(self.j.archive,ref,sig,at);bid=q.bids[0][0]
        reason=self.spot_exit_reason(d,p,bid,at)
        if not reason:return "pilot spot holding"
        qty=min(D(p["qty"]),sum((z*D(".10") for _,z in q.bids),ZERO)).quantize(D(".00000001"),rounding=ROUND_DOWN)
        require(qty>0,"no executable spot reduction depth")
        return self.j.submit(self._id("pilot-spot-reduce"),"portfolio_spot_fill",
            dict(signal=sig,book=ref,qty=qty,side="sell",reason=reason,risk_reduction=True),at,expected=d["head"])[0]
    def spot_exit_reason(self,d,p,bid,at):
        s=d["state"]
        return spot_reason(s["pilot"],p,bid,at,self.j.window.ends,d["pilot_limits"],balance(s,"upbit","KRW"),D(s["derivative"]["binance_usdt"]),self.profile)
    def ordinary_exit_reason(self,d,p,mp,at):
        s=d["state"]
        return future_reason(s["pilot"],p,mp,at,self.j.window.ends,d["pilot_limits"],balance(s,"upbit","KRW"),D(s["derivative"]["binance_usdt"]),self.profile)
