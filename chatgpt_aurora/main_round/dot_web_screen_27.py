"""Host 2-7 17:14: official web screen, receipt clock only if no exchange time.
Visible rendered data only. No orders, actual strategy trades, score activation.
Displayed quantities are reduced by one display unit before 10% participation
as an additional conservative own risk control (never round availability up).
"""
import argparse,json,re
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime,timedelta
from hashlib import sha256
from preflight import D,ZERO,PARTICIPATION,Quote,Depth,PaperLedger,age,dec,require
from readiness_v2 import canonical,aware,common_fee

POLICY="henry-2026-12-30-1714-rule-2-7"
MARKER="웹 화면 시세·발행 시각 없음"
RULE_URL="https://app.notion.com/p/4461dd2a907781a9b7b0c22154f2c29b"
SOURCE="official_upbit_rendered_screen"

@dataclass(frozen=True)
class ScreenQuote(Quote):
    """venue_at stays None. Receipt is never represented as issuance."""
    source_url:str
    raw_sha256:str
    capture_start:datetime

    def validate(self,now,signal):
        require(self.venue_at is None and self.product=="spot" and self.venue=="upbit" and self.update_id,
                "not receipt-only web quote")
        age(now,self.receipt)
        require(aware(signal)<aware(self.capture_start)<=aware(self.receipt)<=aware(now),"post-signal web observation required")
        require(self.receipt-self.capture_start<=timedelta(seconds=5),"slow screen acquisition")
        for levels in (self.bids,self.asks):
            require(bool(levels) and all(dec(p,positive=True) and dec(q,positive=True) for p,q in levels),"invalid levels")
        bp,ap=[p for p,q in self.bids],[p for p,q in self.asks]
        require(bp==sorted(set(bp),reverse=True) and ap==sorted(set(ap)) and bp[0]<ap[0],"crossed or unordered screen")

def _parse_rows(rows,side):
    require(isinstance(rows,list) and bool(rows),"missing side")
    shown=[]
    for row in rows:
        require(isinstance(row,list) and len(row)==3 and all(isinstance(x,str) for x in row),"bad visible row")
        price,q,blank=(row[2],row[1],row[0]) if side=="ask" else (row[0],row[1],row[2])
        require(blank=="" and re.fullmatch(r"[\d,]+\n[+-]\d+\.\d+%",price) and
                re.fullmatch(r"-\n\n\d+\.\d+",q),"unrecognized or abbreviated visible data")
        p=dec(price.split("\n")[0].replace(",",""),positive=True)
        qt=q.split("\n")[-1];size=dec(qt)
        display_unit=D(10)**-len(qt.split(".")[1])
        # A zero or rounded-up minimum display provides no certain available size.
        safe=max(ZERO,size-display_unit)
        shown.append((p,size,safe))
    prices=[x[0] for x in shown]
    require(prices==sorted(set(prices),reverse=side=="bid"),"screen side order invalid")
    return tuple(shown)

def load_quote(root,record,*,signal,now):
    require(record.get("source")==SOURCE and record.get("transport")=="visible DOM"
            and record.get("observed_http_status") is None,"not a screen observation")
    market=record.get("market")
    require(isinstance(market,str) and re.fullmatch(r"KRW-[A-Z0-9]+",market),"market")
    name=record.get("file");require(isinstance(name,str) and re.fullmatch(r"screen_[0-9]+\.json",name),"screen evidence filename")
    raw=(Path(root)/name).read_bytes()
    require(len(raw)<=1024*1024 and sha256(raw).hexdigest()==record.get("sha256"),"screen evidence hash mismatch")
    x=json.loads(raw);s=x["screen"]
    asset=market.removeprefix("KRW-");url=f"https://www.upbit.com/exchange?code=CRIX.UPBIT.{market}"
    require(s.get("url")==url and f"{asset}/KRW" in s.get("title","") and "업비트(Upbit)" in s["title"]
            and s.get("modeText")=="일반호가" and f"수량({asset})" in s.get("unitText",""),
            "wrong official market, book mode or quantity unit")
    require("exchangeTimestamp" in s and s["exchangeTimestamp"] is None,"use exchange time path if shown")
    requested,received=(datetime.fromisoformat(x[k]) for k in ("requested","received"))
    a=_parse_rows(s["askRows"],"ask");b=_parse_rows(s["bidRows"],"bid")
    require(b[0][0]<a[0][0],"crossed actual displayed prices")
    fingerprint=sha256(canonical(dict(bids=b,asks=a)).encode()).hexdigest()
    q=ScreenQuote("upbit",asset+"/KRW","spot","screen:"+fingerprint,None,received,
                  tuple((p,safe) for p,_,safe in b if safe>0),tuple((p,safe) for p,_,safe in a if safe>0),
                  url,record["sha256"],requested)
    q.validate(now,signal);return q,dict(displayed_asks=a,displayed_bids=b)

class ReceiptAwareDepth(Depth):
    """Same quote/price inventory scope across API and web. A repeated render
    cannot reset consumption. Cross-transport transition conservatively carries
    previously used price-level size until a documented later issued API frame.
    On two displayed snapshots, unchanged safe sizes retain used quantity.
    """
    def plan(self,quote,side,qty,now,signal):
        key=quote.venue,quote.symbol,quote.product;prev=self.current.get(key)
        if quote.venue_at is not None and (not prev or prev[0].venue_at is not None):
            return super().plan(quote,side,qty,now,signal)
        quote.validate(now,signal);qty=dec(qty,positive=True);require(side in ("buy","sell"),"side")
        used={}
        if prev:
            prior,old=prev;require(quote.receipt>=prior.receipt,"receipt time reversed")
            if quote.update_id==prior.update_id:
                require((quote.venue_at,quote.bids,quote.asks)==(prior.venue_at,prior.bids,prior.asks),"snapshot ID conflict")
                used=dict(old)
            elif quote.venue_at is not None and quote.venue_at>prior.receipt:
                used={} # confirmed exchange update after prior web receipt
            elif quote.venue_at is None and prior.venue_at is None:
                require(quote.receipt>prior.receipt,"distinct observation must be sequential")
                # Changed quantity at a documented visible level can establish
                # new depth; unchanged used levels remain consumed.
                old_levels={("buy",p):q for p,q in prior.asks}|{("sell",p):q for p,q in prior.bids}
                new_levels={("buy",p):q for p,q in quote.asks}|{("sell",p):q for p,q in quote.bids}
                used={k:v for k,v in old.items() if old_levels.get(k)==new_levels.get(k) and k in new_levels}
            else:
                used=dict(old)
        rem,gross=qty,ZERO;fills=[]
        for price,available in (quote.asks if side=="buy" else quote.bids):
            k=(side,price);take=min(rem,max(ZERO,available*PARTICIPATION-used.get(k,ZERO)))
            if take:
                used[k]=used.get(k,ZERO)+take;fills.append((price,take));rem-=take;gross+=price*take
            if rem==0:break
        require(rem==0,"insufficient unused screen depth")
        return key,(quote,used),gross,tuple(fills)

class ReceiptAwarePaperLedger(PaperLedger):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.depth=ReceiptAwareDepth();self._active_quote=None
    def spot(self,quote,*args,**kwargs):
        self._active_quote=quote
        try:return super().spot(quote,*args,**kwargs)
        finally:self._active_quote=None
    def _record(self,kind,at,**data):
        q=self._active_quote
        if kind=="spot_fill" and isinstance(q,ScreenQuote):
            require(data["quote_at"] is None,"never fabricate issuance time")
            data.update(quote_source=MARKER,quote_source_url=q.source_url,quote_evidence_sha256=q.raw_sha256,
                        quote_age_basis="received_at",capture_start=q.capture_start,host_rule=RULE_URL)
        super()._record(kind,at,**data)

def inspect(root,*,probe_intent):
    root=Path(root);records=json.loads((root/"manifest.json").read_text());book=ReceiptAwarePaperLedger();out=[]
    for i,r in enumerate(records):
        x=json.loads((root/r["file"]).read_text());now=datetime.fromisoformat(x["received"])
        q,vis=load_quote(root,r,signal=probe_intent,now=now)
        # Independent book arithmetic only, probe intent is not strategy signal.
        side="buy" if i==0 else "sell"
        gross,cost=book.spot(q,side,D(".0002"),common_fee("upbit","spot","KRW"),now,probe_intent,reason="2-7 non-scored screen demonstration")
        out.append(dict(side=side,quote_at=None,received=q.receipt,marker=MARKER,request=q.capture_start,
                        best_bid=q.bids[0],best_ask=q.asks[0],displayed=vis,fill_gross=gross,cost=cost))
    return dict(policy=POLICY,source=SOURCE,observations=out,ledger=[json.loads(x) for x in book.rows],
                last_cash_krw=book.balance("upbit","KRW"),last_btc=book.balance("upbit","BTC"),
                score_eligible=False,real_trade=False,strategy_trade=False,official_runtime_admitted=False)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root",type=Path);p.add_argument("--probe-intent",required=True)
    a=p.parse_args();print(canonical(inspect(a.root,probe_intent=datetime.fromisoformat(a.probe_intent))))
