"""Host 2026-12-30 11:06 KST. Evaluation only; execution uses grace_fx.
All selected candles must be completed when actually received. No scoring.
"""
from datetime import timedelta
import json
from preflight import Blocked,dec,require
from readiness_v2 import aware
from dot_public_upbit import payload,utc_candle,millis
from dot_public_capture import FX_MARKET
from dot_fx_grace import FX_GRACE

POLICY="henry-2026-12-30-1106-valuation-only"

def boundary(reference):return aware(reference).replace(second=0,microsecond=0)
def deadline(reference):return boundary(reference)+timedelta(minutes=6)

def select(archive,primary,reference,observed,fallback=None):
    """One immutable poll. The earliest valid candle in this response wins;
    original has precedence until an append-only finalization occurs.
    Missing original in HTTP 200 is not an outage or fallback authorization.
    """
    reference,observed=map(aware,(reference,observed));b=boundary(reference)
    require(reference<=observed,"poll before evaluation")
    def checked(ref,venue):
        c=archive.read(ref)
        require(c.venue==venue and c.kind=="fx_eval" and c.market==FX_MARKET,"wrong evaluation FX evidence")
        require(b<=aware(c.requested)<=aware(c.received)<=observed,"invalid FX evidence clocks")
        return c
    p=checked(primary,"upbit");c=p;ref=primary;failure=""
    if fallback:
        require(p.status!=200,"no documented primary failure")
        c=checked(fallback,"bithumb");ref=fallback;failure=primary
        require(p.received<=c.requested,"fallback precedes primary failure")
    if c.status!=200:return None
    if c.received>deadline(reference):return None
    choices={}
    try:
        if json.loads(c.raw)==[]:return None
        for row in payload(c.raw):
            if row.get("market")!=FX_MARKET:continue
            st=utc_candle(row["candle_date_time_utc"]);end=st+timedelta(minutes=1)
            delta=(st-(b-timedelta(minutes=1))).total_seconds()
            if delta not in (0,60,120,180,240,300):continue
            if end>c.received:continue
            if delta and c.received<reference+FX_GRACE:continue
            require(st<=millis(row["timestamp"])<end,"trade outside selected candle")
            require(st not in choices,"duplicate FX candle")
            choices[st]=(dec(row["trade_price"],positive=True),int(delta//60))
    except (ValueError,TypeError,KeyError,OverflowError) as exc:raise Blocked("invalid valuation FX candle") from exc
    if not choices:return None
    st=min(choices);rate,offset=choices[st]
    return dict(fx_krw_usdt=rate,candle_open=st,candle_close=st+timedelta(minutes=1),
                received=c.received,selected_offset=offset,evidence=ref,primary_failure=failure,
                fx_policy=POLICY)
