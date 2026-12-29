import unittest
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from dot_breadth_replay import breadth_signal,NAME
from dot_strategy_replay import MARKETS
T=datetime(2026,12,1,tzinfo=timezone.utc)
def hist(slopes,vol=1):
    return {m:[(T+timedelta(hours=i),p,p,p,p,D(vol if i==29 else 1))
               for i in range(30) for p in [D(100)+D(str(slopes[k]))*i]]
            for k,m in enumerate(MARKETS)}
class TestBreadth(unittest.TestCase):
    def test_ranked_relative_strength(self):
        self.assertEqual(breadth_signal(NAME,hist([.3,.5,.7])),("entry","KRW-SOL"))
    def test_cash_defense(self):
        self.assertEqual(breadth_signal(NAME,hist([-.4,-.2,.7])),("hold",None))
    def test_no_volume(self):
        self.assertEqual(breadth_signal(NAME,hist([.3,.5,.7],".5")),("hold",None))
    def test_exit_controls(self):
        h=hist([.3,.5,.7])
        self.assertEqual(breadth_signal(NAME,h,("KRW-BTC",D("108"),1)),("exit","KRW-BTC"))
        self.assertEqual(breadth_signal(NAME,h,("KRW-SOL",D("120.3"),24)),("exit","KRW-SOL"))
    def test_no_risk_off_holding(self):
        self.assertEqual(breadth_signal(NAME,hist([-.4,-.2,.7]),("KRW-SOL",D("120.3"),1)),("exit","KRW-SOL"))
    def test_warmup_missing(self):
        with self.assertRaises(ValueError):breadth_signal(NAME,{"KRW-BTC":[]})
if __name__=="__main__":unittest.main()
