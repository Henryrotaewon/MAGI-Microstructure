"""Read-only-prefix, append-only *non-scored* portfolio migration rehearsal.
Never operate an official path. Preserve byte-identical previous spot journal,
single capital, same existing spot processing; candidate derivative extension
is chained to exact old head and requires separate product admission.
"""
from pathlib import Path
import json,shutil
from hashlib import sha256
from preflight import PaperLedger,require,D,ZERO,dec,EXTRA
from datetime import timedelta,datetime
from readiness_v2 import common_fee,aware
from dot_public_capture import book as spot_book
from durable_spot import state,normalize,timestamp
from readiness_v2 import CandidateJournal,canonical,hash_row
from dot_spot_runtime import CapturedSpot
from dot_binance_shadow_journal import DerivativeShadow,KINDS
from dot_binance_derivative_ledger import IsolatedBTC
from dot_binance_funding_backfill import FundingTracker
from dot_public_capture import Archive

META="migration_anchor.json"
def copy_prefix(src,dst,window,head):
    src,dst=Path(src),Path(dst)
    require(dst.name==f"aurora-portfolio-shadow-r{window.number}" and not dst.exists(),"fresh isolated portfolio shadow required")
    require(src.name in (f"aurora-paper-r{window.number}",f"aurora-shadow-r{window.number}"),"invalid source copy")
    # It is the caller's local validated snapshot, not a live runtime location.
    journal=src/f"aurora-candidate-r{window.number}.jsonl"
    require(journal.is_file() and (src/"raw").is_dir(),"missing old evidence")
    rows=CandidateJournal(journal,window).replay(expected_head=head)
    require(rows and rows[-1]["hash"]==head,"old head not authenticated")
    dst.mkdir();shutil.copy2(journal,dst/journal.name)
    initial={}
    for name in ("raw","strategy_candles","strategy_intents","exit_intents"):
        if (src/name).is_dir():
            shutil.copytree(src/name,dst/name)
            for f in (src/name).rglob("*"):
                if f.is_file():
                    require(not f.is_symlink(),"symlink source evidence")
                    initial[str(f.relative_to(src))]=sha256(f.read_bytes()).hexdigest()
    data=journal.read_bytes()
    (dst/META).write_text(json.dumps(dict(anchor=head,prefix_rows=len(rows),prefix_bytes=len(data),
        prefix_sha256=sha256(data).hexdigest(),prefix_files=initial,score_eligible=False),sort_keys=True)+"\n")
    return head

class PortfolioMigration(DerivativeShadow):
    ENGINE="binance"
    def __init__(self,root,window,*,fixture_mode=False):
        self.root=Path(root);self.window=window;self.fixture_mode=fixture_mode
        require(self.root.name==f"aurora-portfolio-shadow-r{window.number}","isolated migration root only")
        self.meta=json.loads((self.root/META).read_text());require(self.meta["score_eligible"] is False,"invalid migration manifest")
        require(self.meta.get("engine","binance")==self.ENGINE,"wrong derivative engine; venue cannot change within portfolio")
        self.archive=Archive(self.root/"raw")
        self.j=CandidateJournal(self.root/f"aurora-candidate-r{window.number}.jsonl",window)
        self._runtime_cache=None
        self.runtime_clock=None
        self._meta_bytes=(self.root/META).read_bytes()
    def _after_legacy_prefix(self,e,rows):
        pass
    def _engine(self,b):
        e=IsolatedBTC(b,fixture_mode=self.fixture_mode);e.tracker=FundingTracker()
        return e
    def _legacy(self):
        # Reuse the pinned original CapturedSpot logic without opening an
        # official path; do not reinterpret its events or call a trade API.
        runner=CapturedSpot.__new__(CapturedSpot)
        runner.window=self.window;runner.archive=self.archive;runner.gate=None
        return runner
    @staticmethod
    def _fill_commands():
        return {"portfolio_buy_usdt","portfolio_open","portfolio_reduce","portfolio_forced","portfolio_spot_fill"}
    def _extension(self,b,e,pending,final,slots,obligations,uid,cmd,p,at):
        legacy=self._legacy()
        # Real fills and transfers never occur after the hard round stop.
        # Scheduled end valuation and delayed actual FX/funding are bounded
        # separately so their observation may complete after 09:00.
        post_close={"portfolio_snapshot","portfolio_missed","portfolio_postfill","portfolio_postfill_missed","portfolio_fx_poll","portfolio_funding","portfolio_funding_range","portfolio_funding_plan","portfolio_mark"}
        require(self.window.starts<=at<=self.window.ends+(timedelta(minutes=10) if cmd in post_close else timedelta(0)),
                "outside isolated portfolio round")
        due=set(legacy.due(at))
        if cmd=="portfolio_snapshot":
            slot=timestamp(p["slot"]);k=(p["kind"],slot)
            require(k in due and k not in slots and timedelta(0)<=at-slot<=timedelta(seconds=5),"late/duplicate scheduled mark")
            require(set(legacy.due(slot))-{k}<=slots,"preceding scheduled mark missing")
            for ref in list(p.get("spot_books",{}).values())+[p[x] for x in ("spot_book","deriv_book") if p.get(x)]:
                require(self.archive.read(ref).requested>=slot,"pre-slot evidence")
            out=self._apply(b,e,pending,final,uid,"mark",dict(p,reference=slot.isoformat()),at)
            slots.add(k);return dict(out,kind=p["kind"],slot=slot,observed=at)
        if cmd=="portfolio_missed":
            slot=timestamp(p["slot"]);k=(p["kind"],slot)
            require(k in due and k not in slots and at>slot+timedelta(seconds=5) and p["reason"],"invalid missed slot")
            require(set(legacy.due(slot))-{k}<=slots,"prior slot missing")
            slots.add(k);return dict(kind=p["kind"],slot=slot,observed=at,nav_krw=None,reason=p["reason"])
        if cmd=="portfolio_postfill":
            target=p["fill_id"];require(target in obligations,"missing/duplicate post-fill target")
            t=obligations[target];require(t<=at<=t+timedelta(seconds=5),"post-fill mark outside observed window")
            require(timestamp(p["signal"])>=t,"pre-fill valuation signal")
            out=self._apply(b,e,pending,final,uid,"mark",p,at);del obligations[target]
            return dict(out,kind="post_fill",fill_id=target,observed=at)
        if cmd=="portfolio_postfill_missed":
            target=p["fill_id"];require(target in obligations and at>obligations[target]+timedelta(seconds=5) and p["reason"],"invalid post-fill gap")
            t=obligations.pop(target);return dict(kind="post_fill",fill_id=target,reference=t,observed=at,nav_krw=None,reason=p["reason"])
        if cmd in ("portfolio_open","portfolio_buy_usdt") or (cmd=="portfolio_spot_fill" and not p.get("risk_reduction",False)):
            require(due<=slots and not obligations,"scheduled/post-fill evaluation outstanding; new risk blocked")
        if cmd=="portfolio_spot_fill" and p.get("risk_reduction",False):
            require(p["side"]=="sell","risk reduction only sell")
        if cmd=="portfolio_spot_fill":
            signal=timestamp(p["signal"]);q=spot_book(self.archive,p["book"],signal,at)
            require(q.venue=="upbit" and q.product=="spot" and q.symbol.endswith("/KRW") and q.symbol!="USDT/KRW","wrong domestic spot instrument")
            qty=dec(p["qty"],positive=True);require(b.depth.plan(q,p["side"],qty,at,signal)[2]>=D(5000),"below minimum spot order")
            gross,cost=b.spot(q,p["side"],qty,common_fee("upbit","spot","KRW"),at,signal,reason=p["reason"])
            out=dict(gross_krw=gross,cost_krw=cost,state=self._state(b,e,pending,final))
        else:
            require(cmd.startswith("portfolio_") and cmd.removeprefix("portfolio_") in KINDS and cmd!="portfolio_genesis","unsupported extension")
            out=self._apply(b,e,pending,final,uid,cmd.removeprefix("portfolio_"),p,at)
        if cmd in self._fill_commands():obligations[uid]=at
        return out
    def _kind(self,cmd):
        if cmd=="portfolio_attach":return "strategy_change"
        if cmd in ("portfolio_snapshot","portfolio_missed","portfolio_postfill","portfolio_postfill_missed"):return "snapshot"
        if cmd=="portfolio_spot_fill":return "trade"
        require(cmd.startswith("portfolio_") and cmd.removeprefix("portfolio_") in KINDS and cmd!="portfolio_genesis","unsupported extension")
        return KINDS[cmd.removeprefix("portfolio_")]
    def _replay(self,expected=None):
        self._runtime_cache=None
        require((self.root/META).read_bytes()==self._meta_bytes,"migration metadata changed")
        rows=self.j.replay(expected_head=expected);n=self.meta["prefix_rows"]
        raw=self.j.path.read_bytes()
        require(raw==b"".join((canonical(row)+"\n").encode("utf-8") for row in rows),"journal changed during full verification")
        require(len(rows)>=n and sha256(raw[:self.meta["prefix_bytes"]]).hexdigest()==self.meta["prefix_sha256"] and rows[n-1]["hash"]==self.meta["anchor"],"original prefix altered")
        for rel,h in self.meta.get("prefix_files",{}).items():
            path=self.root/rel;require(path.is_file() and sha256(path.read_bytes()).hexdigest()==h,"legacy evidence altered or missing")
        b=PaperLedger();e=self._engine(b);legacy=self._legacy()
        ids={"genesis"};slots=set();oldpending={};pending={};final={};obligations={}
        first=rows[0]["body"]
        require(timestamp(first["at"])==self.window.starts and first["kind"]=="snapshot" and first["payload"]==normalize(dict(command="genesis",id="genesis",state=state(b),score_eligible=False)),"legacy genesis mismatch")
        for row in rows[1:n]:
            body=row["body"];p=body["payload"];uid=p["id"];kind=p["command"];at=timestamp(body["at"])
            require(uid not in ids and {"fill":"trade","snapshot":"snapshot","missed_slot":"snapshot","fx_settle":"correction","fx_hold":"correction","valuation_fx_poll":"correction","valuation_fx_hold":"correction"}.get(kind)==body["kind"],"legacy command/id mismatch")
            out=legacy._process(b,slots,oldpending,uid,kind,p["inputs"],at)
            require(out==p["output"],"exact legacy economic replay discrepancy")
            ids.add(uid)
        require(not oldpending,"settle existing legacy FX before migration")
        self._after_legacy_prefix(e,rows[:n])
        for i,row in enumerate(rows[n:]):
            body=row["body"];p=body["payload"];uid=p["id"];at=timestamp(body["at"]);cmd=p["command"]
            require(uid not in ids and (i==0)==(cmd=="portfolio_attach"),"extension sequence/duplicate")
            if cmd=="portfolio_attach":
                require(body["kind"]=="strategy_change" and p["inputs"]=={"source_head":self.meta["anchor"],"mode":"PAPER_CANDIDATE_ONLY"},"invalid attach")
                out=self._state(b,e,pending,final)
            else:
                require(self._kind(cmd)==body["kind"],"invalid extension command")
                # Early candidate slot worker wrote an actual UTC observed
                # timestamp while the journal body used the round timezone.
                # Replay its recorded instant with its original offset only
                # for explicit observation rows. Never alter/backdate a row.
                if cmd in ("portfolio_snapshot","portfolio_postfill","portfolio_missed","portfolio_postfill_missed"):
                    observed=datetime.fromisoformat(p["output"]["observed"])
                    require(observed==at,"observation instant mismatch")
                    at=observed
                out=self._extension(b,e,pending,final,slots,obligations,uid,cmd,p["inputs"],at)
            require(normalize(out)==p["output"],"extension replay discrepancy");ids.add(uid)
        self._slots=slots;self._obligations=obligations
        result=(b,e,pending,final,ids,rows)
        self._runtime_cache=(raw,result,slots,obligations)
        return result

    def _runtime_replay(self,expected=None):
        """Lease held. Cache only an economically verified journal prefix.
        A different writer's appended tail gets a full independent replay;
        any rewrite or rollback is rejected. No serialized cache survives restart.
        Public replay(), restore(), and final audit still verify everything.
        """
        require((self.root/META).read_bytes()==self._meta_bytes,"migration metadata changed")
        c=self._runtime_cache
        if c is not None:
            raw=self.j.path.read_bytes()
            require(raw.startswith(c[0]),"verified journal prefix changed")
            if raw==c[0]:
                result=c[1];rows=result[-1]
                require(expected is None or rows[-1]["hash"]==expected,"journal anchor mismatch")
                self._slots=c[2];self._obligations=c[3]
                return result
        return self._replay(expected)

    def runtime_head(self):
        with self.lease():
            return self._runtime_replay()[-1][-1]["hash"]

    def submit(self,uid,command,inputs,at,expected=None):
        # CandidateJournal serializes body timestamps in the round timezone.
        # Use the same representation for every output, even if workers use UTC.
        at=aware(at).astimezone(self.window.starts.tzinfo)
        p=normalize(inputs)
        with self.lease():
            b,e,pending,final,ids,rows=self._runtime_replay(expected)
            prefix=self._runtime_cache[0]
            # Measure actual order/assessment time after acquiring the
            # writer lease, not the earlier caller's pre-lock timestamp.
            if self.runtime_clock is not None:at=max(at,aware(self.runtime_clock()).astimezone(self.window.starts.tzinfo))
            started=len(rows)>self.meta["prefix_rows"]
            require(uid not in ids and (not started)==(command=="portfolio_attach"),"invalid extension")
            # Mutations may fail after touching economic objects. Drop the
            # cache before applying; only a durable successful append renews it.
            self._runtime_cache=None
            if command=="portfolio_attach":
                require(p=={"source_head":self.meta["anchor"],"mode":"PAPER_CANDIDATE_ONLY"},"invalid source anchor")
                kind="strategy_change";out=self._state(b,e,pending,final)
            else:
                kind=self._kind(command);out=self._extension(b,e,pending,final,self._slots,self._obligations,uid,command,p,at)
            out=normalize(out);payload=dict(id=uid,command=command,inputs=p,output=out,score_eligible=False)
            body=dict(seq=len(rows)+1,previous=rows[-1]["hash"],identity=self.j.identity,at=at.isoformat(),kind=kind,payload=payload)
            row=dict(body=body,hash=hash_row(body))
            h=self.j.append(at,kind,payload,verified=(rows,prefix))
            require(h==row["hash"],"cached append identity mismatch")
            ids.add(uid);rows.append(row)
            self._runtime_cache=(prefix+(canonical(row)+"\n").encode("utf-8"),(b,e,pending,final,ids,rows),self._slots,self._obligations)
            return normalize(out),h


    def status(self,at):
        with self.lease():
            b,e,pending,final,ids,rows=self._runtime_replay()
            due=[(kind,slot) for kind,slot in self._legacy().due(at) if (kind,slot) not in self._slots]
            return dict(head=rows[-1]["hash"],state=self._state(b,e,pending,final),due=due,
                        obligations=dict(self._obligations),ids=set(ids),slots=set(self._slots))

    def report(self,expected=None):
        """Read-only combined history, include both provisional and final
        observed amounts, never fill gaps or certify score."""
        with self.lease():
            b,e,pending,final,ids,rows=self._replay(expected)
            samples=[];missing=[];resolved_old={}
            for row in rows[:self.meta["prefix_rows"]]:
                p=row["body"]["payload"];o=p.get("output",{})
                if p["command"] in ("valuation_fx_poll","fx_settle") and o.get("fx_status","final")=="final":
                    resolved_old[o["target"]]=o["fx_krw_usdt"]
            for row in rows[1:]:
                p=row["body"]["payload"];o=p["output"];cmd=p["command"];id=p["id"]
                if row["body"]["seq"]<=self.meta["prefix_rows"]:
                    if cmd=="missed_slot":missing.append(id)
                    if cmd=="snapshot" or cmd=="fill":
                        x=o if cmd=="snapshot" else o["post_fill"]
                        if x["nav_krw"] is None:missing.append(id);continue
                        samples.append(dict(id=id,at=x["slot"] if cmd=="snapshot" else x["observed"],nav_krw=dec(x["nav_krw"]),provisional=False,
                                            fx=x.get("fx_krw_usdt") or resolved_old.get(id)))
                    continue
                if cmd in ("portfolio_missed","portfolio_postfill_missed"):missing.append(id);continue
                if cmd not in ("portfolio_snapshot","portfolio_postfill"):continue
                t=o.get("slot",o["observed"])
                if o.get("provisional"):samples.append(dict(id=id,at=t,nav_krw=dec(o["provisional"]["nav_krw"]),provisional=True,fx=o["provisional"]["source"]["fx_krw_usdt"]))
                if id in final:
                    v=final[id];samples.append(dict(id=id,at=t,nav_krw=dec(v["nav_krw"]),provisional=False,fx=v["selection"]["fx_krw_usdt"]))
                elif not o.get("provisional"):missing.append(id)
                if o.get("funding_pending"):missing.append(id+":funding_pending_review")
            samples.sort(key=lambda x:timestamp(x["at"]))
            high=None;worst=ZERO
            for x in samples:
                nav=x["nav_krw"];require(nav>=0,"negative NAV")
                high=nav if high is None else max(high,nav)
                dd=(high-nav)/high*100 if high else ZERO;worst=max(worst,dd)
                x.update(peak_krw=high,drawdown_pct=dd)
            return normalize(dict(samples=samples,observed_mdd_pct=worst,
                missing=missing,pending_fx=list(pending),pending_postfill=list(self._obligations),
                pending_funding=e.tracker.state(),score_eligible=False,head=rows[-1]["hash"]))
