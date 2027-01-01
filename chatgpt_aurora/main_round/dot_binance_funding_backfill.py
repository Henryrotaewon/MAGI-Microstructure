"""Public Binance exact realized funding range archive (BTCUSDT only, PAPER).
No private/account endpoints. The next-funding estimate is never a payment.
"""
from datetime import datetime,timedelta,timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener,Request
from urllib.error import HTTPError,URLError
from base64 import b64encode,b64decode
import json,os,tempfile
from preflight import require,dec,Blocked,ZERO
from readiness_v2 import aware,canonical
from durable_spot import timestamp,normalize
from dot_public_upbit import millis
from dot_public_capture import NoRedirect
MARKET="BTCUSDT"
URL="https://fapi.binance.com/fapi/v1/fundingRate"
LIMIT=1000
def milliseconds(t):return int(aware(t).timestamp()*1000)
def url(start,end):
    start,end=map(aware,(start,end))
    require(start<=end and end-start<=timedelta(days=8),"bounded funding range")
    return URL+"?"+urlencode(dict(symbol=MARKET,startTime=milliseconds(start),endTime=milliseconds(end),limit=LIMIT))
def capture(root,start,end,timeout=5):
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    u=url(start,end);req=datetime.now(timezone.utc);status=0;raw=b"";error=""
    require(end<=req,"future funding window")
    try:
        with build_opener(NoRedirect).open(Request(u,headers={"Accept":"application/json"}),timeout=timeout) as r:
            status=r.status;raw=r.read(512*1024+1)
    except HTTPError as exc:
        status=exc.code;raw=exc.read(512*1024+1);error="HTTP "+str(status)
    except (URLError,OSError,TimeoutError) as exc:error=type(exc).__name__
    if len(raw)>512*1024:status=0;raw=b"";error="oversized"
    got=datetime.now(timezone.utc)
    body=normalize(dict(url=u,start=start,end=end,requested=req,received=got,status=status,
        raw=b64encode(raw).decode(),raw_sha256=sha256(raw).hexdigest(),error=error))
    data=canonical(body).encode();ref=sha256(data).hexdigest();p=root/(ref+".json")
    if not p.exists():
        fd,temp=tempfile.mkstemp(dir=root)
        try:
            with os.fdopen(fd,"wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
            try:os.link(temp,p)
            except FileExistsError:require(p.read_bytes()==data,"archive collision")
        finally:os.unlink(temp)
    return "sha256:"+ref
def read(root,ref,at):
    require(isinstance(ref,str) and len(ref)==71 and ref.startswith("sha256:") and all(x in "0123456789abcdef" for x in ref[7:]),"bad funding range reference")
    p=Path(root)/(ref[7:]+".json");require(p.is_file(),"missing range evidence");raw=p.read_bytes()
    require(sha256(raw).hexdigest()==ref[7:],"range evidence altered");b=json.loads(raw)
    s,e=timestamp(b["start"]),timestamp(b["end"]);req,got=timestamp(b["requested"]),timestamp(b["received"])
    require(b["url"]==url(s,e) and s<=e<=req<=got<=at,"funding query clock or source mismatch")
    payload=b64decode(b["raw"],validate=True);require(sha256(payload).hexdigest()==b["raw_sha256"],"funding payload altered")
    require(b["status"]==200 and not b["error"],"funding history unavailable")
    try:x=json.loads(payload)
    except ValueError as exc:raise Blocked("invalid funding response") from exc
    require(isinstance(x,list) and len(x)<LIMIT,"range truncated or invalid")
    parsed=[]
    for r in x:
        require(isinstance(r,dict) and r.get("symbol")==MARKET and r.get("rateType","Regular")=="Regular","funding identity/type")
        t=millis(r["fundingTime"]);require(s<=t<=e and (not parsed or parsed[-1][0]<t),"funding range order or duplicate")
        parsed.append((t,dec(r["fundingRate"]),dec(r["markPrice"],positive=True)))
    return s,e,parsed

class FundingTracker:
    """Expected next schedule is only a watcher, actual realized rows establish
    charge timestamps. Persist the expectations via the journal. No speculative
    funding and no duplicate application; unresolved matured expectations block
    NEW risk only; liquidation/risk reduction do not consult this gate."""
    def __init__(self):
        self.expected={};self.resolved={}
    def observe(self,c,at):
        from dot_binance_public import data,mark
        _,t=mark(c,MARKET,at);x=data(c,"mark",MARKET)
        due=millis(x["nextFundingTime"]);require(t<due<=t+timedelta(days=1),"invalid next funding clock")
        return due
    def register(self,due,proof,at):
        require(due>at and proof,"funding schedule must be future and evidenced")
        if due in self.expected:return False
        require(due not in self.resolved,"schedule already resolved")
        self.expected[due]=proof;return True
    def pending(self,at):
        return [x for x in sorted(self.expected) if x<=at]
    def reconcile(self,s,e,rows,holdings,done,at):
        """Return all actual rows whose position history was exposed, even after
        position close. An expected settlement is matched only within its exact
        UTC minute, using actual timestamp/mark/rate for amount. No matching row
        is NOT proof of zero; keep expected future/overdue until resolved."""
        require(s<=e<=at,"range clock")
        events=[]
        for t,r,m in rows:
            if t not in done and any(a<t for a,_,_ in holdings):events.append((t,r,m))
        for due in self.pending(at):
            if s<=due<=e:
                hits=[t for t,_,_ in rows if t.replace(second=0,microsecond=0)==due.replace(second=0,microsecond=0)]
                require(len(hits)<=1,"multiple settlements in expected minute")
                if hits and hits[0] in done.union({t for t,_,_ in events}):
                    self.resolved[due]=hits[0];del self.expected[due]
        return events
    def state(self):
        return normalize(dict(expected=[dict(at=t,evidence=e) for t,e in sorted(self.expected.items())],
                              resolved=[dict(expected=t,actual=a) for t,a in sorted(self.resolved.items())]))
