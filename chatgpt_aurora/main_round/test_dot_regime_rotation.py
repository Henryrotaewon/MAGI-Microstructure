import unittest
from preflight import D,Blocked
from dot_regime_rotation import MARKETS,CUTOFF,HOUR,WINDOW,NAME,decision,replay

def rows(n,step):
    out=[]
    for i in range(n):
        p=D(100)+D(i)*step
        out.append((CUTOFF+HOUR*i,p,p*D("1.002"),p*D(".998"),p,D(100)))
    return out

class RotationTest(unittest.TestCase):
    def test_breadth_entry_and_risk_exit(self):
        h={m:rows(60,D(".1") if m!="KRW-SOL" else D(".2")) for m in MARKETS}
        when=CUTOFF.replace(hour=6)
        self.assertEqual(decision(h,None,when)[0],"entry")
        self.assertEqual(decision(h,None,when.replace(hour=7)),("hold",None))
        self.assertEqual(decision(h,("KRW-BTC",D(100),48),when),("exit","KRW-BTC"))
        with self.assertRaises(Blocked):decision({},None,when)
    def test_bench_cost_and_cash(self):
        series={m:rows(400,D(".1")) for m in MARKETS};t=[r[0] for r in series["KRW-BTC"]]
        a=64;b=a+WINDOW
        low=replay(t,series,a,b,"btc_hold",D(".001"))
        high=replay(t,series,a,b,"btc_hold",D(".002"))
        self.assertGreater(low["return_pct"],high["return_pct"])
        self.assertEqual(replay(t,series,a,b,"cash",D(".001"))["return_pct"],0)
if __name__=="__main__":unittest.main()
