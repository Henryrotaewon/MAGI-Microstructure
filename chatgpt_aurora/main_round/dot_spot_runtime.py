"""Upbit-only shadow PAPER integration, deliberately never score eligible.

Raw public evidence -> exact ledger state -> same-row post-fill liquidation NAV.
No event scheduler, no automatic signals, no account API, no live orders.
The scheduled-slot/observed-time tolerance is a proposed rehearsal convention,
NOT approved for official score. No production state or preliminary imports.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
import fcntl
from preflight import D, ZERO, SEED_KRW, PaperLedger, require, dec
from readiness_v2 import CandidateJournal, aware, common_fee, nav_snapshots
from durable_spot import normalize, state, executable_nav, timestamp
from dot_public_capture import Archive, book as public_book, fx as public_fx

OBSERVATION_LAG = timedelta(seconds=5)
SCORE_ELIGIBLE = False
# Public KRW-market minimum: https://docs.upbit.com/kr/docs/krw-market-info
MIN_ORDER_KRW = D("5000")

class CapturedSpot:
    def __init__(self, directory, window):
        root=Path(directory)
        require(root.name==f"aurora-shadow-r{window.number}", "shadow-only path required")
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
        fx=public_fx(self.archive,fx_ref,at)
        by_symbol={q.symbol:q for q in quotes}
        for (venue,asset),qty in b.balances.items():
            if asset=="KRW" or qty==ZERO:continue
            q=by_symbol.get(asset+"/KRW")
            require(q is not None,"valuation quote missing")
            gross=b.depth.plan(q,"sell",qty,at,q.receipt-timedelta(microseconds=1))[2]
            require(gross>=MIN_ORDER_KRW,"holding below executable minimum order")
        return normalize(dict(nav_krw=executable_nav(b,quotes,at),fx_krw_usdt=fx.rate))

    def _apply(self,b,slots,command,p,at):
        w=self.window;at=aware(at)
        require(w.starts<=at<=w.ends+OBSERVATION_LAG,"outside shadow window")
        signal=timestamp(p["signal"])
        require(signal<at,"signal not before evaluation")
        quotes=self._quotes(p["books"],signal,at)
        if command=="snapshot":
            slot=timestamp(p["slot"]); key=(p["kind"],slot)
            require(key in self.due(at) and key not in slots,"invalid/duplicate slot")
            require(timedelta(0)<=at-slot<=OBSERVATION_LAG,"snapshot was not observed on time")
            # All book captures must be after the scheduled slot, not cached.
            require(all(aware(self.archive.read(ref).requested)>=slot for ref in p["books"]),
                    "scheduled snapshot used pre-slot request")
            require(all(s in slots for s in self.due(slot) if s!=key),"preceding snapshot missing")
            marked=self._mark(b,quotes,p["fx"],at)
            if key[0]=="start":require(dec(marked["nav_krw"])==SEED_KRW,"incorrect opening equity")
            slots.add(key)
            return dict(marked,kind=key[0],slot=slot.isoformat(),observed=at.isoformat(),score_eligible=False)
        require(command=="fill" and at<w.ends,"trade at/after end or unknown command")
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
        # If valuation fails the entire command is rejected before a row is appended.
        marked=self._mark(b,quotes,p["fx"],at)
        return dict(state=state(b),post_fill=dict(marked,observed=at.isoformat()),score_eligible=False)

    def _rebuild(self,expected_head=None):
        rows=self.journal.replay(expected_head=expected_head)
        b=PaperLedger();ids={"genesis"};slots=set()
        require(bool(rows),"missing genesis")
        first=rows[0]["body"]
        require(timestamp(first["at"])==self.window.starts and first["kind"]=="snapshot"
                and first["payload"]==normalize(dict(command="genesis",id="genesis",state=state(b),score_eligible=False)),
                "invalid genesis")
        for row in rows[1:]:
            item=row["body"];p=item["payload"]; at=timestamp(item["at"])
            require(p["id"] not in ids and isinstance(p["id"],str) and bool(p["id"]),"duplicate ID")
            ids.add(p["id"])
            require({"fill":"trade","snapshot":"snapshot"}.get(p["command"])==item["kind"],"command mismatch")
            output=self._apply(b,slots,p["command"],p["inputs"],at)
            require(output==p["output"],"raw evidence/accounting replay discrepancy")
        return b,ids,slots,rows

    def _submit(self,id,command,inputs,observed):
        observed=aware(observed);inputs=normalize(inputs)
        with self._locked():
            b,ids,slots,_=self._rebuild()
            require(isinstance(id,str) and bool(id) and id not in ids,"duplicate ID")
            output=self._apply(b,slots,command,inputs,observed)
            head=self.journal.append(observed,"trade" if command=="fill" else "snapshot",
                            dict(id=id,command=command,inputs=inputs,output=output))
            return output,head

    def snapshot(self,id,kind,slot,observed,*,signal,books,fx):
        return self._submit(id,"snapshot",dict(kind=kind,slot=slot,signal=signal,books=books,fx=fx),observed)

    def fill(self,id,*,execution,books,fx,quantity,side,signal,observed,reason):
        return self._submit(id,"fill",dict(execution=execution,books=books,fx=fx,
             quantity=dec(quantity),side=side,signal=signal,reason=reason),observed)

    def replay(self,expected_head=None):
        with self._locked():
            b,_,_,rows=self._rebuild(expected_head)
            return state(b),rows[-1]["hash"]

    def provisional_mdd(self,complete=False):
        with self._locked():
            _,_,_,rows=self._rebuild()
            obs=[];fills=[]
            for row in rows[1:]:
                p=row["body"]["payload"];o=p["output"]
                if p["command"]=="fill":
                    x=o["post_fill"];t=timestamp(x["observed"]);fills.append(t)
                    obs.append((t,"post_fill",dec(x["nav_krw"]),dec(x["fx_krw_usdt"])))
                else:
                    obs.append((timestamp(o["slot"]),o["kind"],dec(o["nav_krw"]),dec(o["fx_krw_usdt"])))
            report,mdd=nav_snapshots(self.window,obs,complete=complete,fills=fills)
            return dict(score_eligible=False,provisional_mdd=mdd,samples=len(report))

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
    print(json.dumps(dict(score_eligible=False,state=balances,head=head),default=encode,sort_keys=True))
if __name__=="__main__":main()
