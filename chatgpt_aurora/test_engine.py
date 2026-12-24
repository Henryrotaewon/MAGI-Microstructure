import unittest, tempfile
from pathlib import Path
import engine as e

class TestAurora(unittest.TestCase):
    def test_depth_cap(self):
        b={"bids":[[100,100]],"asks":[[101,100]]}
        self.assertEqual(e.walk(b,"sell",10),(10,1000))
        self.assertIsNone(e.walk(b,"sell",11))
    def test_round_trip_cost(self):
        b={"bids":[[100,1000]],"asks":[[100.01,1000]],"_receipt":99}
        s={"cash":10000.,"positions":{}}
        self.assertTrue(e.buy(s,"ETH",b,.001,{"close":100,"level":99,"bar":0,"stop":.025},100))
        self.assertLess(e.sleeve_nav(s),10000)
    def test_no_profit_cap(self):
        p={"mark":125,"cost":100,"high":.2,"entry":0,"stop":.03}
        self.assertIsNone(e.exit_reason(p,1000))
        self.assertEqual(e.exit_reason({**p,"mark":120},1001),"trailing")
    def test_no_stale_win(self):
        with tempfile.TemporaryDirectory() as d:
            old=e.FILE;e.FILE=Path(d)/"s.json"
            try:
                e.initialize(1400,100)
                self.assertAlmostEqual(e.snapshot(100)["nav_krw"],5_000_000)
                e.STATE["sleeves"]["upbit"]["cash"]+=5_000_000
                e.update_terminal(300)
                self.assertIsNone(e.STATE["terminal"])
                for s in e.STATE["sleeves"].values(): s["last_feed"]=301
                e.update_terminal(301)
                self.assertEqual(e.STATE["terminal"]["reason"],"TARGET_REACHED")
            finally:e.FILE=old
    def test_no_future_bar(self):
        rows=[[i*60000,1,1,1,1,1] for i in range(45)]
        self.assertEqual(e.closed(rows,44*60000)[-1][0],43*60000)
    def test_no_real_order_paths(self):
        import inspect
        s=inspect.getsource(e)
        self.assertNotIn("create_order(",s);self.assertNotIn("fetch_balance(",s)

if __name__=="__main__":unittest.main()
