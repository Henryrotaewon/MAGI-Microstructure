import unittest,json,gzip,base64
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from tempfile import TemporaryDirectory
from pathlib import Path
from preflight import D,SEED_KRW,PaperLedger,Blocked
from readiness_v2 import canonical
from durable_spot import normalize
from dot_public_capture import Capture,url_for
from dot_forward_probe import Forward,MODELS,MARKETS,candle_url,save_blob,digest,quantity_for_cash,read_candles
from dot_public_upbit import upbit_quote

T=datetime(2026,12,29,5,tzinfo=timezone.utc)
SIG=T+timedelta(seconds=10)
class TestForward(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.f=Forward(Path(self.tmp.name)/"aurora-forward-fixture")
        self.accounts={m:PaperLedger() for m in MODELS};self.pos={m:None for m in MODELS}
    def source(self,rising=False):
        refs={}
        for m in MARKETS:
            rows=[]
            for i in range(48):
                at=T-timedelta(hours=48-i);p=10000+i*100 if rising else 10000
                rows.append(dict(market=m,candle_date_time_utc=at.replace(tzinfo=None).isoformat(),
                    timestamp=int((at+timedelta(minutes=59)).timestamp()*1000),opening_price=p,high_price=p,
                    low_price=p,trade_price=p,candle_acc_trade_volume=100))
            raw=json.dumps(rows).encode()
            refs[m]=save_blob(self.f.candles,dict(market=m,url=candle_url(m,T),status=200,
                         requested=T+timedelta(seconds=1),received=T+timedelta(seconds=2),
                         raw_sha256=sha256(raw).hexdigest(),body=base64.b64encode(gzip.compress(raw,mtime=0)).decode()))
        return refs
    def quote(self,m,stale=False):
        at=SIG+timedelta(seconds=2);venue_at=SIG+timedelta(seconds=1) if not stale else SIG-timedelta(seconds=10)
        raw=json.dumps([dict(market=m,timestamp=int(venue_at.timestamp()*1000),level=0,orderbook_units=[
            dict(bid_price=9900,ask_price=10000,bid_size=1000,ask_size=1000)])]).encode()
        cap=Capture("upbit","book",m,url_for("upbit","book",m),SIG+timedelta(milliseconds=500),at,200,raw)
        return normalize(dict(ref=self.f.books.save(cap),observed=at))
    def inp(self,rising=False,stale=False):
        refs=self.source(rising)
        hist=read_candles(self.f.candles,refs,T,SIG)
        decisions=self.f.decisions(self.accounts,self.pos,T,hist)
        inp=normalize(dict(cutoff=T,signal_at=SIG,candles=refs,decisions=decisions))
        ref=digest(inp);(self.f.root/(ref+".intent.json")).write_text(canonical(inp))
        inp["intent_ref"]=ref
        inp["books"]={m:self.quote(m,stale) for m in {x["market"] for x in decisions.values() if x["market"]}}
        inp["benchmark"]=inp["books"].get("KRW-BTC") or self.quote("KRW-BTC")
        return inp
    def test_no_signal_cash(self):
        x=self.f.apply(self.accounts,self.pos,self.inp())
        self.assertTrue(x["benchmark"]["valid"])
        self.assertEqual(x["models"]["trend"]["nav_krw"],SEED_KRW)
        self.assertFalse(x["score_eligible"])
    def test_actual_book_rehearsal_entry(self):
        x=self.f.apply(self.accounts,self.pos,self.inp(rising=True))
        self.assertEqual(x["models"]["trend"]["action"],"entry")
        self.assertGreater(x["models"]["trend"]["quantity"],0)
        self.assertLess(x["models"]["trend"]["quantity"]*D(10000),D(1000000))
        self.assertLess(x["models"]["trend"]["nav_krw"],SEED_KRW)
        self.assertEqual(x["models"]["reversion"]["nav_krw"],SEED_KRW)
    def test_stale_never_fills(self):
        x=self.f.apply(self.accounts,self.pos,self.inp(rising=True,stale=True))
        self.assertEqual(x["models"]["trend"]["action"],"blocked")
        self.assertEqual(self.accounts["trend"].balance("upbit","KRW"),SEED_KRW)
    def test_intent_tampering(self):
        inp=self.inp();(self.f.root/(inp["intent_ref"]+".intent.json")).write_text("{}")
        with self.assertRaises(Blocked):self.f.apply(self.accounts,self.pos,inp)
    def test_replay_head_and_raw(self):
        inp=self.inp(rising=True);out=normalize(self.f.apply(self.accounts,self.pos,inp))
        body=dict(seq=1,previous=None,input=inp,output=out)
        row=dict(body=body,hash=digest(body));self.f.log.write_text(canonical(row)+"\n")
        _,_,rows=self.f.replay(row["hash"]);self.assertEqual(rows[0],row)
        with self.assertRaises(Blocked):self.f.replay("bad")
        self.f.log.write_text(canonical(row)+"\n"+canonical(row)+"\n")
        with self.assertRaises(Blocked):self.f.replay()
    def test_wrong_path(self):
        with self.assertRaises(Blocked):Forward(Path(self.tmp.name)/"production")
if __name__=="__main__":unittest.main()
