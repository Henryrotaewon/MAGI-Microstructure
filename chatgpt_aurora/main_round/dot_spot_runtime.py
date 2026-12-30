"""Upbit-only shadow PAPER integration, deliberately never score eligible.

Raw public evidence -> exact ledger state -> same-row post-fill liquidation NAV.
No event scheduler, no automatic signals, no account API, no live orders.
The scheduled-slot/observed-time tolerance is a proposed rehearsal convention,
NOT approved for official score. No production state or preliminary imports.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import ROUND_DOWN
from pathlib import Path
import fcntl
from preflight import D, ZERO, SEED_KRW, PaperLedger, Blocked, require, dec
from readiness_v2 import CandidateJournal, aware, common_fee, nav_snapshots, SCORING_RULES_VERSION, HOST_MDD_RULES_VERSION
from durable_spot import normalize, state, executable_nav, timestamp
from dot_public_capture import Archive, book as public_book, fx as public_fx
from dot_fx_grace import grace_fx, FX_GRACE
from dot_valuation_fx import POLICY as VALUATION_POLICY, deadline as valuation_deadline, select as valuation_select

from dot_fx_1251 import POLICY as PRIOR_POLICY, select as prior_select

OBSERVATION_LAG = timedelta(seconds=5)
SCORE_ELIGIBLE = False
# Public KRW-market minimum: https://docs.upbit.com/kr/docs/krw-market-info
MIN_ORDER_KRW = D("5000")

class CapturedSpot:
    def __init__(self, directory, window, *, gate=None):
        root=Path(directory)
        if gate is not None:
            from host_runtime_gate import Gate
            require(isinstance(gate,Gate),"typed official gate required");gate.validate(window)
        require(root.name==(f"aurora-paper-r{window.number}" if gate else f"aurora-shadow-r{window.number}"), "shadow-only path required or gated PAPER round")
        self.gate=gate
        root.mkdir(parents=True,exist_ok=True)
        self.archive=Archive(root/"raw")
        self.journal=CandidateJournal(root/f"aurora-candidate-r{window.number}.jsonl",window)
        self.lock=root/"writer.lock"
        self.window=window
        with self._locked():
            if self.journal.path.exists():
                self._rebuild()
            else:
                self.journal.append(window.starts,"snapshot",normalize(dict(
                    command="genesis",id="genesis",state=state(PaperLedger()),score_eligible=False)))

    @contextmanager
    def _locked(self):
        with self.lock.open("a") as f:
            fcntl.flock(f,fcntl.LOCK_EX)
            yield

    def due(self, at):
        """Required slots by observation time, in local KST; no fabricated backfill."""
        w=self.window; at=aware(at)
        result=[("start",w.starts)]
        t=w.starts+timedelta(hours=1)
        while t < w.ends and t<=at:
            result.append(("hourly",t));t+=timedelta(hours=1)
        t=w.starts.replace(hour=7,minute=30,second=0,microsecond=0)
        if t<=w.starts:t+=timedelta(days=1)
        while t<w.ends and t<=at:
            result.append(("daily",t));t+=timedelta(days=1)
        if at>=w.ends:result.append(("end",w.ends))
        return sorted(result,key=lambda pair:pair[1])

    def _quotes(self, refs, signal, at):
        require(isinstance(refs,list) and len(set(refs))==len(refs),"duplicate raw evidence")
        result=[public_book(self.archive,ref,signal,at) for ref in refs]
        require(all(q.venue=="upbit" and q.product=="spot" and q.symbol.endswith("/KRW") for q in result),
                "unverified venue/product prohibited")
        require(len({q.symbol for q in result})==len(result),"duplicate market")
        return result

    def _mark(self,b,quotes,fx_ref,at):
        fx=public_fx(self.archive,fx_ref,at) if fx_ref is not None else None
        by_symbol={q.symbol:q for q in quotes}
        for (venue,asset),qty in b.balances.items():
            if asset=="KRW" or qty==ZERO:continue
            q=by_symbol.get(asset+"/KRW")
            require(q is not None,"valuation quote missing")
            gross=b.depth.plan(q,"sell",qty,at,q.receipt-timedelta(microseconds=1))[2]
            require(gross>=MIN_ORDER_KRW,"holding below executable minimum order")
        result=normalize(dict(nav_krw=executable_nav(b,quotes,at),fx_krw_usdt=fx.rate if fx else None))
        if fx is None: result["fx_status"]="pending"
        return result

    def _apply(self,b,slots,command,p,at):
        w=self.window;at=aware(at)
        require(w.starts<=at<=w.ends+OBSERVATION_LAG,"outside shadow window")
        signal=timestamp(p["signal"])
        require(signal<at,"signal not before evaluation")
        quotes=self._quotes(p["books"],signal,at)
        if command=="snapshot":
            slot=timestamp(p["slot"]); key=(p["kind"],slot)
            require(key in self.due(at) and key not in slots,"invalid/duplicate slot")
            late_open=p.get("late_open_cash",False)
            if late_open:
                require(self.gate is not None and key[0]=="start" and at>slot+OBSERVATION_LAG and not quotes and
                    b.balance("upbit","KRW")==SEED_KRW and not b.rows,"invalid late opening cash evidence")
            else:require(timedelta(0)<=at-slot<=OBSERVATION_LAG,"snapshot was not observed on time")
            # All book captures must be after the scheduled slot, not cached.
            require(all(aware(self.archive.read(ref).requested)>=slot for ref in p["books"]),
                    "scheduled snapshot used pre-slot request")
            require(all(s in slots for s in self.due(slot) if s!=key),"preceding snapshot missing")
            marked=self._mark(b,quotes,p["fx"],at)
            if key[0]=="start":require(dec(marked["nav_krw"])==SEED_KRW,"incorrect opening equity")
            slots.add(key)
            result=dict(marked,kind=key[0],slot=slot.isoformat(),observed=at.isoformat(),score_eligible=False)
            if late_open:result["late_open_cash"]=True
            return result
        require(command=="fill" and at<w.ends,"trade at/after end or unknown command")
        risk=p.get("risk_reduction",False)
        require(type(risk) is bool,"invalid risk flag")
        if risk:
            require(p["side"]=="sell" and p.get("valuation_policy")==PRIOR_POLICY,
                    "emergency path only for KRW risk reduction with current FX policy")
            require(("start",w.starts) in slots,"risk reduction before opening mark")
        else:
            require(all(s in slots for s in self.due(at)),"due snapshot missing")
        require(isinstance(p["reason"],str) and bool(p["reason"].strip()),"strategy reason missing")
        by_ref=dict(zip(p["books"],quotes))
        require(p["execution"] in by_ref,"execution evidence missing")
        q=by_ref[p["execution"]]
        require(q.symbol!="USDT/KRW","FX market is observation-only")
        qty=dec(p["quantity"],positive=True)
        gross=b.depth.plan(q,p["side"],qty,at,signal)[2]
        require(gross>=MIN_ORDER_KRW,"below minimum KRW order")
        b.spot(q,p["side"],qty,common_fee("upbit","spot","KRW"),at,signal,reason=p["reason"])
        # Only explicit risk reduction can commit a valid execution without a
        # complete contemporaneous liquidation NAV. Missing NAV is never imputed.
        try:
            marked=self._mark(b,quotes,p["fx"],at)
        except Blocked as exc:
            if not risk:raise
            marked=dict(nav_krw=None,fx_krw_usdt=None,fx_status="pending",
                        nav_status="missed",nav_reason=str(exc))
        result=dict(state=state(b),post_fill=dict(marked,observed=at.isoformat()),score_eligible=False)
        if risk:result["risk_reduction"]=True
        return result

    def _process(self,b,slots,pending,id,command,p,at):
        """Pending FX is a mark, not new price discovery or a ledger rewrite."""
        if command=="missed_slot":
            slot=timestamp(p["slot"]);key=(p["kind"],slot)
            require(key in self.due(at) and key not in slots,"invalid/duplicate missed slot")
            require(at>slot+OBSERVATION_LAG,"slot acquisition window still open")
            require(isinstance(p["reason"],str) and bool(p["reason"].strip()),"missed slot reason required")
            # Opening cash equity cannot be replaced by an arbitrary mark.
            require(p["kind"]!="start","opening slot requires separate saved cash genesis")
            require(all(s in slots for s in self.due(slot) if s!=key),"preceding snapshot missing")
            slots.add(key)
            return normalize(dict(kind=p["kind"],slot=slot,observed=at,nav_krw=None,
                fx_krw_usdt=None,nav_status="missed",nav_reason=p["reason"],score_eligible=False))
        if command in ("valuation_fx_poll","valuation_fx_hold"):
            target=p["target"]
            require(target in pending and isinstance(pending[target],dict),"unknown or resolved valuation FX target")
            reference=pending[target]["reference"];deadline=valuation_deadline(reference)
            if command=="valuation_fx_hold":
                require(pending[target]["policy"]==VALUATION_POLICY,"12:51 policy prohibits final hold")
                require(at>deadline,"valuation grace not yet exceeded")
                del pending[target]
                return normalize(dict(target=target,reference=reference,deadline=deadline,
                    marked_held_at=at,fx_krw_usdt=None,fx_status="pending_hold",
                    fx_policy=VALUATION_POLICY,reason="no qualifying candle received before expiry",
                    score_eligible=False))
            require(at>=reference,"poll before mark")
            # Raw response receipts, not write time, determine eligibility.
            policy=pending[target]["policy"]
            selected=(prior_select(self.archive,p["primary"],reference,at,"valuation",fallback=p.get("fallback"))
                      if policy==PRIOR_POLICY else valuation_select(self.archive,p["primary"],reference,at,p.get("fallback")))
            if selected is None:
                return normalize(dict(target=target,reference=reference,polled=at,
                    fx_status="pending",fx_policy=policy,score_eligible=False))
            require(selected["primary_failure"]=="" or selected["evidence"]==p.get("fallback"),"invalid fallback")
            # Bithumb remains an unvalidated live adapter. Only Upbit operationally.
            require(not selected["primary_failure"],"fallback feed not validated for this runner")
            del pending[target]
            return normalize(dict(target=target,reference=reference,finalized=at,
                fx_status="final",score_eligible=False,**selected))
        if command=="fx_hold":
            target=p["target"]
            require(target in pending,"unknown or already resolved FX target")
            reference=pending[target]
            require(not isinstance(reference,dict),"valuation requires its own hold command")
            require(at>reference+FX_GRACE,"FX grace not yet exceeded")
            del pending[target]
            return normalize(dict(target=target,reference=reference,deadline=reference+FX_GRACE,
                      marked_held_at=at,fx_krw_usdt=None,fx_status="pending_hold",
                      reason="fixed minute not acquired within 60 seconds",score_eligible=False))
        if command=="fx_settle":
            target=p["target"]
            require(target in pending,"unknown or already finalized FX target")
            reference=pending[target]
            require(not isinstance(reference,dict),"valuation requires its own poll command")
            fx=grace_fx(self.archive,p["primary"],reference,at,p.get("fallback"))
            # Bithumb cloud access remains unverified, so restrict this integration.
            require(fx.venue=="upbit","fallback feed not validated for this runner")
            del pending[target]
            return normalize(dict(target=target,reference=reference,finalized=at,
                fx_krw_usdt=fx.rate,candle_open=fx.candle_open,received=fx.received_at,
                evidence=fx.evidence,primary_failure=fx.primary_failure_evidence,score_eligible=False))
        version=p.get("valuation_policy")
        if version is None:
            require(not pending,"pending FX must be finalized before new events")
        else:
            require(version in (VALUATION_POLICY,PRIOR_POLICY) and all(isinstance(v,dict) and v["policy"]==version for v in pending.values()),"mixed pending policy")
            require(p["fx"] is None,"valuation v2 accepts delayed evaluation only; execution remains KRW")
        out=self._apply(b,slots,command,p,at)
        if p["fx"] is None:
            reference=timestamp(p["slot"]) if command=="snapshot" else at
            pending[id]=dict(reference=reference,policy=version) if version else reference
        return out

    def _rebuild(self,expected_head=None):
        rows=self.journal.replay(expected_head=expected_head)
        b=PaperLedger();ids={"genesis"};slots=set();pending={}
        require(bool(rows),"missing genesis")
        first=rows[0]["body"]
        require(timestamp(first["at"])==self.window.starts and first["kind"]=="snapshot"
                and first["payload"]==normalize(dict(command="genesis",id="genesis",state=state(b),score_eligible=False)),
                "invalid genesis")
        for row in rows[1:]:
            item=row["body"];p=item["payload"]; at=timestamp(item["at"])
            require(p["id"] not in ids and isinstance(p["id"],str) and bool(p["id"]),"duplicate ID")
            ids.add(p["id"])
            require({"fill":"trade","snapshot":"snapshot","missed_slot":"snapshot","fx_settle":"correction","fx_hold":"correction","valuation_fx_poll":"correction","valuation_fx_hold":"correction"}.get(p["command"])==item["kind"],"command mismatch")
            output=self._process(b,slots,pending,p["id"],p["command"],p["inputs"],at)
            require(output==p["output"],"raw evidence/accounting replay discrepancy")
        return b,ids,slots,pending,rows

    def _submit(self,id,command,inputs,observed,*,expected_head=None):
        observed=aware(observed);inputs=normalize(inputs)
        with self._locked():
            b,ids,slots,pending,_=self._rebuild(expected_head=expected_head)
            require(isinstance(id,str) and bool(id) and id not in ids,"duplicate ID")
            output=self._process(b,slots,pending,id,command,inputs,observed)
            head=self.journal.append(observed,{"fill":"trade","snapshot":"snapshot","missed_slot":"snapshot","fx_settle":"correction","fx_hold":"correction","valuation_fx_poll":"correction","valuation_fx_hold":"correction"}[command],
                            dict(id=id,command=command,inputs=inputs,output=output))
            return output,head

    def snapshot(self,id,kind,slot,observed,*,signal,books,fx,valuation_policy=None,expected_head=None,late_open_cash=False):
        p=dict(kind=kind,slot=slot,signal=signal,books=books,fx=fx)
        if late_open_cash:p["late_open_cash"]=True
        if valuation_policy is not None:p["valuation_policy"]=valuation_policy
        return self._submit(id,"snapshot",p,observed,expected_head=expected_head)

    def fill(self,id,*,execution,books,fx,quantity,side,signal,observed,reason,expected_head=None,valuation_policy=None,risk_reduction=False):
        p=dict(execution=execution,books=books,fx=fx,quantity=dec(quantity),side=side,signal=signal,reason=reason)
        if valuation_policy is not None:p["valuation_policy"]=valuation_policy
        if risk_reduction:p["risk_reduction"]=risk_reduction
        return self._submit(id,"fill",p,observed,expected_head=expected_head)

    def reduce_available(self,id,*,execution,signal,observed,reason,expected_head,quantity=None):
        """Non-scored KRW-only risk step. Partial executable depth is used once.
        A fresh update is required for the next step. Separate valuation cannot
        erase a valid reduction. Caller must supply the actual post-signal book.
        """
        with self._locked():
            b,_,_,_,rows=self._rebuild(expected_head)
            q=self._quotes([execution],signal,observed)[0]
            require(q.symbol!="USDT/KRW","FX market is observation-only")
            held=b.balance(q.venue,q.symbol.split("/")[0])
            target=held if quantity is None else min(held,dec(quantity,positive=True))
            q.validate(observed,signal)
            prior=b.depth.current.get((q.venue,q.symbol,q.product))
            used=prior[1] if prior and prior[0].update_id==q.update_id else {}
            budget=sum(max(ZERO,shown*D(".10")-used.get(("sell",price),ZERO)) for price,shown in q.bids)
            amount=min(target,budget).quantize(D(".00000001"),rounding=ROUND_DOWN)
            require(amount>ZERO,"no executable risk reduction depth")
            # Recheck the entire execution plan, including old/changed snapshot
            # identity and the minimum KRW order, within the replayed ledger.
            require(b.depth.plan(q,"sell",amount,observed,signal)[2]>=MIN_ORDER_KRW,"below minimum risk reduction")
            anchor=rows[-1]["hash"]
        return self.fill(id,execution=execution,books=[execution],fx=None,quantity=amount,side="sell",
                         signal=signal,observed=observed,reason=reason,expected_head=anchor,
                         valuation_policy=PRIOR_POLICY,risk_reduction=True)

    def missed_slot(self,id,kind,slot,observed,reason,*,expected_head=None):
        """Record the gap at real observation time; never attach a later price."""
        return self._submit(id,"missed_slot",dict(kind=kind,slot=slot,reason=reason),
                            observed,expected_head=expected_head)

    def poll_valuation_fx(self,id,target,primary,observed,*,fallback=None):
        return self._submit(id,"valuation_fx_poll",dict(target=target,primary=primary,fallback=fallback),observed)

    def hold_valuation_fx(self,id,target,observed):
        return self._submit(id,"valuation_fx_hold",dict(target=target),observed)

    def settle_fx(self,id,target,primary,finalized,*,fallback=None):
        return self._submit(id,"fx_settle",dict(target=target,primary=primary,fallback=fallback),finalized)

    def hold_fx(self,id,target,observed):
        """Append expiry marker, never invent or settle an out-of-window FX rate."""
        return self._submit(id,"fx_hold",dict(target=target),observed)

    def pending_fx(self):
        with self._locked():
            _,_,_,pending,_=self._rebuild()
            return {key:(dict(reference=at["reference"].isoformat(),deadline=valuation_deadline(at["reference"]).isoformat(),policy=at["policy"])
                         if isinstance(at,dict) else dict(reference=at.isoformat(),deadline=(at+FX_GRACE).isoformat()))
                    for key,at in pending.items()}

    def replay(self,expected_head=None):
        with self._locked():
            b,_,_,_,rows=self._rebuild(expected_head)
            return state(b),rows[-1]["hash"]

    def host_rank_mdd(self,complete=False):
        """Dec 30 00:16 host rule: include already calculated KRW marks even
        when FX is held. Only valid Upbit KRW NAVs exist in this runner.
        Missing NAV itself is NOT filled or substituted. No rank activation."""
        with self._locked():
            _,_,_,pending,rows=self._rebuild()
            resolved={};held=set();obs=[];fills=[];statuses=[];missing=[]
            for row in rows[1:]:
                p=row["body"]["payload"];o=p["output"]
                if p["command"]=="fx_settle" or (p["command"]=="valuation_fx_poll" and o["fx_status"]=="final"):
                    resolved[o["target"]]=o["fx_krw_usdt"]
                elif p["command"] in ("fx_hold","valuation_fx_hold"): held.add(o["target"])
            for row in rows[1:]:
                p=row["body"]["payload"];o=p["output"]
                if p["command"] in ("fx_settle","fx_hold","valuation_fx_poll","valuation_fx_hold"):continue
                if p["command"]=="missed_slot":
                    missing.append(dict(id=p["id"],observed=timestamp(o["observed"]),
                        slot=timestamp(o["slot"]),kind=o["kind"],reason=o["nav_reason"],fx_status="not_applicable"))
                    continue
                if p["command"]=="fill":
                    x=o["post_fill"];t=timestamp(x["observed"]);kind="post_fill"
                else:
                    x=o;t=timestamp(o["slot"]);kind=o["kind"]
                value=x["fx_krw_usdt"]
                if value is None:value=resolved.get(p["id"])
                status="final" if value is not None else ("pending_hold" if p["id"] in held else "pending")
                require(status=="final" or p["id"] in held or p["id"] in pending,"missing FX state")
                if x["nav_krw"] is None:
                    require(p["command"]=="fill" and o.get("risk_reduction") and x.get("nav_status")=="missed","unexplained missing NAV")
                    missing.append(dict(id=p["id"],observed=t,kind=kind,reason=x["nav_reason"],fx_status=status))
                    continue
                if kind=="post_fill":fills.append(t)
                obs.append((t,kind,dec(x["nav_krw"]),dec(value) if value is not None else None))
                statuses.append((p["id"],status))
            report,mdd=nav_snapshots(self.window,obs,complete=complete and not missing,fills=fills,allow_pending_fx=True)
            samples=[dict(r,id=id,fx_status=status) for r,(id,status) in zip(report,statuses)]
            versions=[r["body"]["payload"].get("inputs",{}).get("valuation_policy") for r in rows]
            details=dict(valuation_policy=PRIOR_POLICY) if PRIOR_POLICY in versions else (dict(valuation_policy=VALUATION_POLICY) if VALUATION_POLICY in versions else {})
            if missing:details.update(missing_nav=missing,observed_only_mdd_pct=mdd)
            return dict(score_eligible=False,rank_mdd_pct=None if missing else mdd,samples=samples,**details,
                        held_count=sum(s=="pending_hold" for _,s in statuses)+sum(x["fx_status"]=="pending_hold" for x in missing),
                        pending_count=sum(s=="pending" for _,s in statuses)+sum(x["fx_status"]=="pending" for x in missing),
                        rules_version=HOST_MDD_RULES_VERSION)

    def provisional_mdd(self,complete=False):
        with self._locked():
            _,_,_,pending,rows=self._rebuild()
            require(not pending,"unresolved FX: MDD not finalizable")
            settled={r["body"]["payload"]["output"]["target"]:r["body"]["payload"]["output"]["fx_krw_usdt"]
                     for r in rows[1:] if r["body"]["payload"]["command"]=="fx_settle"}
            obs=[];fills=[]
            for row in rows[1:]:
                p=row["body"]["payload"];o=p["output"]
                if p["command"]=="fx_settle":continue
                require(p["command"] not in ("fx_hold","valuation_fx_poll","valuation_fx_hold"),"historical strict MDD cannot process held FX; use host_rank_mdd")
                if p["command"]=="fill":
                    x=o["post_fill"];t=timestamp(x["observed"]);fills.append(t)
                    value=x["fx_krw_usdt"] if x["fx_krw_usdt"] is not None else settled[p["id"]]
                    obs.append((t,"post_fill",dec(x["nav_krw"]),dec(value)))
                else:
                    value=o["fx_krw_usdt"] if o["fx_krw_usdt"] is not None else settled[p["id"]]
                    obs.append((timestamp(o["slot"]),o["kind"],dec(o["nav_krw"]),dec(value)))
            report,mdd=nav_snapshots(self.window,obs,complete=complete,fills=fills)
            return dict(score_eligible=False,provisional_mdd=mdd,samples=len(report),rules_version=SCORING_RULES_VERSION)

def main():
    """Read-only audit CLI; refuses to create a missing journal and needs anchor."""
    import argparse,json
    from readiness_v2 import RoundWindow
    from preflight import encode
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify",required=True,type=Path)
    p.add_argument("--window",required=True,type=Path)
    p.add_argument("--expected-head",required=True)
    args=p.parse_args()
    meta=json.loads(args.window.read_text())
    w=RoundWindow(meta["number"],timestamp(meta["starts"]),timestamp(meta["ends"]),meta["approval_ref"])
    require((args.verify/f"aurora-candidate-r{w.number}.jsonl").is_file()
            and (args.verify/"raw").is_dir(),"no existing journal/evidence")
    runner=CapturedSpot(args.verify,w)
    balances,head=runner.replay(args.expected_head)
    print(json.dumps(dict(score_eligible=False,state=balances,head=head,pending_fx=runner.pending_fx()),default=encode,sort_keys=True))
if __name__=="__main__":main()
