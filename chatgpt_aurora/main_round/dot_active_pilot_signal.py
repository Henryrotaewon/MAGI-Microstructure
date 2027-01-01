"""Fixed cross-market breadth pilot. PAPER research/data only; no order API."""
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from pathlib import Path
from statistics import median
from urllib.parse import urlencode
from urllib.request import Request,build_opener
from hashlib import sha256
import base64,gzip,json
from preflight import require
from durable_spot import timestamp,normalize
from dot_forward_probe import save_blob
from dot_public_capture import NoRedirect
ID="aurora-btc-breadth-15m-pilot-v1"
M="BTC-USDT-SWAP";MARKETS=("KRW-BTC","KRW-ETH","KRW-SOL")
STEP=timedelta(minutes=15);MAX_SIGNAL=timedelta(seconds=90)
def now():return datetime.now(timezone.utc)
def cutoff_of(at):
    t=at.astimezone(timezone.utc);return t.replace(minute=t.minute//15*15,second=0,microsecond=0)
def signal_id(cutoff):return "pilot-signal:"+cutoff.astimezone(timezone.utc).strftime("%Y%m%dT%H%MZ")
def url(m,cutoff):
    require(m in MARKETS,"wrong pilot market")
    return "https://api.upbit.com/v1/candles/minutes/15?"+urlencode(dict(market=m,count=33,to=cutoff.astimezone(timezone.utc).isoformat()))
def parse(raw,m,cutoff):
    x=json.loads(raw);require(isinstance(x,list) and len(x)==33,"missing pilot candles")
    bars=[]
    for v in x:
        require(v["market"]==m,"wrong pilot source")
        t=datetime.fromisoformat(v["candle_date_time_utc"]).replace(tzinfo=timezone.utc)
        require(t==cutoff_of(t) and t+STEP<=cutoff,"incomplete pilot candle")
        storage=datetime.fromtimestamp(int(v["timestamp"])/1000,timezone.utc)
        require(t<=storage<=t+STEP+timedelta(seconds=1),"unverified candle storage clock")
        o,h,l,c=(D(str(v[k])) for k in ("opening_price","high_price","low_price","trade_price"))
        require(D(0)<l<=min(o,c)<=max(o,c)<=h,"invalid pilot OHLC")
        bars.append((t,c))
    bars.sort()
    require(bars[-1][0]+STEP==cutoff and all(b[0]-a[0]==STEP for a,b in zip(bars,bars[1:])),"pilot candle grid missing")
    return bars[:-1]
def direction(series):
    require(set(series)==set(MARKETS) and all(len(x)==32 for x in series.values()),"incomplete pilot series")
    grid=[x[0] for x in series["KRW-BTC"]]
    require(all([a[0] for a in x]==grid for x in series.values()) and all(b-a==STEP for a,b in zip(grid,grid[1:])),"pilot series misaligned")
    ret={m:(v[-1][1]/v[-9][1]-1,v[-1][1]/v[-17][1]-1) for m,v in series.items()}
    b2,b4=ret["KRW-BTC"];side=1 if b2>=D(".0035") and b4>0 else -1 if b2<=D("-.0035") and b4<0 else 0
    breadth=sum(side*x[0]>=D(".003") for x in ret.values()) if side else 0
    med=median([side*x[0] for x in ret.values()]) if side else D(0)
    if not(side and breadth>=2 and med>=D(".0035")):side=0
    leader=sorted(("KRW-ETH","KRW-SOL"),key=lambda m:(-ret[m][0],m))[0]
    l2,l4=ret[leader]
    product=None;market=None
    if side<0:product="linear";market=M
    elif side>0:
        if l2-b2>=D(".002") and l4>0:product="spot";market=leader
        else:product="linear";market=M
    elif l2>=D(".006") and l2-b2>=D(".004") and l4>0 and b4>0 and b2>=0 and sum(x[0]>0 for x in ret.values())>=2:
        side=1;product="spot";market=leader
    return normalize(dict(strategy=ID,symbol=market,product=product,side=side,breadth=breadth,median_move=med,
        returns={m:{"2h":x[0],"4h":x[1]} for m,x in ret.items()},last_used_bar_end=grid[-1]+STEP))
def capture(root,cutoff):
    root=Path(root);root.mkdir(parents=True,exist_ok=True);refs={}
    for m in MARKETS:
        u=url(m,cutoff);sent=now()
        with build_opener(NoRedirect).open(Request(u,headers={"Accept":"application/json","User-Agent":"MAGI-AURORA-PublicDataProbe/1.0"}),timeout=8) as r:
            raw=r.read(512*1024+1);status=r.status
        got=now();require(status==200 and len(raw)<=512*1024,"pilot candle response")
        refs[m]=save_blob(root,dict(market=m,url=u,status=status,requested=sent,received=got,
            raw_sha256=sha256(raw).hexdigest(),body=base64.b64encode(gzip.compress(raw,mtime=0)).decode()))
    return refs
def read(root,refs,cutoff,observed):
    require(cutoff==cutoff_of(cutoff) and cutoff<=observed<=cutoff+MAX_SIGNAL,"pilot signal outside actual observation window")
    require(set(refs)==set(MARKETS),"pilot source count")
    series={}
    for m,ref in refs.items():
        require(isinstance(ref,str) and len(ref)==64 and all(c in "0123456789abcdef" for c in ref),"invalid pilot evidence ref")
        raw=(Path(root)/(ref+".json")).read_bytes()
        require(sha256(raw).hexdigest()==ref,"pilot evidence altered")
        p=json.loads(raw);require(p["market"]==m and p["url"]==url(m,cutoff) and p["status"]==200,"bad pilot capture")
        require(cutoff<=timestamp(p["requested"])<=timestamp(p["received"])<=observed,"pilot lookahead or pre-signal evidence")
        body=gzip.decompress(base64.b64decode(p["body"],validate=True))
        require(len(body)<=512*1024 and sha256(body).hexdigest()==p["raw_sha256"],"pilot raw altered")
        series[m]=parse(body,m,cutoff)
    return direction(series)
