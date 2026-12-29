"""Fixed-minute FX: allow delayed acquisition, never substitute a different minute.

Host-confirmed 60-second receipt/finalization grace; the candidate runner
remains non-scoring until shared common test and operational approval.
"""
from datetime import timedelta
from preflight import Blocked, dec, require
from readiness_v2 import aware, MinuteFX
from dot_public_upbit import payload, millis, utc_candle
from dot_public_capture import FX_MARKET

FX_GRACE=timedelta(seconds=60)

def grace_fx(archive, primary_ref, reference, finalized, fallback_ref=None):
    """Select the previous *completed minute at reference*, not at receipt.

    A read can complete in the following minute; the target minute never
    changes. An observed successful Upbit response takes priority. Both
    request and receipt clocks are checked and any fallback is sequential.
    """
    reference,finalized=map(aware,(reference,finalized))
    boundary=reference.replace(second=0,microsecond=0)
    target=boundary-timedelta(minutes=1)
    require(timedelta(0)<=finalized-reference<=FX_GRACE,"FX finalization outside grace")
    def checked(ref,venue):
        c=archive.read(ref)
        require(c.venue==venue and c.kind=="fx" and c.market==FX_MARKET,"wrong FX evidence")
        require(boundary<=aware(c.requested)<=aware(c.received)<=finalized,
                "FX request/receipt outside permitted observation")
        return c
    def parse(c,ref,failure=""):
        require(c.status==200,"FX HTTP failure")
        matches=[]
        try:
            for row in payload(c.raw):
                if row.get("market")!=FX_MARKET:continue
                start=utc_candle(row["candle_date_time_utc"])
                if start!=target:continue
                require(start<=millis(row["timestamp"])<boundary,"trade outside fixed minute")
                matches.append((start,dec(row["trade_price"],positive=True)))
            require(len(matches)==1,"fixed preceding FX minute missing or duplicate")
        except (ValueError,TypeError,KeyError,OverflowError) as exc:
            raise Blocked("invalid fixed-minute candle") from exc
        return MinuteFX(c.venue,matches[0][1],matches[0][0],c.received,ref,failure)
    p=checked(primary_ref,"upbit")
    try:return parse(p,primary_ref)
    except Blocked:
        # A valid HTTP 200 response missing the fixed minute is not proof of
        # an outage (could be no trades). No preceding-minute substitution.
        if fallback_ref is None or p.status==200:raise
    f=checked(fallback_ref,"bithumb")
    require(aware(p.received)<=aware(f.requested),"fallback precedes failed primary")
    return parse(f,fallback_ref,primary_ref)
