import unittest
from datetime import timedelta
from preflight import D,Blocked
from dot_intraday_replay import CUTOFF,STEP,MARKETS,NAME,signal,replay,WINDOW

def rows(n,market=False):
    out=[]
    for i in range(n):
        price=D("100")+D(i)*D(".05")
        # A final breakout can be made independently on each known history.
        if market and i==n-1:price*=D("1.01")
        out.append((CUTOFF+STEP*i,price,price*D("1.001"),price*D(".999"),price,D(200 if market and i==n-1 else 100)))
    return out

class IntradayTests(unittest.TestCase):
    def test_no_warmup(self):
        with self.assertRaises(Blocked):signal({m:rows(50) for m in MARKETS},None)
    def test_relative_breakout_and_exit(self):
        h={m:rows(100,m=="KRW-SOL") for m in MARKETS}
        self.assertEqual(signal(h,None),("entry","KRW-SOL"))
        self.assertEqual(signal(h,("KRW-SOL",D(100),16)),("exit","KRW-SOL"))
    def test_cash_and_costed_benchmark(self):
        data={m:rows(100+WINDOW+2) for m in MARKETS};times=[r[0] for r in data["KRW-BTC"]]
        a,b=100,100+WINDOW
        cash=replay(times,data,a,b,"cash",D(".001"))
        low=replay(times,data,a,b,"btc_hold",D(".001"))
        high=replay(times,data,a,b,"btc_hold",D(".002"))
        self.assertEqual(cash["return_pct"],0);self.assertEqual(cash["closed"],0)
        self.assertGreater(low["return_pct"],high["return_pct"])
        self.assertEqual(low["closed"],1);self.assertFalse(low["official_score"])
if __name__=="__main__":unittest.main()
