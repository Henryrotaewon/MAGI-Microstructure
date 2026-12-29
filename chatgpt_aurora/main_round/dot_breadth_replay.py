"""Research only. Prespecified breadth/relative-strength alternative to the
original breakout/reversion. Independent historical window BEFORE original
400-bar sample; no deployment, no hindsight fill, no scored activity.
"""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
from hashlib import sha256
import argparse,json
from dot_strategy_replay import MARKETS,HOUR,WINDOW,WARMUP,change,avg,load,fetch,replay,signal
from readiness_v2 import canonical
from preflight import require

NAME="breadth_relative_strength"

def breadth_signal(strategy,history,position=None):
    if strategy!=NAME:return signal(strategy,history,position)
    require(set(history)==set(MARKETS) and all(len(x)>=25 for x in history.values()),"warmup missing")
    c={m:[x[4] for x in rows] for m,rows in history.items()}
    r24={m:change(v[-1],v[-25]) for m,v in c.items()}
    r6={m:change(v[-1],v[-7]) for m,v in c.items()}
    btc=c["KRW-BTC"]
    risk=sum(x>0 for x in r24.values())>=2 and btc[-1]>avg(btc[-24:])
    ranked=sorted(MARKETS,key=lambda m:(r24[m],m),reverse=True)
    if position:
        m,entry,age=position
        ret=change(c[m][-1],entry)
        if not risk or m not in ranked[:2] or r6[m]<0 or ret<=D("-.02") or ret>=D(".04") or age>=24:
            return "exit",m
        return "hold",m
    m=ranked[0]
    if risk and r24[m]>D(".01") and r6[m]>D(".004") and history[m][-1][5]>=avg([x[5] for x in history[m][-13:-1]]):
        return "entry",m
    return "hold",None

def evaluate(root,original):
    t,s=load(root);to,_=load(original)
    require(t[-1]+HOUR==to[0],"sample must end at start of prior sample")
    results=[]
    for a in (len(t)-2*WINDOW,len(t)-WINDOW):
        for strategy in (NAME,"btc_hold","cash","trend","reversion"):
            for impact in (D(".001"),D(".002")):
                results.append(replay(t,s,a,a+WINDOW,strategy,impact,decision=breadth_signal))
    r=[x for x in results if x["strategy"]==NAME]
    benchmark=[x for x in results if x["strategy"]=="btc_hold"]
    qualify=all(x["return_pct"]>0 and x["mdd_pct"]<=3 and x["closed"]>=4 and x["return_pct"]>=y["return_pct"] for x,y in zip(r,benchmark))
    return dict(mode="INDEPENDENT_HISTORICAL_RESEARCH_ONLY",score_eligible=False,
                source_code_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                new_candidate_qualifies_for_forward_only=qualify,results=results)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root");p.add_argument("original")
    p.add_argument("--fetch",action="store_true");args=p.parse_args()
    if args.fetch:
        times,_=load(args.original)
        print("Prespecified code SHA256:",sha256(Path(__file__).read_bytes()).hexdigest(),flush=True)
        fetch(args.root,times[0])
    print(canonical(evaluate(args.root,args.original)))
