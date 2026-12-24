import unittest
import arena as a

class TestArena(unittest.TestCase):
    def setUp(self):
        self.b={"bids":[[100,10],[99,10]],"asks":[[101,10],[102,10]]}
    def test_depth(self):
        self.assertEqual(a.book_price(self.b,"sell",12),(12,1198))
        self.assertIsNone(a.book_price(self.b,"sell",21))
    def test_flat_roundtrip_loses(self):
        m=a.new_model(1000)
        self.assertTrue(a.buy(m,"X",self.b,.001,1,100))
        self.assertTrue(a.sell(m,"X",self.b,.001,2,"test"))
        self.assertLess(m["cash"],1000)
        self.assertEqual(len(m["trades"]),1)
    def test_insufficient_depth_does_not_fill(self):
        m=a.new_model(10000)
        self.assertFalse(a.buy(m,"X",self.b,.001,1,10000))
        self.assertEqual(m["cash"],10000)
    def test_stale_marks_not_qualified(self):
        m=a.new_model(1000)
        a.buy(m,"X",self.b,.001,1,100)
        self.assertFalse(a.mark(m,{},.001,2))
        self.assertEqual(m["last_mark"],0)
    def test_closed_only(self):
        rows=[[60000*i,1,1,1,1,1] for i in range(40)]
        result=a.closed(rows,39*60000+10)
        self.assertEqual(result[-1][0],38*60000)
        self.assertFalse(a.closed(rows[0:20]+rows[21:],39*60000+10))
    def test_missing_day_marks_are_null(self):
        a.START=100
        m=a.new_model(1000)
        a.roll_day(m,1,a.START+a.DAY)
        self.assertIsNone(m["daily"][0]["return"])
        self.assertFalse(m["daily"][0]["valid"])
    def test_atomic_state_retains_positions(self):
        import tempfile,json
        from pathlib import Path
        m=a.new_model(1000); a.buy(m,"X",self.b,.001,1,100)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"state.json"
            a.atomic(p,m)
            self.assertEqual(json.loads(p.read_text()),m)
    def test_cross_venue_same_bar_flow(self):
        a.FLOW_OBS.clear()
        def bars(final):
            x=[[i*60000,100,100,100,100,1] for i in range(36)]
            for r in x[-3:]: r[5]=3
            x[-1][4]=final
            return x
        peer={"ETH/USDT":bars(101.3),"BTC/USDT":bars(100)}
        local={"ETH/KRW":bars(100.5),"BTC/KRW":bars(100)}
        self.assertFalse(a.flow_candidates("binance",peer,"BTC/USDT",1000))
        self.assertIn("ETH/KRW",a.flow_candidates("upbit",local,"BTC/KRW",1010))
        local["ETH/KRW"][-1][0]+=60000
        self.assertNotIn("ETH/KRW",a.flow_candidates("upbit",local,"BTC/KRW",1011))
    def test_no_api_trade_method(self):
        import inspect
        source=inspect.getsource(a)
        self.assertNotIn("create_order(",source)
        self.assertNotIn("fetch_balance(",source)

if __name__=="__main__": unittest.main()
