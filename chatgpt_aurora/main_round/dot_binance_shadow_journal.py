"""Durable non-scored BTC derivative shadow candidate, shared 5M KRW genesis.
Applies only raw public captures and explicit test/candidate route/tier evidence.
Never accepts official runtime state paths or trades. No real account API.
"""
import fcntl,json
from hashlib import sha256
import re
from contextlib import contextmanager
from pathlib import Path
from datetime import timedelta
from preflight import D, ZERO, PaperLedger, require, dec, EXTRA
from readiness_v2 import CandidateJournal, common_fee, aware
from durable_spot import normalize,state,timestamp
from dot_public_capture import Archive,book as spot_book
from dot_binance_public import instrument,book,mark,funding
from dot_binance_derivative_ledger import Tier,TierTable,IsolatedBTC,MARKET
from host_cost_policy_1626 import withdrawal_params
from dot_fx_1251 import select as choose_fx
from dot_binance_funding_backfill import FundingTracker,read as read_range

KINDS=dict(genesis="snapshot",buy_usdt="trade",transfer="transfer",arrival="transfer",
 open="trade",reduce="trade",forced="liquidation",funding="funding",funding_plan="correction",funding_range="funding",mark="snapshot",fx_poll="correction")

def tier_from(d):
    return TierTable(d["market"],timestamp(d["checked_at"]),d["source"],d["evidence"],
         tuple(Tier(*(dec(t[k]) for k in ("lower","upper","max_leverage","mmr","deduction"))) for t in d["tiers"]),
         bool(d.get("mmr_fallback",False)),d.get("source_kind","unverified"))

class DerivativeShadow:
    def __init__(self,root,window,*,fixture_mode=False):
        self.root=Path(root);self.window=window;self.fixture_mode=fixture_mode
        require(self.root.name==f"aurora-derivative-shadow-r{window.number}", "isolated derivative shadow directory")
        self.root.mkdir(parents=True,exist_ok=True);self.archive=Archive(self.root/"raw")
        self.j=CandidateJournal(self.root/f"aurora-candidate-r{window.number}.jsonl",window)
    @contextmanager
    def lease(self):
        with (self.root/"lease").open("a") as f:
            fcntl.flock(f,fcntl.LOCK_EX);yield
    def _verify_tier(self,d):
        if self.fixture_mode and d.get("source_kind")=="fixture":return tier_from(d)
        # Production is not authorized by these files; in this shadow, reject
        # asserted screenshots without immutable raw evidence AND explicit
        # extraction. Freqtrade/reference announcements can never pass this gate.
        ref=d.get("evidence","")
        require(d.get("source_kind")=="official_screen" and bool(re.fullmatch(r"sha256:[0-9a-f]{64}",ref)),"official tier proof not registered")
        p=self.root/"tier_evidence"/(ref[7:]+".json")
        require(p.is_file(),"tier proof absent");raw=p.read_bytes();require(sha256(raw).hexdigest()==ref[7:],"tier proof altered")
        v=json.loads(raw);screen=v.get("screen_sha256","")
        require(bool(re.fullmatch(r"[0-9a-f]{64}",screen)),"missing screenshot hash")
        screen_path=self.root/"tier_evidence"/(screen+".image")
        require(screen_path.is_file() and sha256(screen_path.read_bytes()).hexdigest()==screen,"raw official screenshot missing/altered")
        require(v.get("table")=={k:z for k,z in d.items() if k!="evidence"},"tier row extraction mismatch")
        require(v.get("source_kind")=="official_screen" and v.get("checked_by") and v.get("checked_at")==d["checked_at"],"tier verification metadata missing")
        return tier_from(d)
    def _fresh(self):
        b=PaperLedger();e=IsolatedBTC(b,fixture_mode=self.fixture_mode);e.tracker=FundingTracker();return b,e,{},{}
    def _state(self,b,e,pending,final):
        out=dict(spot=state(b),derivative=e.snapshot(),pending_fx=pending,final_fx=final,score_eligible=False)
        if e.tracker.expected or e.tracker.resolved:out["funding_schedule"]=e.tracker.state()
        return normalize(out)
    def _apply(self,b,e,pending,final,uid,command,p,at):
        grace=timedelta(minutes=10) if command in ("mark","fx_poll","funding","funding_range","funding_plan") else timedelta(0)
        require(self.window.starts<=at<=self.window.ends+grace,"outside test window")
        if command=="genesis":
            require(not b.rows and not pending and not final,"wrong genesis")
            return self._state(b,e,pending,final)
        if command=="fx_poll":
            target=p["target"];require(target in pending and target not in final,"unknown/resolved FX")
            x=pending[target];reference=timestamp(x["reference"]);got=choose_fx(self.archive,p["primary"],reference,at,x["mode"])
            if got is None:return dict(target=target,status="pending")
            require(got["primary_failure"]=="","unvalidated fallback")
            rate=got["fx_krw_usdt"];out=normalize(dict(target=target,status="final",selection=got,
                krw_fields={k:dec(v)*rate for k,v in x["usdt_fields"].items()},
                nav_krw=dec(x["krw"])+dec(x["usdt_fields"]["nav_usdt"])*rate if x["mode"]=="valuation" else None))
            final[target]=out;del pending[target];return out
        if command=="buy_usdt":
            signal=timestamp(p["signal"]);q=spot_book(self.archive,p["book"],signal,at)
            require((q.venue,q.symbol)==("upbit","USDT/KRW"),"USDT capital quote required")
            qty=dec(p["qty"],positive=True);plan=b.depth.plan(q,"buy",qty,at,signal)
            require(plan[2]>=D(5000),"min KRW order")
            gross,cost=b.spot(q,"buy",qty,common_fee("upbit","spot","KRW"),at,signal,reason="derivative shadow funding")
            return normalize(dict(qty=qty,gross_krw=gross,cost_krw=cost,state=self._state(b,e,pending,final)))
        if command=="transfer":
            require(p["src"]=="upbit" and p["dest"]=="binance" and p["asset"]=="USDT" and p["network"]=="TRC20","unsupported route")
            out=withdrawal_params(src=p["src"],dest=p["dest"],asset=p["asset"],network=p["network"],qty=p["qty"],at=at,evidence=p["evidence"])
            b.transfer(uid,p["src"],p["dest"],p["asset"],p["qty"],out["fee"],at,out["arrival"],network=p["network"],evidence=out["evidence"],enabled=True)
            pending[uid]=normalize(dict(reference=at,mode="execution",usdt_fields={"fee":out["fee"],"net_qty":out["net_qty"]}))
            return normalize(dict(transfer=out,state=self._state(b,e,pending,final)))
        if command=="arrival":
            require(p["evidence"]=="host_common_15min_model_shadow_only","invalid arrival basis")
            b.arrive(p["transfer_id"],at,evidence=p["evidence"])
            return self._state(b,e,pending,final)
        if command=="funding_plan":
            require(e.pos is not None,"funding watch without position")
            c=self.archive.read(p["mark"]);due=e.tracker.observe(c,at)
            require(e.tracker.register(due,p["mark"],at),"duplicate funding watch")
            return self._state(b,e,pending,final)
        if command=="funding_range":
            start,end,actual=read_range(self.root/"funding_ranges",p["raw"],at)
            events=e.tracker.reconcile(start,end,actual,e.history,set(e.funding_done),at)
            applied=[]
            for when,rate,mp in events:
                x=e.settle_funding(when,rate,mp,p["raw"],at)
                eventid="funding:"+when.isoformat()
                require(eventid not in pending and eventid not in final,"duplicate funding FX identity")
                pending[eventid]=normalize(dict(reference=when,mode="execution",usdt_fields={"funding":x["amount"]}))
                applied.append(x)
            return normalize(dict(applied=applied,state=self._state(b,e,pending,final)))
        if command=="funding":
            c=self.archive.read(p["raw"]);require(c.received<=at,"future receipt")
            due=timestamp(p["settled"]);found=[(r,m) for t,(r,m) in funding(c,MARKET) if t==due];require(len(found)==1,"exact realized funding absent")
            x=e.settle_funding(due,*found[0],p["raw"],at)
            for expected in list(e.tracker.pending(at)):
                if expected.replace(second=0,microsecond=0)==due.replace(second=0,microsecond=0):
                    e.tracker.resolved[expected]=due;del e.tracker.expected[expected]
            pending[uid]=normalize(dict(reference=due,mode="execution",usdt_fields={"funding":x["amount"]}))
            return normalize(dict(funding=x,state=self._state(b,e,pending,final)))
        if command in ("open","reduce","forced"):
            signal=timestamp(p["signal"]);cap=self.archive.read(p["instrument"])
            if command=="open":ct=instrument(cap,MARKET,at)
            else:
                require(e.pos is not None and p["instrument"]==e.pos.get("instrument_ref") and cap.received<=at,"risk reduction requires pinned entry contract specification")
                ct=instrument(cap,MARKET,cap.received)
            q=book(self.archive.read(p["book"]),ct,signal,at);m,t=mark(self.archive.read(p["mark"]),MARKET,at)
            require(self.archive.read(p["mark"]).requested>signal,"mark request before signal")
            tiers=self._verify_tier(p["tiers"])
            if command=="open":
                # Unresolved funding/transfer FX does not block mark or risk
                # reduction; new risk is blocked if a funding liability exists.
                require(not e.tracker.pending(at),"unresolved matured funding schedule: new entry blocked")
                raw_mark=self.archive.read(p["mark"]);due=None
                if not self.fixture_mode or "nextFundingTime" in json.loads(raw_mark.raw):
                    due=e.tracker.observe(raw_mark,at);require(due>at,"funding boundary not yet reconciled")
                out=e.open(ct,tiers,q,p["side"],p["qty"],p["leverage"],m,t,signal,at,p["reason"])
                e.pos["instrument_ref"]=p["instrument"]
                if due is not None:e.tracker.register(due,p["mark"],at)
            else:
                out=e.reduce(ct,tiers,q,m,t,signal,at,p["reason"],desired=p.get("qty"),forced=command=="forced")
            fields={k:out[k] for k in ("notional","taker","extra","pnl","clearance_fee") if k in out}
            pending[uid]=normalize(dict(reference=at,mode="execution",usdt_fields=fields))
            return normalize(dict(fill=out,state=self._state(b,e,pending,final)))
        require(command=="mark","unknown command")
        signal=timestamp(p["signal"]);krw=b.balance("upbit","KRW")
        refs=dict(p.get("spot_books",{}))
        if p.get("spot_book"):refs["USDT"]=p["spot_book"]
        for (venue,asset),quantity in b.balances.items():
            if quantity==0 or (venue,asset) in (("upbit","KRW"),("binance","USDT")):continue
            require(venue=="upbit" and asset in refs,"unpriced portfolio inventory")
            q=spot_book(self.archive,refs[asset],signal,at)
            require((q.venue,q.symbol)==("upbit",asset+"/KRW"),"wrong capital valuation quote")
            plan=b.depth.plan(q,"sell",quantity,at,signal);require(plan[2]>=D(5000),"below executable minimum")
            krw+=plan[2]*(D(1)-common_fee("upbit","spot","KRW").rate-EXTRA)
        usdt=b.balance("binance","USDT")+sum((t["amount"] for t in b.pending.values()),ZERO)
        if e.pos:
            cap=self.archive.read(p["instrument"]);require(p["instrument"]==e.pos.get("instrument_ref") and cap.received<=at,"valuation contract specification mismatch")
            ct=instrument(cap,MARKET,cap.received)
            q=book(self.archive.read(p["deriv_book"]),ct,signal,at)
            usdt=e.executable_usdt(ct,q,at,signal)+sum((t["amount"] for t in b.pending.values()),ZERO)
        require(e.debt==0 and not e.liq_pending and not e.settlement_review,"unresolved liability")
        reference=timestamp(p["reference"]) if p.get("reference") else at
        require(timedelta(0)<=at-reference<=timedelta(seconds=5),"valuation reference out of observed window")
        pending[uid]=normalize(dict(reference=reference,mode="valuation",krw=krw,usdt_fields={"nav_usdt":usdt}))
        previous=[x["selection"] for x in final.values() if "selection" in x and timestamp(x["selection"]["candle_close"])<=reference and timestamp(x["selection"]["received"])<=reference]
        prior=max(previous,key=lambda x:timestamp(x["candle_close"])) if previous else None
        provisional=None if prior is None else dict(nav_krw=krw+usdt*dec(prior["fx_krw_usdt"]),source=prior,status="provisional_not_final")
        return normalize(dict(nav_krw_component=krw,nav_usdt_component=usdt,fx_status="pending",provisional=provisional,funding_pending=bool(e.tracker.pending(at)),state=self._state(b,e,pending,final)))
    def _replay(self,expected=None):
        rows=self.j.replay(expected_head=expected) if self.j.path.exists() else []
        require(expected is None or bool(rows),"missing anchor")
        b,e,pending,final=self._fresh();ids=set()
        for i,r in enumerate(rows):
            body=r["body"];p=body["payload"];uid=p["id"];command=p["command"]
            require(uid not in ids and (i==0)==(command=="genesis") and KINDS[command]==body["kind"],"bad command sequence")
            ids.add(uid);out=self._apply(b,e,pending,final,uid,command,p["inputs"],timestamp(body["at"]))
            require(normalize(out)==p["output"],"economic replay mismatch")
        return b,e,pending,final,ids,rows
    def submit(self,uid,command,inputs,at,expected=None):
        require(isinstance(uid,str) and uid and command in KINDS,"invalid command")
        at=aware(at).astimezone(self.window.starts.tzinfo);p=normalize(inputs)
        with self.lease():
            b,e,pending,final,ids,rows=self._replay(expected)
            require(uid not in ids and (not rows)==(command=="genesis"),"duplicate/missing genesis")
            out=normalize(self._apply(b,e,pending,final,uid,command,p,at))
            h=self.j.append(at,KINDS[command],dict(id=uid,command=command,inputs=p,output=out,score_eligible=False))
            return out,h
    def replay(self,expected=None):
        with self.lease():
            b,e,pending,final,ids,rows=self._replay(expected)
            return dict(state=self._state(b,e,pending,final),head=rows[-1]["hash"] if rows else None,rows=len(rows),score_eligible=False)
