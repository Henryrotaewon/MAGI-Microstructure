"""Prospective *research-only* hourly Upbit signal/actual-book observer.

Independent analytical model accounts, never summed or scored. No order API,
no official round activation, no production services. Actual observation
times, no fabricated missing intervals. Replay uses immutable exact raw bytes.
"""
import argparse,base64,gzip,json,os,fcntl
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from decimal import ROUND_DOWN
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request,build_opener
from preflight import D,ZERO,SEED_KRW,PaperLedger,Blocked,require,dec,EXTRA
from readiness_v2 import canonical,common_fee
from durable_spot import normalize,state,executable_nav
from dot_public_capture import Archive,NoRedirect,capture_public,book as public_book
from dot_strategy_replay import MARKETS,HOUR,POSITION_CAP,signal,parse

MODELS=("trend","reversion")
LOT=D("0.00000001") # analytical precision only, not a verified venue order rule
MIN_ORDER=D(5000)
def utcnow():return datetime.now(timezone.utc)
def dt(s):return datetime.fromisoformat(s)
def digest(x):return sha256(canonical(x).encode()).hexdigest()

def candle_url(m,cutoff):
    require(m in MARKETS,"unknown research market")
    return "https://api.upbit.com/v1/candles/minutes/60?"+urlencode(
        dict(market=m,count=48,to=cutoff.isoformat()))

def save_blob(root,item):
    text=canonical(item);key=sha256(text.encode()).hexdigest()
    p=root/(key+".json")
    if p.exists():require(p.read_text()==text,"candle evidence altered")
    else:
        with p.open("x") as f:f.write(text);f.flush();os.fsync(f.fileno())
    return key

def read_candles(root,refs,cutoff,signal_at):
    require(set(refs)==set(MARKETS),"missing source")
    history={};grid=None
    for m,ref in refs.items():
        require(len(ref)==64 and all(c in "0123456789abcdef" for c in ref),"bad candle ref")
        text=(root/(ref+".json")).read_text()
        require(sha256(text.encode()).hexdigest()==ref,"candle blob altered")
        p=json.loads(text)
        require(p["market"]==m and p["url"]==candle_url(m,cutoff) and p["status"]==200,
                "wrong request or response")
        require(cutoff<=dt(p["requested"])<=dt(p["received"])<=signal_at,"source clock invalid")
        raw=gzip.decompress(base64.b64decode(p["body"],validate=True))
        require(sha256(raw).hexdigest()==p["raw_sha256"],"raw altered")
        bars=parse(raw,m,cutoff);ts=[r[0] for r in bars]
        require(len(ts)==48 and ts[-1]+HOUR==cutoff and all(b-a==HOUR for a,b in zip(ts,ts[1:])),
                "source history gap")
        require(grid is None or grid==ts,"cross-market misalignment");grid=ts
        history[m]=bars[:-1]  # fixed extra one-hour delay as in historical research
    return history

def capture_candles(root,cutoff):
    refs={}
    for m in MARKETS:
        url=candle_url(m,cutoff);sent=utcnow()
        with build_opener(NoRedirect).open(Request(url,headers={"Accept":"application/json"}),timeout=8) as r:
            raw=r.read(512*1024+1);status=r.status
        got=utcnow();require(len(raw)<=512*1024 and status==200,"invalid candle response")
        refs[m]=save_blob(root,dict(market=m,url=url,status=status,requested=sent,received=got,
                     raw_sha256=sha256(raw).hexdigest(),body=base64.b64encode(gzip.compress(raw,mtime=0)).decode()))
    return refs

def quantity_for_cash(q,budget):
    """Take at most 10% shown at each ask and round analytical lot down."""
    budget=dec(budget,positive=True)
    remaining=budget/(1+common_fee("upbit","spot","KRW").rate+EXTRA);qty=ZERO
    for price,size in q.asks:
        take=min(size*D(".10"),remaining/price)
        qty+=take;remaining-=take*price
        if remaining<=0:break
    return qty.quantize(LOT,rounding=ROUND_DOWN)

class Forward:
    def __init__(self,root):
        self.root=Path(root);require(self.root.name.startswith("aurora-forward-"),"research-only directory required")
        self.root.mkdir(parents=True,exist_ok=True)
        self.candles=self.root/"candles";self.candles.mkdir(exist_ok=True)
        self.books=Archive(self.root/"books")
        self.log=self.root/"research_events.jsonl"
        self.lock=self.root/"writer.lock"

    def replay(self,expected_head=None):
        accounts={m:PaperLedger() for m in MODELS};positions={m:None for m in MODELS}
        prev=None;last=None;rows=[]
        if self.log.exists():
            for line in self.log.read_text().splitlines(keepends=True):
                require(line.endswith("\n"),"torn observation")
                row=json.loads(line);body=row["body"]
                require(body["previous"]==prev and body["seq"]==len(rows)+1 and row["hash"]==digest(body),"chain error")
                cutoff=dt(body["input"]["cutoff"])
                require(last is None or cutoff>last,"duplicate/reversed observation hour")
                out=self.apply(accounts,positions,body["input"])
                require(normalize(out)==body["output"],"forward replay discrepancy")
                rows.append(row);prev=row["hash"];last=cutoff
        if expected_head is not None:require(prev==expected_head,"external head mismatch")
        return accounts,positions,rows

    def decisions(self,accounts,positions,cutoff,history):
        out={}
        for model in MODELS:
            p=positions[model]
            arg=(p["market"],D(p["entry"]),int((cutoff-dt(p["cutoff"]))/HOUR)) if p else None
            action,m=signal(model,history,arg)
            out[model]={"action":action,"market":m}
        return out

    def apply(self,accounts,positions,inp):
        cutoff,sig=map(dt,(inp["cutoff"],inp["signal_at"]))
        require(cutoff==cutoff.replace(minute=0,second=0,microsecond=0)
                and timedelta(0)<=sig-cutoff<=HOUR+timedelta(minutes=10),"outside forward observation window")
        intent={k:v for k,v in inp.items() if k not in ("books","intent_ref","benchmark")}
        ref=digest(intent)
        require(inp["intent_ref"]==ref and (self.root/(ref+".intent.json")).read_text()==canonical(intent),
                "missing or altered pre-quote intent")
        history=read_candles(self.candles,inp["candles"],cutoff,sig)
        decisions=self.decisions(accounts,positions,cutoff,history)
        require(decisions==inp["decisions"],"signal recomputation mismatch")
        expected={d["market"] for d in decisions.values() if d["market"]}
        require(set(inp["books"])==expected,"missing/unexpected book capture")
        result={}
        for model,d in decisions.items():
            b=accounts[model];p=positions[model];act,m=d["action"],d["market"]
            if m is None:
                result[model]=dict(action="hold",reason="no qualified signal",nav_krw=b.balance("upbit","KRW"),state=state(b))
                continue
            info=inp["books"][m];at=dt(info["observed"])
            try:
                require(at>=sig and at-sig<=timedelta(seconds=30),"signal expired")
                q=public_book(self.books,info["ref"],sig,at)
                require(q.symbol==m.removeprefix("KRW-")+"/KRW","wrong market book")
                candidate=deepcopy(b);newp=p
                qty=ZERO
                if act in ("entry","exit"):
                    qty=quantity_for_cash(q,b.balance("upbit","KRW")*POSITION_CAP) if act=="entry" else b.balance("upbit",q.symbol.split("/")[0])
                    side="buy" if act=="entry" else "sell"
                    gross=candidate.depth.plan(q,side,qty,at,sig)[2]
                    require(gross>=MIN_ORDER,"minimum gross")
                    candidate.spot(q,side,qty,common_fee("upbit","spot","KRW"),at,sig,reason="forward research "+model)
                    newp=dict(market=m,entry=str(gross/qty),cutoff=cutoff.isoformat()) if act=="entry" else None
                nav=executable_nav(candidate,[q],at)
                accounts[model]=candidate;positions[model]=newp
                result[model]=dict(action=act,market=m,quantity=qty,nav_krw=nav,state=state(candidate),observed=at)
            except Blocked as exc:
                result[model]=dict(action="blocked",market=m,reason=str(exc),nav_krw=None,state=state(b),observed=at)
        benchmark=inp["benchmark"];at=dt(benchmark["observed"])
        try:
            q=public_book(self.books,benchmark["ref"],sig,at)
            require(q.symbol=="BTC/KRW","wrong benchmark")
            health=dict(valid=True,bid=q.bids[0][0],ask=q.asks[0][0],observed=at)
        except Blocked as exc:health=dict(valid=False,reason=str(exc),observed=at)
        return dict(models=result,positions=positions.copy(),benchmark=health,score_eligible=False,forward_validated=False)

    def observe(self,cutoff=None,expected_head=None):
        cutoff=cutoff or utcnow().replace(minute=0,second=0,microsecond=0)
        with self.lock.open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            accounts,positions,rows=self.replay(expected_head)
            if rows:require(expected_head is not None,"existing journal requires external expected head")
            if rows:require(cutoff>dt(rows[-1]["body"]["input"]["cutoff"]),"hour already recorded")
            refs=capture_candles(self.candles,cutoff);sig=utcnow()
            history=read_candles(self.candles,refs,cutoff,sig)
            decisions=self.decisions(accounts,positions,cutoff,history)
            inp=normalize(dict(cutoff=cutoff,signal_at=sig,candles=refs,decisions=decisions))
            # Persist signal BEFORE any quote request; immutable signal digest is
            # tied to subsequent quote receipts in the completed event.
            intent=self.root/(digest(inp)+".intent.json")
            with intent.open("x") as f:f.write(canonical(inp));f.flush();os.fsync(f.fileno())
            books={}
            for m in sorted({x["market"] for x in decisions.values() if x["market"]}):
                ref=capture_public(self.books,"upbit","book",m)
                books[m]=normalize(dict(ref=ref,observed=utcnow()))
            inp["intent_ref"]=intent.name.removesuffix(".intent.json")
            inp["books"]=books
            if "KRW-BTC" in books:inp["benchmark"]=books["KRW-BTC"]
            else:
                ref=capture_public(self.books,"upbit","book","KRW-BTC")
                inp["benchmark"]=normalize(dict(ref=ref,observed=utcnow()))
            output=normalize(self.apply(accounts,positions,inp))
            body=dict(seq=len(rows)+1,previous=rows[-1]["hash"] if rows else None,input=inp,output=output)
            row=dict(body=body,hash=digest(body))
            with self.log.open("a") as f:f.write(canonical(row)+"\n");f.flush();os.fsync(f.fileno())
            return row

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root")
    p.add_argument("--observe",action="store_true");p.add_argument("--expected-head")
    a=p.parse_args();f=Forward(a.root)
    if a.observe:row=f.observe(expected_head=a.expected_head);print(canonical(row))
    else:
        _,_,rows=f.replay(a.expected_head);print(canonical(dict(rows=len(rows),head=rows[-1]["hash"] if rows else None,score_eligible=False)))
