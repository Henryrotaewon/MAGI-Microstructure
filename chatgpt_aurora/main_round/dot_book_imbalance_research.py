"""Prespecified forward-only BTC book pressure experiment, no account or strategy promotion.
One independent observation per hour, 55-65 minute later exit evidence.
No official trades or pricing assumption from candles.
"""
from datetime import datetime,timezone,timedelta
from decimal import Decimal as D
from pathlib import Path
from hashlib import sha256
import argparse,json
from preflight import Depth,Blocked,require
from readiness_v2 import canonical
from dot_public_capture import Archive,capture_public,book
MARKET="KRW-BTC"
QTY=D(".001")
LEVELS=5
IMBALANCE=D(".65")
SPREAD_CAP=D(".0005")
SIDE_COST=D(".001") # host 0.05% taker + 0.05% additional per side
STRESS=D(".001") # additional sensitivity, not scored cost
def now():return datetime.now(timezone.utc)
def ts(s):return datetime.fromisoformat(s)
def hashobj(x):return sha256(canonical(x).encode()).hexdigest()
def pressure(q):
    require(len(q.bids)>=LEVELS and len(q.asks)>=LEVELS,"insufficient depth levels")
    b=sum(p*s for p,s in q.bids[:LEVELS]);a=sum(p*s for p,s in q.asks[:LEVELS])
    return b/(b+a),(q.asks[0][0]-q.bids[0][0])/((q.asks[0][0]+q.bids[0][0])/2)
def observation(archive,ref,trigger):
    c=archive.read(ref);q=book(archive,ref,trigger,c.received)
    require(c.market==MARKET and c.venue=="upbit","wrong research product")
    return q,c
def initial(archive,pre,feature_ref,signal,entry_ref):
    q,c=observation(archive,feature_ref,pre)
    require(c.received<=signal,"feature unavailable at signal")
    i,s=pressure(q);eligible=i>=IMBALANCE and s<=SPREAD_CAP
    e,ec=observation(archive,entry_ref,signal)
    require(e.update_id!=q.update_id and e.venue_at>q.venue_at,"entry book not independently updated")
    gross=Depth().plan(e,"buy",QTY,ec.received,signal)[2]
    return dict(study="BTC_DEPTH_PRESSURE_V1",score_eligible=False,pre=pre,feature_ref=feature_ref,
                signal=signal,entry_ref=entry_ref,entry_at=ec.received,qty=QTY,imbalance=i,spread=s,
                selected_long=eligible,entry_gross=gross,entry_cost=gross*(1+SIDE_COST),
                entry_stress_cost=gross*(1+SIDE_COST+STRESS))
def outcome(archive,initial_row,exit_signal,exit_ref):
    p=initial_row["body"];require(initial_row["hash"]==hashobj(p),"initial anchor mismatch")
    check=initial(archive,ts(p["pre"]),p["feature_ref"],ts(p["signal"]),p["entry_ref"])
    require(json.loads(canonical(check))==p,"initial replay mismatch")
    q,c=observation(archive,exit_ref,exit_signal)
    age=c.received-ts(p["entry_at"]);require(timedelta(minutes=55)<=age<=timedelta(minutes=65),"missed exit horizon; no backfill")
    gross=Depth().plan(q,"sell",QTY,c.received,exit_signal)[2]
    base=gross*(1-SIDE_COST)/D(p["entry_cost"])-1
    stress=gross*(1-SIDE_COST-STRESS)/D(p["entry_stress_cost"])-1
    return dict(score_eligible=False,initial_hash=initial_row["hash"],exit_ref=exit_ref,exit_signal=exit_signal,
                exit_at=c.received,bench_return=base,bench_stress_return=stress,
                selective_return=base if p["selected_long"] else D(0),
                selective_stress_return=stress if p["selected_long"] else D(0))
def run_initial(root):
    root=Path(root);root.mkdir(parents=True,exist_ok=False);a=Archive(root/"books")
    pre=now();f=capture_public(a,"upbit","book",MARKET);sig=now()
    # Wait briefly to ensure a distinct exchange update; do not use old book.
    import time;time.sleep(.6)
    e=capture_public(a,"upbit","book",MARKET)
    try:row=initial(a,pre,f,sig,e)
    except Blocked as exc:
        row=dict(score_eligible=False,status="BLOCKED",reason=str(exc),pre=pre,signal=sig,feature_ref=f,entry_ref=e)
    out=dict(body=row,hash=hashobj(row));(root/"initial.json").write_text(canonical(out)+"\n")
    return out
def run_exit(root,expected):
    root=Path(root);a=Archive(root/"books");p=json.loads((root/"initial.json").read_text())
    require(p["hash"]==expected and hashobj(p["body"])==expected,"prior external anchor mismatch")
    require("selected_long" in p["body"],"no valid initial observation")
    require(not (root/"exit.json").exists(),"exit already attempted")
    sig=now();r=capture_public(a,"upbit","book",MARKET)
    try:o=outcome(a,p,sig,r)
    except Blocked as exc:o=dict(score_eligible=False,status="BLOCKED",reason=str(exc),initial_hash=expected,exit_ref=r,exit_signal=sig)
    out=dict(body=o,hash=hashobj(o));(root/"exit.json").write_text(canonical(out)+"\n");return out
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--exit-head");a=p.parse_args()
    print(canonical(run_exit(a.root,a.exit_head) if a.exit_head else run_initial(a.root)))
