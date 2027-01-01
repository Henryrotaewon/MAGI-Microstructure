"""Public-only domestic spot evidence. No private or order API.
Immutable local envelopes, replayable from bytes; independent anchoring is separate.
Bithumb v1 documentation: https://apidocs.bithumb.com/reference/
"""
from base64 import b64decode, b64encode
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json, os, re, tempfile, zlib, shutil
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, Request
from preflight import Blocked, Quote, age, dec, require
from readiness_v2 import MinuteFX, aware
from dot_public_upbit import payload, millis, upbit_quote, upbit_minute_fx

HOST = {"upbit": "https://api.upbit.com", "bithumb": "https://api.bithumb.com"}
MAX_BYTES = 1024 * 1024
FX_MARKET = "KRW-USDT"
CHUNK = 24000

def body_limit(venue,kind):
    return 2*MAX_BYTES if (venue,kind)==("binance","instrument") else MAX_BYTES

def unpack_large(data, limit):
    z=zlib.decompressobj()
    raw=z.decompress(data,limit+1)
    require(len(raw)<=limit and z.eof and not z.unconsumed_tail and not z.unused_data,
            "oversized or invalid compressed evidence")
    return raw

def url_for(venue, kind, market):
    if venue == "binance":
        require(isinstance(market,str) and re.fullmatch(r"[A-Z0-9]+USDT",market),
                "only USDT linear futures public evidence")
        paths = {
            "instrument": "/fapi/v1/exchangeInfo",
            "swap_book": "/fapi/v1/depth?symbol="+market+"&limit=20",
            "mark": "/fapi/v1/premiumIndex?symbol="+market,
            "funding_history": "/fapi/v1/fundingRate?symbol="+market+"&limit=5",
        }
        require(kind in paths,"unapproved Binance endpoint")
        return "https://fapi.binance.com"+paths[kind]
    if venue == "okx":
        require(isinstance(market,str) and re.fullmatch(r"[A-Z0-9]+-USDT-SWAP",market),
                "only USDT linear swap public evidence")
        paths = {
            "instrument": "/api/v5/public/instruments?instType=SWAP&instId="+market,
            "swap_book": "/api/v5/market/books?instId="+market+"&sz=20",
            "mark": "/api/v5/public/mark-price?instType=SWAP&instId="+market,
            "funding_history": "/api/v5/public/funding-rate-history?instId="+market+"&limit=5",
            "funding_history_wide": "/api/v5/public/funding-rate-history?instId="+market+"&limit=400",
            "funding_schedule": "/api/v5/public/funding-rate?instId="+market,
            "tiers": "/api/v5/public/position-tiers?instType=SWAP&tdMode=isolated&instFamily="+market.removesuffix("-SWAP"),
        }
        if isinstance(kind,str) and re.fullmatch(r"settle_mark_[0-9]{13}",kind):
            ts=int(kind.removeprefix("settle_mark_"))
            require(ts%60000==0,"settlement mark timestamp must be exact minute")
            return "https://www.okx.com/api/v5/market/history-mark-price-candles?instId="+market+"&bar=1m&after="+str(ts+60000)+"&limit=2"
        require(kind in paths, "unapproved OKX endpoint")
        return "https://www.okx.com"+paths[kind]
    require(venue in HOST and isinstance(market,str) and re.fullmatch(r"KRW-[A-Z0-9]+",market),
            "unapproved public market")
    if kind == "book":
        return HOST[venue] + ("/v1/orderbook?markets=" + market)
    if isinstance(kind,str) and re.fullmatch(r"fx_prior_[0-9]{8}T[0-9]{6}Z",kind):
        require(venue=="upbit" and market==FX_MARKET,"historical FX must use Upbit KRW-USDT")
        from urllib.parse import urlencode
        t=datetime.strptime(kind.removeprefix("fx_prior_"),"%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        require(t.second==0,"historical cutoff must be minute-aligned")
        return HOST[venue]+"/v1/candles/minutes/1?"+urlencode(dict(market=FX_MARKET,count=1,to=t.strftime("%Y-%m-%dT%H:%M:%SZ")))
    require(kind in ("fx","fx_eval") and market == FX_MARKET, "unapproved endpoint")
    return HOST[venue] + "/v1/candles/minutes/1?market=KRW-USDT&count=" + ("8" if kind=="fx_eval" else "3")

@dataclass(frozen=True)
class Capture:
    venue: str
    kind: str
    market: str
    url: str
    requested: datetime
    received: datetime
    status: int
    raw: bytes
    error: str = ""

    def validate(self):
        require(self.url == url_for(self.venue,self.kind,self.market), "URL mismatch")
        require(aware(self.requested) <= aware(self.received), "request clock mismatch")
        require(type(self.status) is int and (self.status == 0 or 100 <= self.status <= 599),
                "invalid HTTP status")
        require(type(self.raw) is bytes and len(self.raw) <= body_limit(self.venue,self.kind), "bad body")
        require((self.status == 200 and not self.error) or
                (self.status != 200 and isinstance(self.error,str) and bool(self.error)),
                "failure evidence missing")

    def encode(self):
        self.validate()
        body=(dict(raw_z=b64encode(zlib.compress(self.raw,9)).decode("ascii"))
              if len(self.raw)>MAX_BYTES else dict(raw=b64encode(self.raw).decode("ascii")))
        return json.dumps(dict(venue=self.venue,kind=self.kind,market=self.market,url=self.url,
            requested=self.requested.isoformat(),received=self.received.isoformat(),status=self.status,
            **body,raw_sha256=sha256(self.raw).hexdigest(),
            error=self.error),sort_keys=True,separators=(",",":")).encode()

    @classmethod
    def decode(cls,data):
        try:
            item=json.loads(data)
            if "raw_z" in item:
                require((item.get("venue"),item.get("kind"))==("binance","instrument"),"unexpected compressed source")
                raw=unpack_large(b64decode(item.pop("raw_z"),validate=True),body_limit(item["venue"],item["kind"]))
            else:raw=b64decode(item.pop("raw"),validate=True)
            require(item.pop("raw_sha256")==sha256(raw).hexdigest(),"raw altered")
            for k in ("requested","received"):item[k]=datetime.fromisoformat(item[k])
            result=cls(raw=raw,**item)
            require(result.encode()==data,"noncanonical evidence")
            return result
        except (ValueError,TypeError,KeyError,zlib.error) as exc:
            raise Blocked("invalid evidence envelope") from exc

class Archive:
    def __init__(self, directory):
        self.path=Path(directory)
        self.path.mkdir(parents=True,exist_ok=True)

    def save(self,capture):
        data=capture.encode()
        digest=sha256(data).hexdigest()
        target=self.path/(digest+".json")
        # Only large Binance full exchangeInfo needs split portable files.
        if len(capture.raw)>MAX_BYTES:
            final=self.path/(digest+".parts")
            tmp=Path(tempfile.mkdtemp(dir=self.path,prefix=".parts-"))
            try:
                for i,start in enumerate(range(0,len(data),CHUNK)):
                    with (tmp/f"{i:04d}.part").open("xb") as f:
                        f.write(data[start:start+CHUNK]);f.flush();os.fsync(f.fileno())
                d=os.open(tmp,os.O_RDONLY)
                try:os.fsync(d)
                finally:os.close(d)
                try:os.rename(tmp,final)
                except OSError:
                    require(final.is_dir() and self.read("sha256:"+digest).encode()==data,"split archive conflict")
                d=os.open(self.path,os.O_RDONLY)
                try:os.fsync(d)
                finally:os.close(d)
            finally:
                if tmp.exists():shutil.rmtree(tmp)
            return "sha256:"+digest
        fd,temp=tempfile.mkstemp(dir=self.path,prefix=".capture-")
        try:
            with os.fdopen(fd,"wb") as f:
                f.write(data);f.flush();os.fsync(f.fileno())
            try:os.link(temp,target)
            except FileExistsError:
                require(target.read_bytes()==data,"archive collision or alteration")
            dirfd=os.open(self.path,os.O_RDONLY)
            try:os.fsync(dirfd)
            finally:os.close(dirfd)
        finally:
            os.unlink(temp)
        return "sha256:"+digest

    def read(self,ref):
        require(isinstance(ref,str) and re.fullmatch(r"sha256:[0-9a-f]{64}",ref),"bad evidence ID")
        try:
            target=self.path/(ref[7:]+".json")
            parts=self.path/(ref[7:]+".parts")
            require(not (target.exists() and parts.exists()),"ambiguous evidence")
            if parts.is_dir():
                files=sorted(parts.iterdir())
                require(0<len(files)<=128 and all(p.name==f"{i:04d}.part" and p.is_file() and
                        0<p.stat().st_size<=CHUNK and (i==len(files)-1 or p.stat().st_size==CHUNK)
                        for i,p in enumerate(files)),"unclosed or malformed evidence parts")
                data=b"".join(p.read_bytes() for p in files)
            else:data=target.read_bytes()
        except OSError as exc:raise Blocked("missing evidence") from exc
        require(sha256(data).hexdigest()==ref[7:],"evidence altered")
        return Capture.decode(data)

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def capture_public(archive,venue,kind,market,timeout=4):
    """GET allowlisted public endpoint and persist success/failure before use."""
    url=url_for(venue,kind,market)
    requested=datetime.now(timezone.utc)
    raw=b"";status=0;error=""
    limit=body_limit(venue,kind)
    try:
        # Restore the existing honest public API application identity from
        # research/autonomous.py. Do not impersonate a browser or change egress.
        headers={"Accept":"application/json"}
        if venue=="okx":headers["User-Agent"]="MAGI-AURORA-PublicDataProbe/1.0"
        with build_opener(NoRedirect).open(Request(url,headers=headers),timeout=timeout) as r:
            status=r.status;raw=r.read(limit+1)
            if status!=200:error="HTTP "+str(status)
    except HTTPError as exc:
        status=exc.code;error="HTTP "+str(status)
        with exc:raw=exc.read(limit+1)
    except (URLError,TimeoutError,OSError) as exc:
        error=type(exc).__name__
    received=datetime.now(timezone.utc)
    if len(raw)>limit:
        # Discard oversized body explicitly; never treat it as a valid response.
        status=0;raw=b"";error="oversized response"
    return archive.save(Capture(venue,kind,market,url,requested,received,status,raw,error))

def book(archive,ref,signal,now):
    c=archive.read(ref)
    require(c.venue in HOST and c.kind=="book" and c.status==200,"book response failed")
    if c.venue=="upbit":
        return upbit_quote(c.raw,c.market,c.requested,c.received,signal,now)[0]
    require(aware(signal)<aware(c.requested)<=aware(c.received)<=aware(now),"request must follow signal")
    age(now,c.requested)
    rows=[r for r in payload(c.raw) if r.get("market")==c.market]
    require(len(rows)==1,"missing or duplicate Bithumb market")
    row=rows[0]
    try:
        require(dec(row.get("level",0))==0,"grouped book prohibited")
        units=row["orderbook_units"]
        require(isinstance(units,list),"invalid levels")
        bids=tuple((dec(u["bid_price"],positive=True),dec(u["bid_size"],positive=True)) for u in units)
        asks=tuple((dec(u["ask_price"],positive=True),dec(u["ask_size"],positive=True)) for u in units)
        q=Quote("bithumb",c.market.removeprefix("KRW-")+"/KRW","spot",
                f"bithumb:{c.market}:{row['timestamp']}",millis(row["timestamp"]),c.received,bids,asks)
        q.validate(now,signal)
        return q
    except (KeyError,TypeError,OverflowError) as exc:
        raise Blocked("incomplete Bithumb response") from exc

def _fx(c,ref,now,primary_failure=""):
    require(c.kind=="fx" and c.market==FX_MARKET and c.status==200,"FX response failed")
    # Same v1 minute response field schema; primary parser enforces exact completed minute.
    parsed=upbit_minute_fx(c.raw,c.requested,c.received,now)
    result=MinuteFX(c.venue,parsed.rate,parsed.candle_open,parsed.received_at,ref,primary_failure)
    result.validate(now)
    return result

def fx(archive,primary_ref,now,fallback_ref=None):
    primary=archive.read(primary_ref)
    require(primary.venue=="upbit" and primary.kind=="fx","Upbit FX attempt required")
    boundary=aware(now).replace(second=0,microsecond=0)
    require(boundary<=aware(primary.requested)<=aware(primary.received)<=aware(now),
            "Upbit attempt from wrong minute")
    try:return _fx(primary,primary_ref,now)
    except Blocked:
        if fallback_ref is None or primary.status==200:raise
    fallback=archive.read(fallback_ref)
    require(fallback.venue=="bithumb" and aware(primary.received)<=aware(fallback.requested),
            "Bithumb fallback must follow failed primary attempt")
    return _fx(fallback,fallback_ref,now,primary_ref)
