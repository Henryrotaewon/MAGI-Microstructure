import unittest,json
from datetime import timedelta,timezone
from pathlib import Path
from preflight import D,Blocked
from dot_portfolio_checkpoint import pack,restore
from dot_portfolio_migration import PortfolioMigration
from dot_okx_exception_portfolio import OKXPortfolio,copy_okx_prefix
from dot_okx_exception_supervisor import OKXSupervisor
from dot_public_capture import Capture,url_for
from test_dot_portfolio_migration import MigrationTests
from test_dot_okx_public import meta,books,fund
M="BTC-USDT-SWAP"
class OKXPortfolioTests(MigrationTests):
    def new(self):
        dest=self.base/"aurora-portfolio-shadow-r1";copy_okx_prefix(self.old.journal.path.parent,dest,self.w,self.head)
        p=OKXPortfolio(dest,self.w,fixture_mode=True)
        _,h=p.submit("attach","portfolio_attach",dict(source_head=self.head,mode="PAPER_CANDIDATE_ONLY"),self.t+timedelta(seconds=10),expected=self.head)
        return p,h
    def ok(self,p,kind,at,data):
        return p.archive.save(Capture("okx",kind,M,url_for("okx",kind,M),at-timedelta(milliseconds=100),at,200,json.dumps(dict(code="0",data=data)).encode()))
    def wire(self,p,h):
        # use the host test route only, synthetic quote; actual shared 15m lock.
        a=self.t+timedelta(seconds=11)
        q=self.capture(p.archive,"book","KRW-USDT",a,[dict(market="KRW-USDT",timestamp=int(a.timestamp()*1000),orderbook_units=[dict(bid_price="1352",ask_price="1353",bid_size="5000",ask_size="5000")])])
        _,h=p.submit("buy","portfolio_buy_usdt",dict(signal=a-timedelta(seconds=1),book=q,qty="100"),a,expected=h)
        z=a+timedelta(seconds=2);q=self.capture(p.archive,"book","KRW-USDT",z,[dict(market="KRW-USDT",timestamp=int(z.timestamp()*1000),orderbook_units=[dict(bid_price="1352",ask_price="1353",bid_size="5000",ask_size="5000")])])
        _,h=p.submit("buy-post","portfolio_postfill",dict(fill_id="buy",signal=a,spot_books={"USDT":q}),z,expected=h)
        f=self.fx(p.archive,z,z+timedelta(seconds=1));_,h=p.submit("buy-fx","portfolio_fx_poll",dict(target="buy-post",primary=f),z+timedelta(seconds=2),expected=h)
        at=z+timedelta(seconds=3)
        ev=dict(src="upbit",dest="binance",asset="USDT",network="TRC20",withdrawal_enabled=True,deposit_enabled=True,
            withdrawal_ref="https://example.com/test-source",deposit_ref="https://example.com/test-dest",fee_ref="https://example.com/test-fee",checked_at=at.isoformat(),minimum_withdrawal="5",minimum_deposit="1",
            official_withdrawal_fee=dict(official=True,venue="upbit",asset="USDT",network="TRC20",url="https://example.com/fixture",checked_at=at.isoformat(),fixed="2",rate="0"))
        d=dict(src="upbit",dest="binance",asset="USDT",network="TRC20",qty="100",evidence=ev)
        _,h=p.submit("wire","portfolio_transfer",d,at,expected=h)
        arr=at+timedelta(minutes=15)
        with self.assertRaises(Blocked):p.submit("too-early","portfolio_arrival",dict(transfer_id="wire",evidence="host_common_15min_model_shadow_only"),arr-timedelta(seconds=1),expected=h)
        _,h=p.submit("arrived","portfolio_arrival",dict(transfer_id="wire",evidence="host_common_15min_model_shadow_only"),arr,expected=h)
        return arr,h
    def test_restart_and_venue_mismatch(self):
        p,h=self.new()
        c=self.base/"portfolio-checkpoint-shadow-okx";pack(p,c,h)
        dst=self.base/"restored"/p.root.name;dst.parent.mkdir()
        q,out=restore(c,dst,self.w,h,fixture_mode=True)
        self.assertIsInstance(q,OKXPortfolio);self.assertEqual(out,p.replay(h))
        with self.assertRaisesRegex(Blocked,"wrong derivative engine"):PortfolioMigration(dst,self.w,fixture_mode=True)
    def opened(self):
        p,h=self.new()
        # First finance with actual shared paper route fixtures.
        a,h=self.wire(p,h)
        z=a+timedelta(seconds=1);ts=str(int((z-timedelta(milliseconds=10)).timestamp()*1000))
        i=self.ok(p,"instrument",z,[meta()]);t=self.ok(p,"tiers",z,[dict(instFamily="BTC-USDT",tier="1",minSz="0",maxSz="1000",mmr="0.004",imr="0.01",maxLever="100")])
        settled=(z.replace(second=0,microsecond=0)+timedelta(minutes=1))
        sch=self.ok(p,"funding_schedule",z,[dict(instId=M,instType="SWAP",ts=ts,fundingTime=str(int(settled.timestamp()*1000)),nextFundingTime=str(int((settled+timedelta(hours=8)).timestamp()*1000)))])
        q=self.ok(p,"swap_book",z,[books(ts=ts)]);m=self.ok(p,"mark",z,[dict(instId=M,instType="SWAP",markPx="48000",ts=ts)])
        x,h=p.submit("open","portfolio_open",dict(instrument=i,tiers=t,schedule=sch,book=q,mark=m,signal=a,side=1,contracts=".2",leverage=2,reason="fixture"),z,expected=h)
        self.assertEqual(x["fill"]["price_venue"],"okx");self.assertEqual(x["fill"]["qty"],"0.002")
        return p,h,z,i,t,settled
    def test_okx_pinned_future_and_funding_replay(self):
        p,h,z,i,t,settled=self.opened()
        # New position, after-fill view with the exact same OKX instrument.
        z2=z+timedelta(seconds=2);ts2=str(int((z2-timedelta(milliseconds=10)).timestamp()*1000));q2=self.ok(p,"swap_book",z2,[books(ts=ts2)])
        _,h=p.submit("postopen","portfolio_postfill",dict(fill_id="open",signal=z,instrument=i,deriv_book=q2),z2,expected=h)
        z3=settled+timedelta(seconds=1);ts3=str(int((z3-timedelta(milliseconds=10)).timestamp()*1000))
        q3=self.ok(p,"swap_book",z3,[books(ts=ts3)]);m3=self.ok(p,"mark",z3,[dict(instId=M,instType="SWAP",markPx="48000",ts=ts3)])
        # Scheduled funding remains unresolved but risk reduction must run.
        x,h=p.submit("close","portfolio_reduce",dict(instrument=i,tiers=t,book=q3,mark=m3,signal=z3-timedelta(seconds=1),reason="close with funding pending"),z3,expected=h)
        self.assertFalse(x["state"]["derivative"]["position"])
        z4=settled+timedelta(minutes=1,seconds=2);hist=self.ok(p,"funding_history_wide",z4,[fund(fundingTime=str(int(settled.timestamp()*1000)),realizedRate=".001")])
        mk=self.ok(p,"settle_mark_"+str(int(settled.timestamp()*1000)),z4,[[str(int(settled.timestamp()*1000)),"48000","49000","47000","49000","1"]])
        x,h=p.submit("fund","portfolio_funding",dict(settled=settled,raw=hist,settlement_mark=mk),z4,expected=h)
        self.assertEqual(D(x["funding"]["amount"]),D("-.096"));self.assertEqual(D(x["funding"]["settlement_mark"]),D(48000))
        with self.assertRaises(Blocked):p.submit("fund2","portfolio_funding",dict(settled=settled,raw=hist,settlement_mark=mk),z4,expected=h)
        c=self.base/"portfolio-checkpoint-shadow-okx-fund";pack(p,c,h);dest=self.base/"new"/p.root.name;dest.parent.mkdir()
        p2,out=restore(c,dest,self.w,h,fixture_mode=True);self.assertIsInstance(p2,OKXPortfolio);self.assertEqual(p2.replay(h),p.replay(h))
    def test_closed_liquidation_deficit_allows_postfill_hourly_restart_and_reentry(self):
        for price in ("24090.0","23000.0"):
            with self.subTest(price=price):
                # Each fixture uses a fresh original 5M cash account.
                if price!="24090.0":
                    self.tearDown();self.setUp()
                p,h,z,i,t,settled=self.opened()
                # Accept existing open's post-fill observation and evaluate
                # before the forced settlement event creates its own obligation.
                a=z+timedelta(seconds=2);ts=str(int((a-timedelta(milliseconds=10)).timestamp()*1000))
                book1=self.ok(p,"swap_book",a,[books(ts=ts)])
                _,h=p.submit("open-post","portfolio_postfill",dict(fill_id="open",signal=z,instrument=i,deriv_book=book1),a,expected=h)
                q=z+timedelta(seconds=4);tsq=str(int((q-timedelta(milliseconds=10)).timestamp()*1000))
                book2=self.ok(p,"swap_book",q,[books(ts=tsq,bids=[[price,"10","0","1"]],asks=[[str(D(price)+D(".1")),"12","0","1"]])])
                mark2=self.ok(p,"mark",q,[dict(instId=M,instType="SWAP",markPx=price,ts=tsq)])
                x,h=p.submit("forced","portfolio_forced",dict(instrument=i,tiers=t,book=book2,mark=mark2,signal=q-timedelta(seconds=1),reason="fixture forced full"),q,expected=h)
                self.assertIsNone(x["state"]["derivative"]["position"]);self.assertGreater(D(x["fill"]["insurance_deficit_candidate"]),0)
                self.assertEqual(D(x["state"]["derivative"]["debt"]),0)
                self.assertFalse(x["fill"]["requires_review"]);self.assertTrue(x["state"]["derivative"]["settlement_evidence"])
                self.assertGreaterEqual(D(x["state"]["derivative"]["binance_usdt"]),0)
                post=q+timedelta(seconds=1)
                y,h=p.submit("forced-post","portfolio_postfill",dict(fill_id="forced",signal=q),post,expected=h)
                self.assertGreater(D(y["nav_krw_component"]),0)
                # Close occurred before the scheduled funding event; confirm
                # actual realized fixture + exact completed mark and zero fee.
                k=settled+timedelta(minutes=1,seconds=2);hist=self.ok(p,"funding_history_wide",k,[fund(fundingTime=str(int(settled.timestamp()*1000)),realizedRate=".001")])
                mk=self.ok(p,"settle_mark_"+str(int(settled.timestamp()*1000)),k,[[str(int(settled.timestamp()*1000)),price,price,price,price,"1"]])
                val,h=p.submit("fund-zero","portfolio_funding",dict(settled=settled,raw=hist,settlement_mark=mk),k,expected=h)
                self.assertEqual(D(val["funding"]["amount"]),0)
                hourly=self.t+timedelta(hours=1);j=hourly+timedelta(milliseconds=2)
                val,h=p.submit("hourly","portfolio_snapshot",dict(slot=hourly,kind="hourly",signal=hourly),j,expected=h)
                self.assertGreater(D(val["nav_krw_component"]),0)
                cap=self.base/"portfolio-checkpoint-shadow-liquidation";pack(p,cap,h);dest=self.base/"restored"/p.root.name;dest.parent.mkdir()
                p2,r=restore(cap,dest,self.w,h,fixture_mode=True)
                self.assertEqual(r,p.replay(h));self.assertTrue(r["state"]["derivative"]["settlement_evidence"])
                # Reopening after a final flat isolated risk event must not
                # be blocked by old, informational insurer deficit evidence.
                n=j+timedelta(seconds=1);tsn=str(int((n-timedelta(milliseconds=10)).timestamp()*1000))
                ii=self.ok(p2,"instrument",n,[meta()]);tt=self.ok(p2,"tiers",n,[dict(instFamily="BTC-USDT",tier="1",minSz="0",maxSz="1000",mmr="0.004",imr="0.01",maxLever="100")])
                d1=n.replace(second=0,microsecond=0)+timedelta(minutes=1);sc=self.ok(p2,"funding_schedule",n,[dict(instId=M,instType="SWAP",ts=tsn,fundingTime=str(int(d1.timestamp()*1000)),nextFundingTime=str(int((d1+timedelta(hours=8)).timestamp()*1000)))])
                qq=self.ok(p2,"swap_book",n,[books(ts=tsn)]);mm=self.ok(p2,"mark",n,[dict(instId=M,instType="SWAP",markPx="48000",ts=tsn)])
                new,_=p2.submit("new-open","portfolio_open",dict(instrument=ii,tiers=tt,schedule=sc,book=qq,mark=mm,signal=j,side=1,contracts=".1",leverage=2,reason="fixture reentry"),n,expected=h)
                self.assertIsNotNone(new["state"]["derivative"]["position"])
    def test_actual_end_event_grace_but_no_new_trade(self):
        from readiness_v2 import RoundWindow
        from dot_spot_runtime import CapturedSpot
        from dot_fx_1251 import POLICY
        w=RoundWindow(1,self.t,self.t+timedelta(hours=1),self.w.approval_ref)
        base=self.base/"endcase";base.mkdir()
        old=CapturedSpot(base/"aurora-shadow-r1",w)
        _,head=old.snapshot("start","start",self.t,self.t+timedelta(milliseconds=1),signal=self.t-timedelta(microseconds=1),books=[],fx=None,valuation_policy=POLICY)
        _,head=old.poll_valuation_fx("start-fx","start",self.fx(old.archive,self.t,self.t+timedelta(seconds=1)),self.t+timedelta(seconds=2))
        root=base/"aurora-portfolio-shadow-r1";copy_okx_prefix(old.journal.path.parent,root,w,head)
        r=OKXPortfolio(root,w,fixture_mode=True)
        _,head=r.submit("attach","portfolio_attach",dict(source_head=head,mode="PAPER_CANDIDATE_ONLY"),self.t+timedelta(seconds=5),expected=head)
        at=w.ends+timedelta(milliseconds=2)
        val,head=r.submit("end","portfolio_snapshot",dict(kind="end",slot=w.ends,signal=w.ends),at,expected=head)
        self.assertEqual(D(val["nav_krw_component"]),5000000)
        f=self.fx(r.archive,w.ends,w.ends+timedelta(seconds=1))
        val,head=r.submit("end-fx","portfolio_fx_poll",dict(target="end",primary=f),w.ends+timedelta(seconds=2),expected=head)
        self.assertEqual(D(val["nav_krw"]),5000000)
        self.assertEqual(r.report()["samples"][-1]["at"],w.ends.isoformat())
        with self.assertRaisesRegex(Blocked,"outside isolated portfolio round"):
            r.submit("too-late","portfolio_spot_fill",{},at+timedelta(seconds=3),expected=head)
    def test_risk_worker_does_not_wait_on_blocked_funding_or_fx(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        p,h,z,i,t,settled=self.opened()
        now=settled+timedelta(seconds=5);received=now+timedelta(milliseconds=350);ts=str(int((received-timedelta(milliseconds=10)).timestamp()*1000))
        seen_f=threading.Event();seen_x=threading.Event();release=threading.Event()
        def cap(archive,v,k,m,**_):
            if v=="upbit":
                seen_x.set();release.wait(2);raise Blocked("FX fixture outage")
            if k=="funding_history_wide":
                seen_f.set();release.wait(2);raise Blocked("funding fixture outage")
            if k=="mark":
                return self.ok(p,k,received,[dict(instId=M,instType="SWAP",markPx="47000",ts=ts)])
            if k=="swap_book":
                return self.ok(p,k,received,[books(ts=ts,bids=[["46999.9","10","0","1"]],asks=[["47000.0","12","0","1"]])])
            self.fail(k)
        calls=[0]
        def clock():
            calls[0]+=1
            return now+timedelta(milliseconds=(calls[0] if calls[0]<7 else 450+calls[0]))
        sup=OKXSupervisor(p,clock=clock,capture=cap)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f=pool.submit(sup.funding_step);x=pool.submit(sup.fx_step)
            try:
                self.assertTrue(seen_f.wait(1) and seen_x.wait(1))
                out=sup.risk_step()
                self.assertEqual(out["fill"]["price_venue"],"okx")
                self.assertIsNone(p.replay()["state"]["derivative"]["position"])
            finally:release.set()
            with self.assertRaises(Blocked):f.result(2)
            with self.assertRaises(Blocked):x.result(2)
if __name__=="__main__":unittest.main()
