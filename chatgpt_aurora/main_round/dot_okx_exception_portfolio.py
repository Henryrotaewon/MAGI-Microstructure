"""Isolated PAPER 2-2 candidate. Reuses the verified original cash prefix;
OKX contract, tier, marks, quotes, funding, forced settlement are separate.
Only normal market fee and nominal wallet/venue are Binance. No real requests.
"""
from datetime import timedelta
from pathlib import Path
import json
from preflight import require,D,ZERO,dec,age,EXTRA
from durable_spot import timestamp,normalize,state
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
    @property
    def pilot_activation(self):
        if self.fixture_mode and self.meta.get("pilot_fixture") is not None:
            require(not self.meta.get("host_activation"),"fixture cannot override host approval")
            return self.meta["pilot_fixture"]
        return self.meta.get("host_activation",{})
    @property
    def pilot_enabled(self):
        from dot_active_pilot_policy import policy_enabled
        return policy_enabled({"host_activation":self.pilot_activation})
    def _engine(self,b):
        from dot_active_pilot_policy import risk_profile
        cap=risk_profile(self.pilot_activation["pilot"]).leverage if self.pilot_enabled else D(2)
        e=OKXIsolated(b,fixture_mode=self.fixture_mode,self_leverage_cap=cap);e.tracker=Schedule()
        e.pilot=dict(signals={},latest=None,buy=None,transfer=None,arrival=False,opens=[],last_exit=None,exit_pending=None,spot_pos=None,samples=[],observations={})
        return e
    def _after_legacy_prefix(self,e,rows):
        if not self.pilot_enabled:return
        # The legacy replay has already verified all economic rows and
        # pending FX. Use the exact settled FX attached to each prior mark.
        resolved={}
        for row in rows:
            p=row["body"]["payload"];o=p.get("output",{})
            if p["command"] in ("valuation_fx_poll","fx_settle") and o.get("fx_status","final")=="final" and o.get("fx_krw_usdt") is not None:
                resolved[o["target"]]=o["fx_krw_usdt"]
        for row in rows:
            p=row["body"]["payload"];o=p.get("output",{})
            if p["command"] not in ("snapshot","fill"):continue
            x=o if p["command"]=="snapshot" else o["post_fill"]
            if x.get("nav_krw") is not None:
                e.pilot["samples"].append(dict(at=x["slot"] if p["command"]=="snapshot" else x["observed"],nav_krw=x["nav_krw"],fx=x.get("fx_krw_usdt") or resolved.get(p["id"]),provisional=False))
    def _state(self,b,e,pending,final):
        out=super()._state(b,e,pending,final)
        if self.pilot_enabled:
            # Internal state is reconstructed exclusively from the immutable
            # ledger, not an auxiliary mutable state file.
            a=e.pilot
            out["pilot"]=normalize({k:a[k] for k in ("latest","buy","transfer","arrival","opens","last_exit","exit_pending","spot_pos")})
        return out
    def _kind(self,cmd):
        if cmd=="portfolio_pilot_signal":return "strategy_change"
        return super()._kind(cmd)
    def _extension(self,b,e,pending,final,slots,obligations,uid,cmd,p,at):
        if not self.pilot_enabled:return super()._extension(b,e,pending,final,slots,obligations,uid,cmd,p,at)
        from dot_active_pilot_signal import ID,signal_id,MAX_SIGNAL,read as read_pilot
        from dot_active_pilot_policy import validate_pilot,baseline_and_limits,spot_exposed,opening_allowed,risk_profile,spot_exit_reason,futures_exit_reason
        a=e.pilot;cfg=self.pilot_activation["pilot"];validate_pilot(cfg,at);profile=risk_profile(cfg)
        require(at>=timestamp(self.pilot_activation["effective_at"]),"pilot before approved effective time")
        if cmd=="portfolio_pilot_signal":
            require(self.window.starts<=at<self.window.ends,"signal outside round")
            cutoff=timestamp(p["cutoff"]);require(uid==signal_id(cutoff),"wrong pilot slot identity")
            require(a["latest"] is None or cutoff>timestamp(a["latest"]["cutoff"]),"repeated/old pilot decision")
            x=read_pilot(self.root/"pilot_candles",p["refs"],cutoff,at)
            x.update(id=uid,cutoff=cutoff,observed=at)
            a["latest"]=normalize(x);a["signals"][uid]=a["latest"]
            return x
        # Guard economic pilot operations while preserving risk/funding/FX.
        new_risk=cmd in ("portfolio_buy_usdt","portfolio_transfer","portfolio_open") or (cmd=="portfolio_spot_fill" and p.get("side")=="buy")
        if new_risk:
            lim=baseline_and_limits(a["samples"],at,self.window.starts,profile)
            require(lim["ready"] and not pending and not obligations and not spot_exposed(state(b)["balances"]),"pilot risk/FX/spot gate")
        if cmd=="portfolio_spot_fill" and p.get("side")=="buy":
            sig=a["latest"];require(a["arrival"] and not a["spot_pos"] and not e.pos and sig and sig["product"]=="spot" and sig["side"]==1
                and p["reason"]=="pilot-spot:"+sig["id"] and uid=="pilot-spot-open:"+sig["id"],"unapproved or mixed pilot spot entry")
            require(timestamp(sig["observed"])<=timestamp(p["signal"])<=at<=timestamp(sig["cutoff"])+MAX_SIGNAL and opening_allowed(a["opens"],a["last_exit"],at,profile),"stale pilot spot signal or cooldown")
            q=spot_book(self.archive,p["book"],timestamp(p["signal"]),at)
            require(q.symbol==sig["symbol"].removeprefix("KRW-")+"/KRW","wrong pilot spot leader")
        if cmd=="portfolio_spot_fill" and p.get("side")=="sell" and a["spot_pos"]:
            require(p.get("risk_reduction") is True and p["reason"].startswith("pilot-spot-exit:"),"pilot spot exit proof absent")
            q=spot_book(self.archive,p["book"],timestamp(p["signal"]),at)
            require(q.symbol==a["spot_pos"]["market"].removeprefix("KRW-")+"/KRW","wrong pilot spot exit")
            require(dec(p["qty"])<=dec(a["spot_pos"]["qty"]),"pilot spot oversell")
            lim=baseline_and_limits(a["samples"],at,self.window.starts,profile)
            expect=spot_exit_reason(a,normalize(a["spot_pos"]),q.bids[0][0],at,self.window.ends,lim,b.balance("upbit","KRW"),e._wallet(),profile)
            require(expect and expect==p["reason"],"pilot spot exit trigger not substantiated")
        if cmd=="portfolio_reduce" and e.pos:
            mp,_=mark(self.archive.read(p["mark"]),M,at)
            lim=baseline_and_limits(a["samples"],at,self.window.starts,profile)
            expect=futures_exit_reason(a,normalize(e.pos),mp,at,self.window.ends,lim,b.balance("upbit","KRW"),e._wallet(),profile)
            require(expect and expect==p["reason"],"pilot futures exit trigger not substantiated")
        if cmd in ("portfolio_buy_usdt","portfolio_transfer") and profile.id=="target100-v2":
            from dot_upbit_route_status import read
            checked=read(self.root/"pilot_candles",p.get("withdrawal_status"),at)
            if cmd=="portfolio_transfer" and a["buy"]:require(checked["requested"]>=timestamp(normalize(a["buy"]["at"])),"withdrawal proof precedes collateral purchase")
        if cmd=="portfolio_buy_usdt":
            validate_pilot(cfg,at,route_current=True)
            require(uid=="pilot-capital-buy" and a["buy"] is None and not e.pos and not b.pending and b.balance("binance","USDT")==ZERO,"duplicate or mixed collateral purchase")
        if cmd=="portfolio_transfer":
            validate_pilot(cfg,at,route_current=True)
            require(uid=="pilot-capital-transfer" and a["buy"] is not None and a["transfer"] is None and not b.pending,"duplicate or unapproved capital transfer")
            require(p["evidence"]==cfg["route_evidence"] and dec(p["qty"])==b.balance("upbit","USDT"),"wrong approved pilot transfer proof or quantity")
        if cmd=="portfolio_arrival":
            require(uid=="pilot-capital-arrival" and a["transfer"] and not a["arrival"] and p["transfer_id"]=="pilot-capital-transfer","wrong/duplicate pilot arrival")
        if cmd=="portfolio_open":
            sig=a["latest"];require(a["arrival"] and sig and p["reason"]=="pilot:"+sig["id"] and uid=="pilot-open:"+sig["id"],"entry not tied to current pilot signal")
            require(sig["strategy"]==ID and sig["product"]=="linear" and sig["symbol"]==M and sig["side"] in (-1,1) and p["side"]==sig["side"] and timestamp(sig["observed"])<=timestamp(p["signal"])<=at<=timestamp(sig["cutoff"])+MAX_SIGNAL,"stale, opposite, or invalid pilot signal")
            require(dec(p["leverage"])<=profile.leverage and opening_allowed(a["opens"],a["last_exit"],at,profile),"pilot leverage/cooldown/daily entry cap")
        out=super()._extension(b,e,pending,final,slots,obligations,uid,cmd,p,at)
        if cmd=="portfolio_buy_usdt":
            gross=dec(out["gross_krw"])+dec(out["cost_krw"]);require(gross<=lim["margin_cap"],"pilot collateral exceeds approved profile cap")
            a["buy"]=dict(id=uid,at=at,total_krw=gross)
        elif cmd=="portfolio_transfer":a["transfer"]=dict(id=uid,arrival=out["transfer"]["arrival"])
        elif cmd=="portfolio_arrival":a["arrival"]=True
        elif cmd=="portfolio_open":
            f=out["fill"];notional=max(dec(f["notional"]),dec(f["qty"])*dec(f["mark"]))
            require(notional*lim["fx"]<=lim["notional_cap"],"pilot exposure exceeds approved profile cap")
            a["opens"].append(at.isoformat())
        elif cmd=="portfolio_spot_fill" and p["side"]=="buy":
            gross=dec(out["gross_krw"]);cost=dec(out["cost_krw"]);require(gross+cost<=lim["spot_cap"],"pilot spot allocation exceeds approved profile cap")
            qty=dec(p["qty"],positive=True)
            a["spot_pos"]=dict(market=a["latest"]["symbol"],qty=qty,entry=gross/qty,opened=at,exit_pending=None)
            a["opens"].append(at.isoformat())
        elif cmd=="portfolio_spot_fill" and p["side"]=="sell" and a["spot_pos"]:
            rem=dec(a["spot_pos"]["qty"])-dec(p["qty"])
            if rem==ZERO:a["spot_pos"]=None;a["last_exit"]=at.isoformat()
            else:a["spot_pos"]["qty"]=rem;a["spot_pos"]["exit_pending"]=p["reason"]
        elif cmd in ("portfolio_reduce","portfolio_forced"):
            if e.pos is None:a["last_exit"]=at.isoformat();a["exit_pending"]=None
            else:a["exit_pending"]=p["reason"]
        elif cmd in ("portfolio_snapshot","portfolio_postfill"):
            t=out.get("slot",out["observed"]);a["observations"][uid]=t
            if out.get("provisional"):
                v=out["provisional"];a["samples"].append(dict(at=t,nav_krw=v["nav_krw"],fx=v["source"]["fx_krw_usdt"],provisional=True))
        elif cmd=="portfolio_fx_poll" and out.get("status")=="final" and out.get("nav_krw") is not None and out["target"] in a["observations"]:
            a["samples"].append(dict(at=a["observations"][out["target"]],nav_krw=out["nav_krw"],fx=out["selection"]["fx_krw_usdt"],provisional=False))
        # Existing economic output captured before auxiliary state update;
        # expose final pilot state at this same sequence on output/replay.
        if isinstance(out.get("state"),dict):out["state"]=self._state(b,e,pending,final)
        elif "pilot" in out and "spot" in out:out["pilot"]=self._state(b,e,pending,final)["pilot"]
        return out
    def status(self,at):
        if not self.pilot_enabled:return super().status(at)
        from dot_active_pilot_policy import baseline_and_limits,risk_profile
        with self.lease():
            b,e,pending,final,ids,rows=self._runtime_replay()
            due=[(kind,slot) for kind,slot in self._legacy().due(at) if (kind,slot) not in self._slots]
            return dict(head=rows[-1]["hash"],state=self._state(b,e,pending,final),due=due,
                        obligations=dict(self._obligations),ids=set(ids),slots=set(self._slots),
                        pilot_limits=baseline_and_limits(e.pilot["samples"],at,self.window.starts,risk_profile(self.pilot_activation["pilot"])))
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
