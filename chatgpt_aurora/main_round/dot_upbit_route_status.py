"""PAPER-only public wallet-status page verification; no API keys, orders,
or withdrawals. Exact official USDT + Tron row, never substitute TRX.
"""
from html.parser import HTMLParser
from datetime import timedelta,datetime,timezone
from hashlib import sha256
from pathlib import Path
from urllib.request import Request,build_opener
from urllib.error import HTTPError,URLError
import json,gzip,base64,subprocess,shutil,socket,time
from tempfile import TemporaryDirectory
from preflight import require
from durable_spot import timestamp
from dot_forward_probe import save_blob
from dot_public_capture import NoRedirect
URL="https://www.upbit.com/service_center/wallet_status"
MAX_BYTES=4*1024*1024
MAX_AGE=timedelta(seconds=60)

class TableRows(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.rows=[];self.cells=None;self.cell=None
    def handle_starttag(self,tag,attrs):
        if tag=="tr":self.cells=[]
        elif tag in ("td","th") and self.cells is not None:self.cell=[]
    def handle_data(self,data):
        if self.cell is not None:self.cell.append(data)
    def handle_endtag(self,tag):
        if tag in ("td","th") and self.cell is not None:
            self.cells.append(" ".join("".join(self.cell).split()));self.cell=None
        elif tag=="tr" and self.cells is not None:
            self.rows.append(self.cells);self.cells=None

def parse(raw):
    require(len(raw)<=MAX_BYTES,"wallet page too large")
    p=TableRows();p.feed(raw.decode("utf-8"))
    rows=[x for x in p.rows if "USDT" in x and any(v.casefold() in ("tron","trc20") for v in x)]
    require(len(rows)==1,"official USDT Tron row absent or ambiguous")
    row=rows[0];tokens={"".join(v.split()) for v in row}
    require(bool(tokens&{"입출금","출금가능","입출금가능"}) and "정상" in tokens
            and not tokens&{"일시중단","출금중단","입금가능","비활성","지연"},"official Upbit USDT Tron withdrawal not confirmed enabled")
    return row

def render_public_page():
    """Use a real installed Chrome and local ChromeDriver for a JS-rendered
    official page (after successful direct HTTP 200 only). Not a proxy, UA
    override, authentication or attempted bypass of denial.
    """
    driver=shutil.which("chromedriver")
    require(driver is not None,"public webpage renderer unavailable")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
    proc=subprocess.Popen([driver,"--port="+str(port),"--allowed-ips=127.0.0.1"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    origin="http://127.0.0.1:"+str(port);sid=None
    def call(path,method="GET",payload=None,timeout=6):
        data=None if payload is None else json.dumps(payload).encode()
        with build_opener(NoRedirect).open(Request(origin+path,data=data,method=method,headers={"Content-Type":"application/json"}),timeout=timeout) as res:
            return json.loads(res.read())["value"]
    try:
        deadline=time.monotonic()+5
        while True:
            try:call("/status",timeout=.8);break
            except (URLError,OSError,TimeoutError):
                require(time.monotonic()<deadline and proc.poll() is None,"public browser driver startup failed");time.sleep(.1)
        with TemporaryDirectory() as profile:
            value=call("/session","POST",{"capabilities":{"alwaysMatch":{"browserName":"chrome","goog:chromeOptions":{"args":["--headless=new","--disable-gpu","--no-first-run","--disable-extensions","--user-data-dir="+profile]}}}},timeout=12)
            sid=value["sessionId"]
            call("/session/"+sid+"/timeouts","POST",{"pageLoad":10000,"script":5000},timeout=4)
            call("/session/"+sid+"/url","POST",{"url":URL},timeout=15)
            deadline=time.monotonic()+12
            while time.monotonic()<deadline:
                require(call("/session/"+sid+"/url")==URL,"official wallet page redirected")
                raw=call("/session/"+sid+"/source").encode()
                if len(raw)<=MAX_BYTES:
                    try:parse(raw);return raw
                    except ValueError:pass
                    except Exception as e:
                        from preflight import Blocked
                        if not isinstance(e,Blocked):raise
                        # If a status row is present but explicitly closed,
                        # preserve it immediately, do not wait for a different state.
                        if "withdrawal not confirmed enabled" in str(e):return raw
                time.sleep(.5)
            require(False,"official USDT Tron row not rendered")
    finally:
        if sid is not None:
            try:call("/session/"+sid,"DELETE",timeout=3)
            except Exception:pass
        proc.terminate()
        try:proc.wait(timeout=3)
        except subprocess.TimeoutExpired:proc.kill();proc.wait()

def save_response(root,requested,received,status,raw,error="",transport="http"):
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    require(len(raw)<=MAX_BYTES,"wallet page too large")
    return save_blob(root,dict(kind="upbit_wallet_status",url=URL,requested=requested,received=received,status=status,
        transport=transport,raw_sha256=sha256(raw).hexdigest(),body=base64.b64encode(gzip.compress(raw,mtime=0)).decode(),error=error))

def capture(root):
    sent=datetime.now(timezone.utc)
    try:
        with build_opener(NoRedirect).open(Request(URL,headers={"Accept":"text/html","User-Agent":"MAGI-AURORA-PublicDataProbe/1.0","Cache-Control":"no-cache"}),timeout=8) as r:
            raw=r.read(MAX_BYTES+1);status=r.status
        if len(raw)>MAX_BYTES:return save_response(root,sent,datetime.now(timezone.utc),0,b"","page exceeds limit")
        if status==200:
            from preflight import Blocked
            try:parse(raw)
            except Blocked as exc:
                if "row absent or ambiguous" in str(exc):
                    # The first public request succeeded; the table may be
                    # client-rendered. Use a real browser, never retry denial.
                    try:
                        dom=render_public_page()
                        return save_response(root,sent,datetime.now(timezone.utc),200,dom,transport="browser_dom")
                    except Exception as err:
                        return save_response(root,sent,datetime.now(timezone.utc),0,b"",type(err).__name__+":"+str(err),transport="browser_dom")
        return save_response(root,sent,datetime.now(timezone.utc),status,raw)
    except (HTTPError,URLError,TimeoutError,OSError) as exc:
        # Preserve observable failure, no browser impersonation/region bypass.
        return save_response(root,sent,datetime.now(timezone.utc),getattr(exc,"code",0),b"",type(exc).__name__+":"+str(exc))

def read(root,ref,at):
    require(isinstance(ref,str) and len(ref)==64 and all(c in "0123456789abcdef" for c in ref),"missing official wallet status evidence")
    raw=(Path(root)/(ref+".json")).read_bytes();require(sha256(raw).hexdigest()==ref,"wallet status evidence altered")
    x=json.loads(raw);require(x.get("kind")=="upbit_wallet_status" and x.get("url")==URL and x.get("status")==200 and not x.get("error"),"official Upbit status unavailable")
    requested,received=timestamp(x["requested"]),timestamp(x["received"])
    require(requested<=received<=at and at-requested<=MAX_AGE,"withdrawal status stale/future")
    body=gzip.decompress(base64.b64decode(x["body"],validate=True));require(sha256(body).hexdigest()==x["raw_sha256"],"wallet response altered")
    return dict(ref=ref,row=parse(body),requested=requested,received=received)
