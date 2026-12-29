from datetime import datetime,timedelta,timezone
from tempfile import TemporaryDirectory
from pathlib import Path
import json,unittest
from preflight import KST,D,Blocked
from readiness_v2 import RoundWindow,canonical
from dot_slot_scheduler import REHEARSAL
from dot_spot_runtime import CapturedSpot
from dot_public_capture import Capture,url_for
from dot_paper_trade_loop import step,inspect

class PaperLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.parent=Path(self.tmp.name);self.root=self.parent/"aurora-shadow-r1"
        self.start=datetime(2026,12,30,4,tzinfo=KST)
        self.w=RoundWindow(1,self.start,self.start+timedelta(hours=1),REHEARSAL)
        self.meta=self.parent/"window.json"
        self.meta.write_text(canonical(dict(number=1,starts=self.w.starts,ends=self.w.ends,approval_ref=REHEARSAL)))
        self.r=CapturedSpot(self.root,self.w)
        self.time=self.start+timedelta(seconds=2)
        ref=self.capture(self.r.archive,"upbit","fx","KRW-USDT")
        _,self.head=self.r.snapshot("start","start",self.start,self.time+timedelta(seconds=.1),
                         signal=self.start-timedelta(microseconds=1),books=[],fx=ref)
        self.time=self.start+timedelta(seconds=5)
    def clock(self):
        self.time+=timedelta(milliseconds=100);return self.time
    def capture(self,archive,venue,kind,market,**kw):
        req=self.clock();recv=self.clock()
        if kind=="book":
            obj=[dict(market=market,timestamp=int(req.timestamp()*1000),level=0,
                      orderbook_units=[dict(bid_price=64000000,ask_price=64100000,bid_size=2,ask_size=2)])]
        else:
            minute=recv.astimezone(timezone.utc).replace(second=0,microsecond=0)-timedelta(minutes=1)
            obj=[dict(market=market,candle_date_time_utc=minute.replace(tzinfo=None).isoformat(),
                      timestamp=int((minute+timedelta(seconds=59)).timestamp()*1000),trade_price=1345)]
        return archive.save(Capture(venue,kind,market,url_for(venue,kind,market),req,recv,200,json.dumps(obj).encode()))
    def test_buy_sell_and_intent_replay(self):
        b=step(self.root,self.meta,self.head,"buy",clock=self.clock,capture=self.capture)
        self.assertFalse(b["score_eligible"]);self.assertEqual(len(inspect(self.root,self.meta,b["head"])["verified_intents"]),1)
        with self.assertRaises(Blocked):step(self.root,self.meta,self.head,"sell",clock=self.clock,capture=self.capture)
        with self.assertRaises(Blocked):step(self.root,self.meta,b["head"],"buy",clock=self.clock,capture=self.capture)
        s=step(self.root,self.meta,b["head"],"sell",clock=self.clock,capture=self.capture)
        report=inspect(self.root,self.meta,s["head"])
        self.assertEqual(len(report["verified_intents"]),2)
        balances={(v,a):D(q) for v,a,q in report["state"]["balances"]}
        self.assertEqual(balances.get(("upbit","BTC"),D(0)),0)
        self.assertEqual(balances["upbit","KRW"],D("4999954.38"))
        self.assertGreater(report["rank_mdd"]["rank_mdd_pct"],0)
        p=self.root/(b["intent"]+".paper_intent.json")
        p.write_text("{}")
        with self.assertRaises(Blocked):inspect(self.root,self.meta,s["head"])
if __name__=="__main__":unittest.main()
