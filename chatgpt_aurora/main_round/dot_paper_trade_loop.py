"""Explicit non-scored single-ledger PAPER trade-path rehearsal only.

No strategy is promoted. A small, fixed BTC quantity exercises signal -> durable
intent -> newly received public book -> atomic simulated fill and executable NAV
-> fixed-minute FX/hold -> independent replay. No account credentials/order API.
"""
import argparse,json,os
from datetime import datetime,timezone
from hashlib import sha256
from pathlib import Path
from preflight import D,SEED_KRW,require,dec
from readiness_v2 import canonical
from durable_spot import timestamp
from round_entrypoint import checked_shadow
from dot_slot_scheduler import HostMDDShadowScheduler,ValuationShadowScheduler,PriorValuationShadowScheduler
from dot_valuation_fx import POLICY
from dot_fx_1251 import POLICY as PRIOR_POLICY
from dot_public_capture import capture_public,book as public_book
from dot_spot_runtime import CapturedSpot

MARKET="KRW-BTC"
QTY=D(".0002")
MAX_BUY_KRW=D("50000")
LABEL="explicit_non_scored_pipeline_test"

def now():return datetime.now(timezone.utc)

def save_intent(root,body):
    raw=(canonical(body)+"\n").encode()
    digest=sha256(raw).hexdigest()
    p=Path(root)/(digest+".paper_intent.json")
    with p.open("xb") as f:
        f.write(raw);f.flush();os.fsync(f.fileno())
    fd=os.open(str(p.parent),os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)
    return digest

def verify_intent(root,digest,row,runner):
    p=Path(root)/(digest+".paper_intent.json")
    require(p.is_file() and not p.is_symlink(),"missing intent")
    raw=p.read_bytes();require(sha256(raw).hexdigest()==digest,"intent tampered")
    d=json.loads(raw);body=row["body"];item=body["payload"];inp=item["inputs"]
    require(d["label"]==LABEL and d["market"]==MARKET and
            d["side"]==inp["side"] and dec(d["quantity"])==dec(inp["quantity"])==QTY
            and d["expected_head"]==body["previous"] and
            timestamp(d["signal"])==timestamp(inp["signal"])
            and item["id"]=="paper:"+digest and inp["reason"]=="paper-intent:"+digest,
            "intent mismatch")
    ref=inp["execution"];cap=runner.archive.read(ref)
    require(cap.market==MARKET and cap.venue=="upbit" and cap.requested>=timestamp(d["signal"]),
            "post-signal book evidence required")
    return d

def inspect(root,metadata,head):
    w=checked_shadow(root,metadata,head);runner=CapturedSpot(root,w)
    state,verified=runner.replay(head)
    fills=[]
    with runner._locked():
        _,_,_,_,rows=runner._rebuild(expected_head=head)
        for row in rows[1:]:
            item=row["body"]["payload"]
            if item["command"]!="fill":continue
            reason=item["inputs"]["reason"]
            require(reason.startswith("paper-intent:"),"foreign fill in pipeline rehearsal")
            fills.append(verify_intent(root,reason.split(":",1)[1],row,runner))
    report=runner.host_rank_mdd()
    runner.replay(head)
    return dict(score_eligible=False,mode=LABEL,head=verified,state=state,
                verified_intents=fills,rank_mdd=report)

def step(root,metadata,head,side,*,clock=now,capture=capture_public,valuation_v2=False,valuation_v3=False):
    require(side in ("buy","sell"),"only explicit rehearsal actions")
    w=checked_shadow(root,metadata,head);s=(PriorValuationShadowScheduler if valuation_v3 else ValuationShadowScheduler if valuation_v2 else HostMDDShadowScheduler)(root,w,clock=clock,
                                                                 capture=capture,allow_one_holding=True)
    with s.lease():
        state,_=s.runner.replay(head)
        balances={(v,a):dec(q) for v,a,q in state["balances"]}
        require(all(v=="upbit" and a in ("BTC","KRW") for v,a in balances),
                "isolated BTC/KRW test only")
        require((side=="buy" and balances.get(("upbit","BTC"),D(0))==0) or
                (side=="sell" and balances.get(("upbit","BTC"),D(0))==QTY),
                "unexpected rehearsal inventory")
        pending=s.runner.pending_fx()
        policy=PRIOR_POLICY if valuation_v3 else POLICY if valuation_v2 else None
        require(all(v.get("policy")==policy for v in pending.values()) if policy else not pending,"legacy pending FX must be resolved or held")
        signal=clock()
        require(w.starts<signal<w.ends,"outside rehearsal")
        digest=save_intent(root,dict(label=LABEL,market=MARKET,quantity=QTY,side=side,
                    signal=signal,expected_head=head))
        ref=capture(s.runner.archive,"upbit","book",MARKET,timeout=4)
        observed=clock()
        q=public_book(s.runner.archive,ref,signal,observed)
        if side=="buy":
            # Check all asks conservatively; execution engine applies exact VWAP.
            require(QTY*max(p for p,_ in q.asks)*(1+D(".001"))<=MAX_BUY_KRW,"rehearsal budget exceeded")
        out,new=s.runner.fill("paper:"+digest,execution=ref,books=[ref],fx=None,quantity=QTY,
                   side=side,signal=signal,observed=observed,reason="paper-intent:"+digest,expected_head=head,valuation_policy=policy)
        settled=dict(pending=True,head=new) if policy else s.settle("paper:"+digest,observed)
        return dict(score_eligible=False,mode=LABEL,intent=digest,fill=out,fill_head=new,
                    settlement=settled,head=settled["head"])

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root");p.add_argument("--window",required=True);p.add_argument("--expected-head",required=True)
    p.add_argument("--rehearsal-side",choices=["buy","sell"])
    p.add_argument("--valuation-v2",action="store_true");p.add_argument("--valuation-v3",action="store_true");a=p.parse_args()
    out=step(a.root,a.window,a.expected_head,a.rehearsal_side,valuation_v2=a.valuation_v2,valuation_v3=a.valuation_v3) if a.rehearsal_side else inspect(a.root,a.window,a.expected_head)
    print(canonical(out))
if __name__=="__main__":main()
