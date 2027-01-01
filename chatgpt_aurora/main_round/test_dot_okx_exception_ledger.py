import unittest
from datetime import datetime,timedelta,timezone
from preflight import D,PaperLedger,Quote,Blocked
from dot_okx_public import Contract
from dot_okx_exception_ledger import OKXIsolated,tier_for
from test_dot_binance_derivative_ledger import funded
M="BTC-USDT-SWAP";C=Contract(M,D(".01"),D(".01"),D(".01"),D(".1"))
def tier(i,a,b,m,l):
    return dict(tier=i,min_contracts=D(a),max_contracts=D(b),mmr=D(m),imr=D(m)*2,max_leverage=D(l))
T=[tier(1,0,1000,".004",100),tier(2,"1000.01",5000,".005","66.66"),tier(3,"5000.01",10000,".01",50)]
def quote(at,bid="49331.3",ask="49331.4",size="2",key="1",venue="okx"):
    return Quote(venue,"BTC/USDT","linear",key,at-timedelta(milliseconds=100),at,((D(bid),D(size)),),((D(ask),D(size)),))
def openp(side=1):
    b,_,t=funded();e=OKXIsolated(b,fixture_mode=True);x=e.open(C,T,quote(t),side,D(".2"),2,D("49331.35"),t,t-timedelta(seconds=1),t,"fixture","proof")
    return b,e,t,x
class OKXTests(unittest.TestCase):
    def test_long_roundtrip_base_contract_and_fee(self):
        b,e,t,x=openp();self.assertEqual((x["recorded_venue"],x["price_venue"],x["contracts"],x["qty"]),("binance","okx",D(".2"),D(".002")))
        self.assertEqual(x["taker"],D("98.6628")*D(".0005"))
        z=t+timedelta(seconds=5);y=e.reduce(C,T,quote(z,"49400","49400.1",key="2"),D(49400),z,z-timedelta(seconds=1),z,"fixture","proof")
        self.assertEqual(y["pnl"],D(".1372"));self.assertIsNone(e.pos);self.assertEqual(y["clearance_fee"],0)
    def test_wrong_venue_and_leverage_rejected(self):
        b,_,t=funded();e=OKXIsolated(b,fixture_mode=True)
        for q,lev in [(quote(t,venue="binance"),2),(quote(t),3)]:
            with self.assertRaises(Blocked):e.open(C,T,q,1,D(".2"),lev,D(49331),t,t-timedelta(seconds=1),t,"fixture","proof")
    def test_tier1_force_thin_actual_depth(self):
        b,e,t,x=openp();z=t+timedelta(seconds=5)
        self.assertTrue(e.risk(C,T,D(24000),z,z,"proof")["trigger"])
        # Only 0.001 BTC executable: 10% of .01 BTC (contract count .1).
        a=e.reduce(C,T,quote(z,"24000","24000.1",size=".01",key="2"),D(24000),z,z-timedelta(seconds=1),z,"forced","proof",forced=True)
        self.assertEqual(a["contracts"],D(".10"));self.assertEqual(a["remaining_contracts"],D(".10"));self.assertEqual(a["clearance_fee"],D(".001")*D(24000)*D(".004"))
        self.assertTrue(e.liq_pending)
        z2=z+timedelta(seconds=2);b2=e.reduce(C,T,quote(z2,"23999.9","24000",key="3"),D(24000),z2,z2-timedelta(seconds=1),z2,"forced","proof",forced=True)
        self.assertEqual(b2["remaining_contracts"],0);self.assertIsNone(e.pos);self.assertGreaterEqual(b.balance("binance","USDT"),0)
    def test_funding_after_close(self):
        b,e,t,x=openp(-1);due=t+timedelta(seconds=1);z=t+timedelta(seconds=2)
        e.reduce(C,T,quote(z,key="2"),D(49331),z,z-timedelta(seconds=1),z,"exit","proof")
        f=e.settle_funding(due,D(".0001"),D(49331),"settled-mark",z)
        self.assertEqual(f["amount"],D(".002")*D(49331)*D(".0001"))
        with self.assertRaises(Blocked):e.settle_funding(due,D(".0001"),D(49331),"duplicate",z)
    def test_tier3_reduces_two_levels_then_stops_when_safe(self):
        b,_,t=funded();e=OKXIsolated(b,fixture_mode=True)
        # Synthetic large contract-count scenario (not an eligible real
        # entry). Verifies exchange-specific tier reduction target.
        e.pos=dict(side=1,contracts=D(6000),qty=D(60),face=C.face,entry=D(100),margin=D(3000),lev=D(2),opened=t,tier_proof="proof")
        z=t+timedelta(seconds=1)
        self.assertTrue(e.risk(C,T,D(50),z,z,"proof")["trigger"])
        q=quote(z,"60","60.1",size="1000",key="tier3")
        x=e.reduce(C,T,q,D(50),z,z-timedelta(seconds=1),z,"fixture tier-hop","proof",forced=True)
        self.assertEqual(x["contracts"],D(5000))
        self.assertEqual(x["remaining_contracts"],D(1000))
        self.assertFalse(e.liq_pending)
        self.assertFalse(e.risk(C,T,D(50),z,z,"proof")["trigger"])
    def test_tier_boundary_lot(self):
        self.assertEqual(tier_for(T,D(1000))["tier"],1);self.assertEqual(tier_for(T,D("1000.01"))["tier"],2)
        with self.assertRaises(Blocked):tier_for(T,D("1000.005"))
if __name__=="__main__":unittest.main()
