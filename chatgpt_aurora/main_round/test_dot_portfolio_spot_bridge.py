import unittest,json,gzip,base64
from hashlib import sha256
from datetime import timedelta,timezone
from preflight import D
from dot_public_capture import Capture,url_for
from dot_forward_probe import candle_url,save_blob,MARKETS
from dot_portfolio_spot_bridge import PortfolioSpotStrategy
from test_dot_portfolio_migration import MigrationTests
from dot_portfolio_checkpoint import pack,restore
from dot_portfolio_supervisor import PortfolioSupervisor
class BridgeTests(MigrationTests):
    def test_same_trend_entry_intent_and_restart(self):
        p,h,_,_=self.attach();clock=self.t+timedelta(seconds=11)
        def now():
            nonlocal clock
            clock+=timedelta(milliseconds=100);return clock
        def candles(root,cutoff):
            refs={};req=now();recv=now()
            for m in MARKETS:
                rows=[]
                for i in range(48):
                    x=(cutoff-timedelta(hours=48-i)).astimezone(timezone.utc);price=10000+i*100
                    rows.append(dict(market=m,candle_date_time_utc=x.replace(tzinfo=None).isoformat(),timestamp=int((x+timedelta(minutes=59)).timestamp()*1000),
                        opening_price=price,high_price=price,low_price=price,trade_price=price,candle_acc_trade_volume=100))
                raw=json.dumps(rows).encode();refs[m]=save_blob(root,dict(market=m,url=candle_url(m,cutoff),status=200,requested=req,received=recv,raw_sha256=sha256(raw).hexdigest(),body=base64.b64encode(gzip.compress(raw,mtime=0)).decode()))
            return refs
        def cap(archive,v,k,m,timeout=4):
            req=now();recv=now()
            row=dict(market=m,timestamp=int(req.timestamp()*1000),level=0,orderbook_units=[dict(bid_price=9900,ask_price=10000,bid_size=1000,ask_size=1000)])
            return archive.save(Capture(v,k,m,url_for(v,k,m),req,recv,200,json.dumps([row]).encode()))
        st=PortfolioSpotStrategy(p,clock=now,candles=candles,capture=cap)
        r=st.tick();self.assertIsNotNone(r);pos=st.inventory()["pos"];self.assertIsNotNone(pos)
        self.assertLessEqual(pos["qty"]*pos["entry"],D(1000000))
        head=p.replay()["head"];self.assertEqual(st.verify_intents(head)["fills"],1)
        again=PortfolioSpotStrategy(p,clock=now,candles=candles,capture=cap)
        self.assertEqual(again.verify_intents(head)["fills"],1)
        # The original position quantities and entry proof survive restart
        self.assertEqual(again.inventory()["pos"],pos)
        cp=self.base/"portfolio-checkpoint-shadow-bridge";m=pack(p,cp,head)
        self.assertTrue(any(k.startswith("portfolio_spot_candles/") for k in m["files"]))
        self.assertTrue(any(k.startswith("portfolio_spot_intents/") for k in m["files"]))
        dst=self.base/"restored"/"aurora-portfolio-shadow-r1";dst.parent.mkdir()
        restored,_=restore(cp,dst,self.w,head,fixture_mode=True)
        self.assertEqual(PortfolioSpotStrategy(restored).verify_intents(head)["fills"],1)
        sup=PortfolioSupervisor(p,spot_rehearsal=True,clock=now,capture=cap,spot_candles=candles)
        self.assertFalse(sup._spot_entry_allowed()) # postfill outstanding
        snap=sup.slot_step();self.assertEqual(snap["kind"],"post_fill")
        self.assertTrue(sup._spot_entry_allowed())
    def test_usdt_not_spot_holding(self):
        p,h,_,_=self.attach();at=self.t+timedelta(seconds=11)
        row=[dict(market="KRW-USDT",timestamp=int(at.timestamp()*1000),orderbook_units=[dict(bid_price="1352",ask_price="1353",bid_size="5000",ask_size="5000")])]
        q=self.capture(p.archive,"book","KRW-USDT",at,row)
        out,h=p.submit("buy-usdt","portfolio_buy_usdt",dict(signal=at-timedelta(seconds=1),book=q,qty="100"),at,expected=h)
        s=PortfolioSpotStrategy(p)
        self.assertIsNone(s.inventory()["pos"])
        self.assertEqual(s.inventory()["cash"],D("4864564.7"))
if __name__=="__main__":unittest.main()
