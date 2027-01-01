import json,unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import timedelta
from decimal import Decimal as D
from dot_spot_runtime import CapturedSpot
from dot_portfolio_migration import PortfolioMigration,copy_prefix
from dot_public_capture import Capture,url_for
from readiness_v2 import schedule
from dot_fx_1251 import POLICY
from preflight import Blocked
class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();base=Path(self.tmp.name);self.w=schedule()[0];self.t=self.w.starts
        self.old=CapturedSpot(base/"aurora-shadow-r1",self.w)
        _,h=self.old.snapshot("start","start",self.t,self.t+timedelta(milliseconds=1),signal=self.t-timedelta(microseconds=1),books=[],fx=None,valuation_policy=POLICY)
        f=self.capture(self.old.archive,"fx_eval","KRW-USDT",self.t+timedelta(seconds=1),
            [{"market":"KRW-USDT","candle_date_time_utc":(self.t-timedelta(minutes=1)).astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),"trade_price":"1350","timestamp":int((self.t-timedelta(seconds=1)).timestamp()*1000)}])
        _,h=self.old.poll_valuation_fx("start-fx","start",f,self.t+timedelta(seconds=2))
        self.head=h;self.base=base
    def tearDown(self):self.tmp.cleanup()
    def capture(self,a,kind,market,at,raw):
        return a.save(Capture("upbit",kind,market,url_for("upbit",kind,market),at-timedelta(milliseconds=100),at,200,json.dumps(raw).encode()))
    def book(self,a,at,price="67000000"):
        return self.capture(a,"book","KRW-BTC",at,[{"market":"KRW-BTC","timestamp":int(at.timestamp()*1000),"orderbook_units":[{"ask_price":price,"bid_price":"66990000","ask_size":"2","bid_size":"2"}]}])
    def attach(self,head=None):
        dst=self.base/"aurora-portfolio-shadow-r1";head=head or self.head
        copy_prefix(self.old.journal.path.parent,dst,self.w,head);p=PortfolioMigration(dst,self.w,fixture_mode=True)
        prior=p.j.path.read_bytes();out,h=p.submit("attach","portfolio_attach",{"source_head":head,"mode":"PAPER_CANDIDATE_ONLY"},self.t+timedelta(seconds=10),expected=head)
        self.assertTrue(p.j.path.read_bytes().startswith(prior));self.assertEqual(prior,self.old.journal.path.read_bytes())
        return p,h,out,prior
    def test_single_capital_exact_prefix(self):
        p,h,out,prior=self.attach();self.assertEqual(out["spot"]["balances"],[["upbit","KRW","5000000"]])
        self.assertEqual(p.replay(h)["rows"],4)
        with self.assertRaises(Blocked):p.submit("reset","genesis",{},self.t+timedelta(seconds=11),expected=h)
    def test_existing_spot_inventory_retained_in_valuation(self):
        at=self.t+timedelta(seconds=4);q=self.book(self.old.archive,at)
        _,head=self.old.fill("legacy-buy",execution=q,books=[q],fx=None,quantity="0.001",side="buy",signal=at-timedelta(seconds=1),observed=at,reason="legacy fixture",valuation_policy=POLICY)
        f=self.capture(self.old.archive,"fx_eval","KRW-USDT",at+timedelta(seconds=1),
            [{"market":"KRW-USDT","candle_date_time_utc":(self.t-timedelta(minutes=1)).astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),"trade_price":"1350","timestamp":int((self.t-timedelta(seconds=1)).timestamp()*1000)}])
        _,head=self.old.poll_valuation_fx("legacy-fx","legacy-buy",f,at+timedelta(seconds=2))
        p,h,out,prior=self.attach(head);self.assertIn(["upbit","BTC","0.001"],out["spot"]["balances"])
        later=self.t+timedelta(seconds=11)
        with self.assertRaisesRegex(Blocked,"unpriced portfolio"):
            p.submit("mark-fail","portfolio_mark",dict(signal=later-timedelta(seconds=1)),later,expected=h)
        qr=self.book(p.archive,later)
        out,h=p.submit("mark","portfolio_mark",dict(signal=later-timedelta(seconds=1),spot_books={"BTC":qr}),later,expected=h)
        self.assertEqual(D(out["nav_krw_component"]),D("4999856.01"))
        self.assertTrue(p.j.path.read_bytes().startswith(prior))
    def fx(self,a,ref,at):
        from datetime import timezone
        minute=ref.replace(second=0,microsecond=0)-timedelta(minutes=1)
        return self.capture(a,"fx_eval","KRW-USDT",at,[{"market":"KRW-USDT","candle_date_time_utc":minute.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),"trade_price":"1350","timestamp":int((minute+timedelta(seconds=59)).timestamp()*1000)}])
    def test_scheduled_and_provisional_mdd(self):
        p,h,_,_=self.attach()
        slot=self.t+timedelta(hours=1);at=slot+timedelta(milliseconds=1)
        out,h=p.submit("hour1","portfolio_snapshot",dict(slot=slot,kind="hourly",signal=slot-timedelta(microseconds=1)),at,expected=h)
        self.assertIsNone(out["provisional"])
        f=self.fx(p.archive,slot,slot+timedelta(seconds=1))
        _,h=p.submit("hour1-fx","portfolio_fx_poll",dict(target="hour1",primary=f),slot+timedelta(seconds=2),expected=h)
        slot2=slot+timedelta(hours=1);out,h=p.submit("hour2","portfolio_snapshot",dict(slot=slot2,kind="hourly",signal=slot2-timedelta(microseconds=1)),slot2+timedelta(milliseconds=1),expected=h)
        self.assertEqual(D(out["provisional"]["nav_krw"]),D(5000000))
        report=p.report(h);self.assertEqual(len(report["samples"]),3);self.assertTrue(report["samples"][-1]["provisional"])
        f=self.fx(p.archive,slot2,slot2+timedelta(seconds=1))
        _,h=p.submit("hour2-fx","portfolio_fx_poll",dict(target="hour2",primary=f),slot2+timedelta(seconds=2),expected=h)
        report=p.report(h);self.assertEqual(len(report["samples"]),4);self.assertEqual(D(report["observed_mdd_pct"]),0)
        self.assertFalse(report["missing"]);self.assertFalse(report["pending_fx"])
    def test_spot_postfill_obligation_blocks_new_risk(self):
        p,h,_,_=self.attach();at=self.t+timedelta(seconds=11);q=self.book(p.archive,at)
        out,h=p.submit("spot-fill","portfolio_spot_fill",dict(book=q,signal=at-timedelta(seconds=1),qty=".001",side="buy",reason="fixture"),at,expected=h)
        with self.assertRaisesRegex(Blocked,"evaluation outstanding"):
            p.submit("extra-risk","portfolio_spot_fill",dict(book=q,signal=at-timedelta(seconds=1),qty=".001",side="buy",reason="fixture"),at,expected=h)
        later=at+timedelta(seconds=2);qr=self.book(p.archive,later)
        out,h=p.submit("post","portfolio_postfill",dict(fill_id="spot-fill",signal=at,spot_books={"BTC":qr}),later,expected=h)
        self.assertEqual(D(out["nav_krw_component"]),D("4999856.01"))
        self.assertFalse(p.report(h)["pending_postfill"])
    def test_tampered_prefix_blocked(self):
        p,h,out,prior=self.attach();raw=p.j.path.read_bytes();p.j.path.write_bytes(raw.replace(b"5000000",b"6000000",1))
        with self.assertRaises(ValueError):p.replay(h)
if __name__=="__main__":unittest.main()
