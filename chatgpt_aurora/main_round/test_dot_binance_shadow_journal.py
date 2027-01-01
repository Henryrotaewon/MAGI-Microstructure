import unittest,json
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime,timedelta,timezone
from preflight import Blocked,D
from readiness_v2 import schedule
from dot_public_capture import Capture,url_for
from dot_binance_shadow_journal import DerivativeShadow
T=datetime(2027,1,1,1,0,5,tzinfo=timezone.utc)
M="BTCUSDT"
def millis(t):return int(t.timestamp()*1000)
class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.root=Path(self.tmp.name)/"aurora-derivative-shadow-r1";self.w=schedule()[0]
        self.j=DerivativeShadow(self.root,self.w,fixture_mode=True);_,self.h=self.j.submit("genesis","genesis",{},T)
    def tearDown(self):self.tmp.cleanup()
    def cap(self,venue,kind,market,at,x):
        return self.j.archive.save(Capture(venue,kind,market,url_for(venue,kind,market),at-timedelta(milliseconds=500),at-timedelta(milliseconds=100),200,json.dumps(x).encode()))
    def buy(self):
        t=T+timedelta(seconds=1);r=self.cap("upbit","book","KRW-USDT",t,[dict(market="KRW-USDT",timestamp=millis(t-timedelta(milliseconds=200)),orderbook_units=[dict(bid_price="1352",ask_price="1353",bid_size="5000",ask_size="5000")])])
        _,self.h=self.j.submit("buy","buy_usdt",dict(signal=t-timedelta(seconds=1),book=r,qty="200"),t,expected=self.h);return t
    def transfer(self):
        t=self.buy()+timedelta(seconds=1);route=dict(src="upbit",dest="binance",asset="USDT",network="TRC20",withdrawal_enabled=True,deposit_enabled=True,
            withdrawal_ref="https://example.com/test-source",deposit_ref="https://example.com/test-dest",fee_ref="https://example.com/test-fee",checked_at=t.isoformat(),minimum_withdrawal="5",minimum_deposit="1",
            official_withdrawal_fee=dict(official=True,venue="upbit",asset="USDT",network="TRC20",url="https://example.com/fixture",checked_at=t.isoformat(),fixed="2",rate="0"))
        _,self.h=self.j.submit("wire","transfer",dict(src="upbit",dest="binance",asset="USDT",network="TRC20",qty="200",evidence=route),t,expected=self.h)
        return t
    def arrived(self):
        t=self.transfer();a=t+timedelta(minutes=15)
        with self.assertRaises(Blocked):self.j.submit("bad-arrival","arrival",dict(transfer_id="wire",evidence="host_common_15min_model_shadow_only"),a-timedelta(seconds=1),expected=self.h)
        _,self.h=self.j.submit("arrival","arrival",dict(transfer_id="wire",evidence="host_common_15min_model_shadow_only"),a,expected=self.h)
        return a
    def deriv(self,at,price="50000",uid=1,size="1",due=None):
        p=D(price);ts=millis(at-timedelta(milliseconds=200))
        c=self.cap("binance","instrument",M,at,{"symbols":[dict(symbol=M,baseAsset="BTC",quoteAsset="USDT",marginAsset="USDT",status="TRADING",contractType="PERPETUAL",liquidationFee="0.0125",filters=[
            dict(filterType="PRICE_FILTER",tickSize="0.10"),dict(filterType="LOT_SIZE",stepSize="0.001"),
            dict(filterType="MARKET_LOT_SIZE",stepSize="0.001",minQty="0.001",maxQty="120"),dict(filterType="MIN_NOTIONAL",notional="50")])]})
        book=self.cap("binance","swap_book",M,at,dict(lastUpdateId=uid,E=ts,T=ts,bids=[[str(p-D(".1")),size]],asks=[[str(p),size]]))
        mark=dict(symbol=M,markPrice=price,time=ts)
        if due:mark["nextFundingTime"]=millis(due)
        m=self.cap("binance","mark",M,at,mark)
        position=self.j.replay()["state"]["derivative"]["position"]
        if position:c=position["instrument_ref"]
        return dict(instrument=c,book=book,mark=m,signal=at-timedelta(seconds=1),tiers=dict(market=M,checked_at=at,source="https://example.com/fixture",evidence="FIXTURE_ONLY",source_kind="fixture",tiers=[dict(lower="0",upper="300000",max_leverage="150",mmr=".004",deduction="0")]))
    def opened(self):
        t=self.arrived()+timedelta(seconds=2);d=self.deriv(t)
        out,self.h=self.j.submit("enter","open",dict(d,side=-1,qty=".002",leverage="2",reason="fixture"),t,expected=self.h)
        self.assertEqual(out["state"]["derivative"]["position"]["qty"],"0.002")
        return t
    def fx(self,reference,at,kind="fx"):
        start=reference.replace(second=0,microsecond=0)-timedelta(minutes=1)
        return self.cap("upbit",kind,"KRW-USDT",at,[dict(market="KRW-USDT",candle_date_time_utc=start.strftime("%Y-%m-%dT%H:%M:%S"),trade_price="1350",timestamp=millis(start+timedelta(seconds=59)))])
    def test_restart_and_no_duplicate_after_close(self):
        t=self.opened();due=t+timedelta(seconds=5);a=t+timedelta(seconds=10)
        new=DerivativeShadow(self.root,self.w,fixture_mode=True);self.assertEqual(new.replay(self.h)["rows"],5)
        out,h=new.submit("exit","reduce",dict(self.deriv(a,"49000",uid=2),reason="fixture"),a,expected=self.h)
        self.assertIsNone(out["state"]["derivative"]["position"])
        receipt=a+timedelta(seconds=2);raw=self.cap("binance","funding_history",M,receipt,[dict(symbol=M,fundingTime=millis(due),fundingRate=".0001",markPrice="50000")])
        val,h=new.submit("fund","funding",dict(raw=raw,settled=due),receipt,expected=h)
        self.assertEqual(D(val["funding"]["amount"]),D(".01"))
        with self.assertRaises(Blocked):new.submit("fund-again","funding",dict(raw=raw,settled=due),receipt,expected=h)
        self.assertEqual(new.replay(h)["rows"],7)
    def test_execution_fx_pending_does_not_block_exit(self):
        t=self.opened();a=t+timedelta(seconds=4)
        row,h=self.j.submit("exit","reduce",dict(self.deriv(a,"49500",uid=2),reason="pending FX"),a,expected=self.h)
        self.assertIsNone(row["state"]["derivative"]["position"]);self.assertIn("enter",row["state"]["pending_fx"])
        raw=self.fx(t,a+timedelta(seconds=1));v,h=self.j.submit("enter-fx","fx_poll",dict(target="enter",primary=raw),a+timedelta(seconds=1),expected=h)
        self.assertEqual(v["status"],"final")
        with self.assertRaises(Blocked):self.j.submit("enter-dup","fx_poll",dict(target="enter",primary=raw),a+timedelta(seconds=2),expected=h)
        self.assertEqual(self.j.replay(h)["rows"],7)
    def test_integrated_range_backfill_matured_gate_and_exit(self):
        from test_dot_binance_funding_backfill import fixture
        t=self.arrived()+timedelta(seconds=2);due=t.replace(second=0,microsecond=0)+timedelta(minutes=1)
        d=self.deriv(t,due=due)
        _,h=self.j.submit("enter","open",dict(d,side=-1,qty=".002",leverage="2",reason="fixture"),t,expected=self.h)
        exit_at=due+timedelta(seconds=2);_,h=self.j.submit("exit","reduce",dict(self.deriv(exit_at,"49500",uid=2),reason="funding absent"),exit_at,expected=h)
        fresh=DerivativeShadow(self.root,self.w,fixture_mode=True)
        self.assertEqual(len(fresh.replay(h)["state"]["funding_schedule"]["expected"]),1)
        at=exit_at+timedelta(seconds=2)
        with self.assertRaisesRegex(Blocked,"unresolved matured"):
            fresh.submit("new-risk","open",dict(self.deriv(at,uid=3),side=1,qty=".002",leverage="2",reason="fixture"),at,expected=h)
        root=self.root/"funding_ranges";root.mkdir()
        actual=due+timedelta(milliseconds=1)
        ref=fixture(root,t,at,[dict(symbol="BTCUSDT",fundingTime=millis(actual),fundingRate=".0001",markPrice="50000")])
        polled=at+timedelta(seconds=3)
        out,h=fresh.submit("range-one","funding_range",dict(raw=ref),polled,expected=h)
        self.assertEqual(D(out["applied"][0]["amount"]),D(".01"))
        self.assertEqual(out["state"]["funding_schedule"]["expected"],[])
        out2,h=fresh.submit("range-two","funding_range",dict(raw=ref),polled+timedelta(seconds=1),expected=h)
        self.assertEqual(out2["applied"],[])
        self.assertEqual(fresh.replay(h)["rows"],8)
    def test_portfolio_mark_fx_once_and_exact_balance(self):
        t=self.opened()+timedelta(seconds=3);x=self.deriv(t,"50000",uid=9)
        out,h=self.j.submit("mark","mark",dict(signal=t-timedelta(seconds=1),instrument=x["instrument"],deriv_book=x["book"]),t,expected=self.h)
        self.assertEqual(out["fx_status"],"pending")
        self.assertGreater(D(out["nav_usdt_component"]),0)
        a=t+timedelta(seconds=1);v,h=self.j.submit("mark-fx","fx_poll",dict(target="mark",primary=self.fx(t,a,"fx_eval")),a,expected=h)
        self.assertEqual(D(v["nav_krw"]),D(out["nav_krw_component"])+D(out["nav_usdt_component"])*1350)
        self.assertEqual(self.j.replay(h)["rows"],7)
    def test_actual_shadow_rejects_fixture_and_forged_proof(self):
        t=self.arrived()+timedelta(seconds=2);d=self.deriv(t)
        j=DerivativeShadow(self.root,self.w)
        with self.assertRaisesRegex(Blocked,"official tier proof"):
            j.submit("fake","open",dict(d,side=1,qty=".002",leverage="2",reason="fixture"),t,expected=self.h)
        d["tiers"].update(source_kind="official_screen",source="https://www.binance.com/en/futures/trading-rules/perpetual/leverage-margin",evidence="sha256:"+"a"*64)
        with self.assertRaisesRegex(Blocked,"tier proof absent"):
            j.submit("fake2","open",dict(d,side=1,qty=".002",leverage="2",reason="fixture"),t,expected=self.h)
        self.assertEqual(j.replay(self.h)["rows"],4)
    def test_bad_raw_and_anchor_no_mutation(self):
        t=self.arrived()+timedelta(seconds=2);d=self.deriv(t)
        with self.assertRaises(Blocked):self.j.submit("wrong-anchor","open",dict(d,side=1,qty=".002",leverage="2",reason="fixture"),t,expected="0"*64)
        with self.assertRaises(Blocked):self.j.submit("wrong-data","open",dict(d,book="sha256:"+"a"*64,side=1,qty=".002",leverage="2",reason="fixture"),t,expected=self.h)
        self.assertEqual(self.j.replay(self.h)["rows"],4)
if __name__=="__main__":unittest.main()
