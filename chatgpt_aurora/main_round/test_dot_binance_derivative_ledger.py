"""Synthetic regression only; tier source strings do not attest current admission."""
import unittest
from datetime import datetime,timedelta,timezone
from preflight import D,PaperLedger,Quote,Blocked
from readiness_v2 import common_fee
from dot_binance_public import Contract
from dot_binance_derivative_ledger import Tier,TierTable,IsolatedBTC
T=datetime(2027,1,1,0,tzinfo=timezone.utc)
CT=Contract("BTCUSDT",D(".1"),D(".001"),D(".001"),D(".001"),D("120"),D("50"),D(".0125"))
def q(at,bid="49999.9",ask="50000.0",size="1",uid="1",venue="binance",symbol="BTC/USDT",product="linear"):
    return Quote(venue,symbol,product,uid,at-timedelta(milliseconds=10),at,
        ((D(bid),D(size)),),((D(ask),D(size)),))
def table(at=T):
    return TierTable("BTCUSDT",at,"https://example.com/synthetic", "FIXTURE_NOT_OFFICIAL",
       (Tier(D(0),D("300000"),D(150),D(".004"),D(0)),),source_kind="fixture")
def seed():
    b=PaperLedger();a=T;u=q(a,"1352","1353","5000","u","upbit","USDT/KRW","spot")
    b.spot(u,"buy",D(200),common_fee("upbit","spot","KRW"),a,a-timedelta(seconds=1))
    b.transfer("route","upbit","binance","USDT",D(200),D(2),a,a+timedelta(minutes=15),
               network="TRC20",evidence="synthetic",enabled=True)
    return b
def funded():
    b=seed();at=T+timedelta(minutes=15);b.arrive("route",at,evidence="synthetic-arrival")
    return b,IsolatedBTC(b,fixture_mode=True),at
def opened(side=1):
    b,e,at=funded();r=e.open(CT,table(),q(at),side,D(".002"),D(2),D("50000"),at,at-timedelta(seconds=1),at,"fixture")
    return b,e,at,r
class TestBinancePaper(unittest.TestCase):
    def test_single_capital_transfer_lock(self):
        b=seed();e=IsolatedBTC(b,fixture_mode=True);self.assertEqual(b.balance("binance","USDT"),0)
        self.assertEqual(b.inventory("USDT"),D(198))
        with self.assertRaises(Blocked):b.arrive("route",T+timedelta(minutes=14),evidence="no")
        with self.assertRaises(Blocked):e.open(CT,table(),q(T),1,D(".002"),D(2),D(50000),T,T-timedelta(seconds=1),T,"fixture")
        self.assertEqual(b.balance("upbit","KRW"),D("4729129.4"))
    def test_long_entry_and_exit(self):
        b,e,at,r=opened();self.assertEqual(r["vwap"],D("50000"));self.assertEqual(r["initial_margin"],D(50))
        self.assertEqual(b.balance("binance","USDT"),D("147.9"))
        later=at+timedelta(seconds=10);z=e.reduce(CT,table(),q(later,"50500","50500.1",uid="2"),D("50500"),later,later-timedelta(seconds=1),later,"fixture")
        self.assertEqual(z["pnl"],D(1));self.assertEqual(b.balance("binance","USDT"),D("198.799"));self.assertIsNone(e.pos)
    def test_short_entry_and_exit(self):
        b,e,at,r=opened(-1);self.assertEqual(r["vwap"],D("49999.9"))
        later=at+timedelta(seconds=10);z=e.reduce(CT,table(),q(later,"49499.9","49500",uid="2"),D("49500"),later,later-timedelta(seconds=1),later,"fixture")
        self.assertEqual(z["pnl"],D(".9998"));self.assertIsNone(e.pos)
    def test_5s_boundaries(self):
        for age,ok in [(4.9,True),(5.0,True),(5.1,False),(60,False)]:
            b,e,at=funded();received=at-timedelta(seconds=age);Q=Quote("binance","BTC/USDT","linear","b",received,received,((D("49999.9"),D(1)),),((D("50000"),D(1)),))
            a=(CT,table(),Q,1,D(".002"),D(2),D(50000),at,received-timedelta(seconds=1),at,"fixture")
            if ok:e.open(*a)
            else:
                with self.assertRaises(Blocked):e.open(*a)
    def test_10_percent_depth_and_wrong_venue(self):
        b,e,at=funded()
        for Q in [q(at,size=".01"),q(at,venue="okx")]:
            with self.assertRaises(Blocked):e.open(CT,table(),Q,1,D(".002"),2,D(50000),at,at-timedelta(seconds=1),at,"fixture")
        self.assertEqual(b.balance("binance","USDT"),198)
    def test_partial_reduce_no_reuse(self):
        b,e,at,r=opened();later=at+timedelta(seconds=10);Q=q(later,"50500","50500.1",size=".01",uid="2")
        z=e.reduce(CT,table(),Q,D(50500),later,later-timedelta(seconds=1),later,"thin")
        self.assertEqual(z["remaining"],D(".001"))
        with self.assertRaises(Blocked):e.reduce(CT,table(),Q,D(50500),later,later-timedelta(seconds=1),later,"repeat")
        newer=later+timedelta(seconds=2);e.reduce(CT,table(),q(newer,"50501","50501.1",size=".01",uid="3"),D(50501),newer,newer-timedelta(seconds=1),newer,"finish")
        self.assertIsNone(e.pos)
    def test_funding_after_close_exact_once(self):
        b,e,at,r=opened(-1);due=at+timedelta(seconds=5);later=at+timedelta(seconds=10)
        e.reduce(CT,table(),q(later,"49999.9","50000",uid="2"),D(50000),later,later-timedelta(seconds=1),later,"exit before funding receipt")
        x=e.settle_funding(due,D(".0001"),D(50000),"realized-fixture",later)
        self.assertEqual(x["signed_qty"],D("-.002"));self.assertEqual(x["amount"],D(".01"))
        with self.assertRaises(Blocked):e.settle_funding(due,D(".0001"),D(50000),"duplicate",later)
    def test_funding_sign_and_no_mark_estimate(self):
        b,e,at,r=opened();due=at+timedelta(seconds=5)
        x=e.settle_funding(due,D(".0001"),D(50000),"realized-fixture",due)
        self.assertEqual(x["amount"],D("-.01"))
    def test_mark_triggers_real_quote_and_partial(self):
        b,e,at,r=opened();later=at+timedelta(seconds=5);Q=q(later,"24999.9","25000",size=".01",uid="2")
        self.assertTrue(e.risk(table(),D(25000),later,later)["trigger"])
        z=e.reduce(CT,table(),Q,D(25000),later,later-timedelta(seconds=1),later,"liquidation",forced=True)
        self.assertEqual(z["vwap"],D("24999.9"));self.assertEqual(z["remaining"],D(".001"));self.assertTrue(e.liq_pending)
        self.assertTrue(z["requires_review"]);self.assertGreater(z["clearance_fee"],0)
        with self.assertRaises(Blocked):e.executable_usdt(CT,Q,later,later-timedelta(seconds=1))
    def test_host_actual_quote_priority_thin_then_solvent_close(self):
        b,e,at,_=opened();later=at+timedelta(seconds=5)
        # Gap in mark triggers risk, but actual book can be much better.
        Q=q(later,"28000","28000.1",size=".01",uid="2")
        x=e.reduce(CT,table(),Q,D(25000),later,later-timedelta(seconds=1),later,"forced",forced=True)
        self.assertEqual(x["qty"],D(".001"));self.assertEqual(x["remaining"],D(".001"))
        self.assertEqual(x["cash_credit"],0);self.assertTrue(e.liq_pending)
        nxt=later+timedelta(seconds=2);Q2=q(nxt,"28000.1","28000.2",uid="3")
        y=e.reduce(CT,table(),Q2,D(28000),nxt,nxt-timedelta(seconds=1),nxt,"continue same exit",forced=True)
        self.assertIsNone(e.pos);self.assertFalse(e.liq_pending);self.assertFalse(y["requires_review"])
        self.assertEqual(x["vwap"],D("28000"));self.assertEqual(y["vwap"],D("28000.1"))
        self.assertEqual(e.executable_usdt(CT,Q2,nxt,nxt-timedelta(seconds=1)),b.balance("binance","USDT"))
    def test_full_bankrupt_clearance_waived_but_review_blocks_new_risk(self):
        b,e,at,r=opened();later=at+timedelta(seconds=5)
        Q=q(later,"24999.9","25000",size="1",uid="2")
        x=e.reduce(CT,table(),Q,D(25000),later,later-timedelta(seconds=1),later,"forced fixture",forced=True)
        self.assertIsNone(e.pos);self.assertTrue(x["clearance_waived"])
        self.assertEqual(x["clearance_fee"],0);self.assertGreater(x["clearance_fee_candidate"],0)
        self.assertGreater(x["insurance_deficit_candidate"],0);self.assertTrue(e.snapshot()["settlement_review"])
        # Flat position does not imply finalized settlement or a new entry.
        with self.assertRaisesRegex(Blocked,"unresolved liquidation"):
            e.executable_usdt(CT,Q,later,later-timedelta(seconds=1))
        with self.assertRaises(Blocked):
            e.open(CT,table(),Q,1,D(".003"),2,D(25000),later,later-timedelta(seconds=1),later,"blocked")
    def test_unverified_comparison_blocks_entry(self):
        b,_,at=funded();e=IsolatedBTC(b)
        comp=TierTable("BTCUSDT",at,"https://github.com/freqtrade/freqtrade","comparison",(Tier(D(0),D(300000),D(150),D(".004"),D(0)),))
        with self.assertRaisesRegex(Blocked,"official product-specific"):
            e.open(CT,comp,q(at),1,D(".002"),2,D(50000),at,at-timedelta(seconds=1),at,"comparison")
        self.assertEqual(b.balance("binance","USDT"),198)
    def test_tier_and_self_limit(self):
        b,e,at=funded()
        with self.assertRaises(Blocked):e.open(CT,table(),q(at),1,D(".002"),4,D(50000),at,at-timedelta(seconds=1),at,"too aggressive")
        self.assertEqual(e.snapshot()["binance_usdt"],"198")
if __name__=="__main__":unittest.main()
