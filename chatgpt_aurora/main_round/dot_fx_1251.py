"""Host 2026-12-30 12:51. Runtime only; immutable common v3 is unchanged.
Historical source: Upbit candles count=1, to=original candle OPEN (exclusive).
https://docs.upbit.com/kr/reference/list-candles-minutes
"""
from datetime import timedelta,timezone
from preflight import Blocked,dec,require
from readiness_v2 import aware
from dot_public_upbit import payload,utc_candle,millis
from dot_public_capture import FX_MARKET
from dot_valuation_fx import select as evaluation_select, boundary, deadline
from dot_fx_grace import grace_fx,FX_GRACE
import json

POLICY="henry-2026-12-30-1251-prior-candle"
def original(reference):return boundary(reference)-timedelta(minutes=1)
def cutoff(reference,mode):
    require(mode in ("execution","valuation"),"invalid FX mode")
    return aware(reference)+FX_GRACE if mode=="execution" else deadline(reference)
def prior_kind(reference):
    return "fx_prior_"+original(reference).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

def select_prior(archive,ref,reference,observed,mode):
    """No receive deadline; no cache or arbitrary older value. A fresh exclusive
    endpoint query selects the immediately preceding *existing* candle, even
    across gaps. Empty/failure remains a retry, not a finalized hold."""
    reference,observed=map(aware,(reference,observed))
    c=archive.read(ref);target=original(reference);end=cutoff(reference,mode)
    require(c.venue=="upbit" and c.kind==prior_kind(reference) and c.market==FX_MARKET,
            "wrong historical source or cutoff")
    require(end<aware(c.requested)<=aware(c.received)<=observed,"historical request before grace expired")
    if c.status!=200:return None
    try:
        if json.loads(c.raw)==[]:return None
        rows=payload(c.raw)
        require(len(rows)==1,"exclusive count=1 response required")
        row=rows[0];require(row.get("market")==FX_MARKET,"wrong historical market")
        st=utc_candle(row["candle_date_time_utc"]);close=st+timedelta(minutes=1)
        require(st.second==0 and st.microsecond==0 and st<target and close<=target,
                "historical candle must precede original")
        require(st<=millis(row["timestamp"])<close,"historical trade outside candle")
        return dict(fx_krw_usdt=dec(row["trade_price"],positive=True),candle_open=st,candle_close=close,
                    received=c.received,selected_offset=-int((target-st).total_seconds()//60),
                    evidence=ref,primary_failure="",fx_policy=POLICY,selection="prior_upbit",
                    historical_exclusive_to=target,mode=mode)
    except (ValueError,TypeError,KeyError,OverflowError) as exc:raise Blocked("invalid historical FX candle") from exc

def select(archive,ref,reference,observed,mode,*,fallback=None):
    """One poll for either mode. Normal decisions retain existing Bithumb
    outage proof semantics; historical fallback always queries Upbit itself."""
    c=archive.read(ref);reference,observed=map(aware,(reference,observed))
    if c.kind.startswith("fx_prior_"):
        require(fallback is None,"prior candle source must be Upbit")
        return select_prior(archive,ref,reference,observed,mode)
    require(mode in ("execution","valuation"),"invalid mode")
    if mode=="valuation":
        got=evaluation_select(archive,ref,reference,observed,fallback)
        if got is None:return None
    else:
        if observed>cutoff(reference,mode):
            # The receipt, not processing lag, determines timely eligibility.
            observed=min(observed,cutoff(reference,mode))
            if c.received>observed:return None
        try:fx=grace_fx(archive,ref,reference,observed,fallback)
        except Blocked:return None
        got=dict(fx_krw_usdt=fx.rate,candle_open=fx.candle_open,
                 candle_close=fx.candle_open+timedelta(minutes=1),received=fx.received_at,
                 selected_offset=0,evidence=fx.evidence,primary_failure=fx.primary_failure_evidence)
    return dict(got,fx_policy=POLICY,selection="original" if got["selected_offset"]==0 else "successor",mode=mode)

def convert_execution(archive,ref,reference,observed,usdt_amount,*,fallback=None):
    """USDT execution amount conversion, no later-candle path.
    Caller persists result and uses it for append-only accounting; None means
    continue acquisition rather than finalize with an invented rate."""
    got=select(archive,ref,reference,observed,"execution",fallback=fallback)
    if got is None:return None
    return dict(got,reference=aware(reference),usdt_amount=dec(usdt_amount),
                krw_amount=dec(usdt_amount)*got["fx_krw_usdt"])

class ExecutionFXJournal:
    """Isolated non-scored USDT accounting adapter. Trade/payout identity and
    signed USDT amount are immutable before conversion; each acquisition is
    append-only and replayed against its raw response. Foreign products still
    require independent admission; this class sends no orders."""
    def __init__(self,root,window):
        from pathlib import Path
        from readiness_v2 import CandidateJournal
        from dot_public_capture import Archive
        self.root=Path(root)
        require(self.root.name=="aurora-execution-fx-r"+str(window.number),"isolated execution FX path required")
        self.root.mkdir(parents=True,exist_ok=True)
        self.archive=Archive(self.root/"raw")
        self.journal=CandidateJournal(self.root/f"aurora-candidate-r{window.number}.jsonl",window)
        self.lock=self.root/"writer.lock";self.window=window
    def _lock(self):
        from contextlib import contextmanager
        import fcntl
        @contextmanager
        def lease():
            with self.lock.open("a") as f:
                fcntl.flock(f,fcntl.LOCK_EX)
                yield
        return lease()
    def _rebuild(self,expected_head=None):
        from durable_spot import timestamp,normalize
        pending={};final={}
        rows=self.journal.replay(expected_head=expected_head) if self.journal.path.exists() else []
        require(expected_head is None or rows,"missing execution FX anchor")
        for row in rows:
            body=row["body"];p=body["payload"];at=timestamp(body["at"]);id=p["id"]
            if p["command"]=="register":
                require(id not in pending and id not in final,"duplicate execution FX event")
                reference=timestamp(p["reference"])
                require(self.window.starts<=reference<self.window.ends and reference<=at,"invalid execution reference")
                pending[id]=(reference,dec(p["usdt_amount"]))
            else:
                require(p["command"]=="poll" and id in pending,"unknown or finalized execution FX event")
                reference,amount=pending[id]
                got=convert_execution(self.archive,p["primary"],reference,at,amount,fallback=p.get("fallback"))
                require(normalize(got)==p["result"],"execution FX replay mismatch")
                if got is not None:final[id]=got;del pending[id]
        return pending,final,rows
    def register(self,id,reference,usdt_amount,observed):
        from durable_spot import normalize
        reference,observed=map(aware,(reference,observed))
        with self._lock():
            pending,final,_=self._rebuild()
            require(isinstance(id,str) and bool(id) and id not in pending and id not in final,"duplicate execution FX event")
            require(self.window.starts<=reference<self.window.ends and reference<=observed,"invalid execution reference")
            return self.journal.append(observed,"trade",normalize(dict(command="register",id=id,reference=reference,
                     usdt_amount=dec(usdt_amount),policy=POLICY,score_eligible=False)))
    def poll(self,id,primary,observed,*,fallback=None):
        from durable_spot import normalize
        with self._lock():
            pending,_,_=self._rebuild();require(id in pending,"unknown or finalized execution FX event")
            reference,amount=pending[id];got=convert_execution(self.archive,primary,reference,observed,amount,fallback=fallback)
            p=normalize(dict(command="poll",id=id,primary=primary,fallback=fallback,result=got,
                        status="final" if got is not None else "acquiring",score_eligible=False))
            head=self.journal.append(observed,"correction",p)
            return got,head
    def capture_next(self,id,clock,capture):
        # No economic or ledger lock while awaiting the API.
        with self._lock():
            pending,_,_=self._rebuild();require(id in pending,"unknown or finalized execution FX event");reference,_=pending[id]
        kind=prior_kind(reference) if aware(clock())>cutoff(reference,"execution") else "fx"
        ref=capture(self.archive,"upbit",kind,FX_MARKET,timeout=4)
        return self.poll(id,ref,clock())
    def replay(self,expected_head=None):
        with self._lock():
            p,f,rows=self._rebuild(expected_head)
            return dict(pending=p,final=f,head=rows[-1]["hash"] if rows else None,score_eligible=False)

def audit_prior(archive,record,reference,verification_ref,observed):
    """Independent round-end re-query of identical exclusive cutoff. Never
    mutate finalized rows. A changed/missing source yields discrepancy, not a
    revised rate. Caller saves the verification response in the archive."""
    from durable_spot import timestamp
    require(record["selection"]=="prior_upbit" and record["fx_policy"]==POLICY,"not a 12:51 prior selection")
    require(record["evidence"]!=verification_ref,"independent historical query required")
    probe=select_prior(archive,verification_ref,reference,observed,record["mode"])
    fields=("candle_open","candle_close","fx_krw_usdt","selected_offset")
    expected=dict(record)
    for f in ("candle_open","candle_close"):
        if isinstance(expected[f],str):expected[f]=timestamp(expected[f])
    expected["fx_krw_usdt"]=dec(expected["fx_krw_usdt"])
    same=probe is not None and all(probe[f]==expected[f] for f in fields)
    return dict(matches=same,original_evidence=record["evidence"],verification_evidence=verification_ref,
                reference=aware(reference),verified_at=aware(observed),verified=probe)
