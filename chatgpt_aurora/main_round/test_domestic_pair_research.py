import unittest
from datetime import datetime,timezone,timedelta
from preflight import D,Quote,Blocked
from dot_domestic_pair_research import costs
T=datetime(2026,12,30,7,tzinfo=timezone.utc)
class PairCostTest(unittest.TestCase):
    def q(self,v):
        return Quote(v,"BTC/KRW","spot",v,T,T+timedelta(milliseconds=250),
             ((D("65000000"),D(".01")),),((D("65001000"),D(".01")),))
    def test_costs_by_direction(self):
        u=costs(self.q("upbit"),"buy",T-timedelta(seconds=1),T.isoformat())
        c=costs(self.q("coinone"),"sell",T-timedelta(seconds=1),T.isoformat())
        self.assertEqual(u["gross"],D("13000.2"));self.assertEqual(u["fee"]["total"],D("13.0002"))
        self.assertEqual(c["gross"],D("13000"));self.assertEqual(c["fee"]["total"],D("6.5"))
        self.assertEqual(c["total"]-u["total"],D("-19.7002"))
    def test_old_fee_source_reject_future(self):
        with self.assertRaises(Blocked):costs(self.q("coinone"),"sell",T-timedelta(seconds=1),(T+timedelta(seconds=1)).isoformat())
