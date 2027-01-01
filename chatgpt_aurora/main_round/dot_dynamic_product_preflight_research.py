"""Independent public market product preflight evidence. No orders."""
import urllib.request,json,time
from pathlib import Path
from hashlib import sha256
from decimal import Decimal as D
from concurrent.futures import ThreadPoolExecutor
P=Path("product_preflight_evidence");P.mkdir(exist_ok=True)
def get(url):
    start=time.time()
    with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"MAGI-AURORA-PublicDataProbe/1.0","Accept":"application/json"}),timeout=6) as r:
        raw=r.read(2000000);st=r.status
    assert st==200
    h=sha256(raw).hexdigest();(P/(h+".json")).write_bytes(raw)
    return json.loads(raw),dict(url=url,hash=h,requested=start,received=time.time())
def one(url):
    x,p=get(url);assert x["code"]=="0" and x["data"];return x["data"][0],p
def log(k,obj):
    s=k+" "+json.dumps(obj,default=str,ensure_ascii=False)
    print(s,flush=True)
    with (P/"summary.jsonl").open("a") as f:f.write(s+"\n")
def okx(s):
    host="https://www.okx.com/api/v5/"
    try:
        o,op=one(host+"public/instruments?instType=SWAP&instId="+s)
        t,tp=get(host+"public/position-tiers?instType=SWAP&tdMode=isolated&instFamily="+s.replace("-SWAP",""))
        mark,mp=one(host+"public/mark-price?instType=SWAP&instId="+s)
        f,fp=one(host+"public/funding-rate?instId="+s)
        h,hp=get(host+"public/funding-rate-history?instId="+s+"&limit=3")
        assert t["code"]=="0" and t["data"] and h["code"]=="0"
        assert o["ctType"]=="linear" and o["state"]=="live" and mark["instId"]==s and f["instId"]==s
        face=D(o["ctVal"])*D(o.get("ctMult") or 1);q=D(500)/D(mark["markPx"])/face
        tiers=[z for z in t["data"] if D(z["minSz"])<=q<=D(z["maxSz"])]
        assert tiers;z=tiers[0]
        log("PRODUCT",dict(venue="OKX",symbol=s,contract_face=face,lot=o["lotSz"],min=o["minSz"],mark=mark["markPx"],max_lev=z["maxLever"],mmr=z["mmr"],funding=f["fundingRate"],next=f["fundingTime"],funding_history=[x.get("realizedRate") for x in h["data"]],proof=[op,tp,mp,fp,hp],scope="preflight only"))
    except Exception as e:log("BLOCK",dict(venue="OKX",symbol=s,error=type(e).__name__+":"+str(e)))
def gate(s):
    host="https://api.gateio.ws/api/v4/futures/usdt/"
    try:
        x,xp=get(host+"contracts/"+s);t,tp=get(host+"risk_limit_tiers?contract="+s)
        assert x["name"]==s and not x.get("in_delisting") and t
        z=next(y for y in t if D(y["risk_limit"])>=D(500))
        log("PRODUCT",dict(venue="Gate",symbol=s,contract_face=x["quanto_multiplier"],mark=x["mark_price"],min=x.get("order_size_min"),max_lev=z["leverage_max"],mmr=z["maintenance_rate"],deduction=z.get("deduction"),funding=x["funding_rate"],next=x.get("funding_next_apply"),fee=x.get("taker_fee_rate"),proof=[xp,tp],scope="preflight only"))
    except Exception as e:log("BLOCK",dict(venue="Gate",symbol=s,error=type(e).__name__+":"+str(e)))
with ThreadPoolExecutor(max_workers=4) as ex:
    list(ex.map(okx,["BICO-USDT-SWAP","RIVER-USDT-SWAP","TRIA-USDT-SWAP","BTW-USDT-SWAP"]))
    list(ex.map(gate,["MAGMA_USDT","WLD_USDT","BANANA_USDT","BTW_USDT"]))
try:
    x,xp=get("https://api.digitalx.miraeasset.com/v2/currencies")
    for z in x["data"]:
        if z["name"].upper() in ("MOCA","TAIKO","STRK","MINA","BTC","ETH","DOGE"):
            log("CURRENCY",dict(venue="DigitalX",symbol=z["name"],networks=z.get("networkList"),proof=xp))
except Exception as e:log("BLOCK",dict(venue="DigitalX",error=str(e)))
try:
    x,xp=get("https://api.coinone.co.kr/public/v2/currencies")
    for z in x["currencies"]:
        if z["symbol"].upper() in ("MOCA","TAIKO","STRK","MINA","BTC","ETH","DOGE"):
            log("CURRENCY",dict(venue="Coinone",symbol=z["symbol"],details={k:v for k,v in z.items() if any(y in k for y in ["deposit","withdraw","network"])},proof=xp))
except Exception as e:log("BLOCK",dict(venue="Coinone",error=str(e)))
