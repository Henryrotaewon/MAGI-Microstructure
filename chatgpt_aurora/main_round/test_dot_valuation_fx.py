"""Separate host evaluation tests; immutable v3 inputs/results not revised."""
from datetime import timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json,threading,unittest
from preflight import D,Blocked
from readiness_v2 import canonical
from dot_valuation_fx import POLICY,deadline,select
from dot_fx_grace import grace_fx
from dot_public_capture import Capture,url_for
from dot_spot_runtime import CapturedSpot
from dot_slot_scheduler import ValuationShadowScheduler
from dot_gate_scope_20261230 import isolated_one_way
from test_dot_slot_scheduler import T,W,FakeClock

class EvaluationTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)/"aurora-shadow-r1"
        self.r=CapturedSpot(self.root,W)
    def evidence(self,offsets,seconds,*,kind="fx_eval",venue="upbit",status=200):
        req=T+timedelta(seconds=seconds-0.1);recv=T+timedelta(seconds=seconds)
        rows=[]
        for offset in offsets:
            st=(T+timedelta(minutes=offset-1)).astimezone(timezone.utc)
            rows.append(dict(market="KRW-USDT",candle_date_time_utc=st.replace(tzinfo=None).isoformat(),
                        timestamp=int((st+timedelta(seconds=59)).timestamp()*1000),trade_price=1300+offset))
        return self.r.archive.save(Capture(venue,kind,"KRW-USDT",url_for(venue,kind,"KRW-USDT"),req,recv,
            status,json.dumps(rows).encode(),"" if status==200 else "HTTP "+str(status)))
    def start(self):
        self.r.snapshot("start","start",T,T+timedelta(milliseconds=500),signal=T-timedelta(microseconds=1),books=[],fx=None,valuation_policy=POLICY)
    def poll(self,offsets,seconds):
        ref=self.evidence(offsets,seconds)
        return self.r.poll_valuation_fx("p:"+str(seconds),"start",ref,T+timedelta(seconds=seconds))
    def test_original_at_60(self):
        self.start();o,_=self.poll([0],60);self.assertEqual(o["selected_offset"],0);self.assertEqual(o["fx_krw_usdt"],"1300")
    def test_first_observed_successor_and_no_rewrite(self):
        self.start();o,_=self.poll([2,1],121);self.assertEqual(o["selected_offset"],1)
        self.assertEqual(o["candle_open"],T.astimezone(timezone.utc).isoformat())
        self.assertEqual(o["candle_close"],(T+timedelta(minutes=1)).astimezone(timezone.utc).isoformat())
        before=self.r.replay()
        with self.assertRaises(Blocked):self.poll([0],122)
        self.assertEqual(before,self.r.replay())
    def test_late_original_priority(self):
        self.start();o,_=self.poll([2,1,0],121);self.assertEqual(o["selected_offset"],0)
    def test_incomplete_and_non_target_ignored(self):
        self.start();o,_=self.poll([1,6,-1],59);self.assertEqual(o["fx_status"],"pending")
        o,_=self.poll([2],90);self.assertEqual(o["fx_status"],"pending")
        o,_=self.poll([3,2],125);self.assertEqual(o["selected_offset"],2)
    def test_fifth_exact_deadline(self):
        self.start();o,_=self.poll([5],360);self.assertEqual(o["selected_offset"],5)
    def test_hold_only_after_6_minutes_and_rank_mdd(self):
        self.start();self.poll([],60)
        with self.assertRaises(Blocked):self.r.hold_valuation_fx("early","start",T+timedelta(seconds=360))
        o,_=self.poll([5],360.001);self.assertEqual(o["fx_status"],"pending")
        o,head=self.r.hold_valuation_fx("hold","start",T+timedelta(seconds=361))
        self.assertEqual(o["fx_status"],"pending_hold");r=CapturedSpot(self.root,W);self.assertEqual(r.replay(head)[1],head)
        self.assertEqual(r.host_rank_mdd()["held_count"],1);self.assertEqual(r.host_rank_mdd()["samples"][0]["nav_krw"],D(5000000))
    def test_execution_cannot_use_later_or_eval_endpoint(self):
        e=self.evidence([1],61,kind="fx")
        with self.assertRaises(Blocked):grace_fx(self.r.archive,e,T,T+timedelta(seconds=61))
        f=self.evidence([0],5)
        with self.assertRaises(Blocked):grace_fx(self.r.archive,f,T,T+timedelta(seconds=5))
    def test_fallback_no_http200_missing(self):
        a=self.evidence([],61);b=self.evidence([1],62,venue="bithumb")
        with self.assertRaises(Blocked):select(self.r.archive,a,T,T+timedelta(seconds=62),b)
    def test_distinct_evaluation_references(self):
        self.start();o,h=self.poll([],61);self.assertEqual(o["fx_status"],"pending")
        self.assertEqual(self.r.pending_fx()["start"]["deadline"],deadline(T).isoformat())

    def test_worker_checks_through_last_candle_grace_then_hold(self):
        clock=FakeClock(T+timedelta(seconds=1));self.start()
        observed=[]
        def miss(a,v,k,m,timeout=4):
            clock.sleep(.01);secs=(clock.at-T).total_seconds();observed.append(secs)
            return self.evidence([-1],secs)
        s=ValuationShadowScheduler(self.root,W,clock=clock.clock,sleep=clock.sleep,capture=miss,allow_one_holding=True)
        results=s.run_fx_worker(duration=362,interval=10)
        self.assertGreater(len(observed),30)
        self.assertLessEqual(observed[-1],360)
        self.assertGreater(observed[-1],350)
        self.assertEqual(results[-1]["output"]["fx_status"],"pending_hold")
        self.assertFalse(s.runner.pending_fx())
        self.assertEqual(s.runner.host_rank_mdd()["held_count"],1)

    def test_actual_shadow_entry_trade_and_verify_during_wait(self):
        from dot_paper_trade_loop import step,inspect
        from round_entrypoint import verify_shadow
        meta=self.root.parent/"window.json"
        meta.write_text(canonical(dict(number=1,starts=W.starts,ends=W.ends,approval_ref=W.approval_ref)))
        clock=FakeClock(T+timedelta(milliseconds=100))
        def capture(a,v,k,m,timeout=4):
            self.assertEqual(k,"book")
            clock.sleep(.01);req=clock.at;clock.sleep(.5);recv=clock.at
            rows=[dict(market=m,timestamp=int((req+timedelta(milliseconds=10)).timestamp()*1000),level=0,
                  orderbook_units=[dict(bid_price=64990000,ask_price=65000000,bid_size=2,ask_size=2)])]
            return a.save(Capture(v,k,m,url_for(v,k,m),req,recv,200,json.dumps(rows).encode()))
        s=ValuationShadowScheduler(self.root,W,clock=clock.clock,sleep=clock.sleep,capture=capture,allow_one_holding=True)
        mark=s.run_next(expected_head=s.runner.replay()[1])
        clock.at=T+timedelta(seconds=90)
        bought=step(self.root,meta,mark["head"],"buy",clock=clock.clock,capture=capture,valuation_v2=True)
        self.assertTrue(bought["settlement"]["pending"]);self.assertEqual(len(s.runner.pending_fx()),2)
        clock.at=T+timedelta(seconds=240)
        sold=step(self.root,meta,bought["head"],"sell",clock=clock.clock,capture=capture,valuation_v2=True)
        self.assertEqual(len(s.runner.pending_fx()),3)
        got=inspect(self.root,meta,sold["head"])
        self.assertEqual(len(got["verified_intents"]),2);self.assertEqual(verify_shadow(self.root,meta,sold["head"])["rank_mdd"]["pending_count"],3)
        self.assertFalse(verify_shadow(self.root,meta,sold["head"])["complete"])

    def test_worker_stall_does_not_stop_trade_or_liquidation_check(self):
        # Simulated clock and prices only, with the actual ledger/fill and Gate
        # isolated-margin trigger calculation. The FX network thread is deliberately
        # blocked while two atomic PAPER fills and the risk calculation complete.
        clock=FakeClock(T+timedelta(milliseconds=100))
        entered=threading.Event();release=threading.Event();result=[];errors=[]
        def capture(a,v,k,m,timeout=4):
            if k=="fx_eval":
                entered.set()
                if not release.wait(5):raise AssertionError("risk/trade blocked behind FX worker")
                return self.evidence([5],301)
            return clock.capture(a,v,k,m,timeout=timeout)
        s=ValuationShadowScheduler(self.root,W,clock=clock.clock,sleep=clock.sleep,capture=capture,allow_one_holding=True)
        s.run_next(expected_head=s.runner.replay()[1])
        clock.at=T+timedelta(seconds=61)
        def worker():
            try:result.extend(s.poll_once())
            except BaseException as e:errors.append(e)
        th=threading.Thread(target=worker);th.start()
        try:
            self.assertTrue(entered.wait(2))
            def paper(id,side,seconds):
                clock.at=T+timedelta(seconds=seconds);signal=clock.at
                clock.sleep(.1);ref=clock.capture(s.runner.archive,"upbit","book","KRW-BTC")
                o,h=s.runner.fill(id,execution=ref,books=[ref],fx=None,quantity="1",side=side,signal=signal,
                     observed=clock.at,reason="valuation wait synthetic regression",valuation_policy=POLICY,
                     expected_head=s.runner.replay()[1])
                return o
            buy=paper("buy","buy",90)
            self.assertIn(["upbit","BTC","1"],buy["state"]["balances"])
            terms=dict(enable_decimal=False,min_size="1",max_size="1000",multiplier=".0001",max_leverage="100")
            tiers=[dict(tier=1,limit="1000000",mmr=".003",deduction="0",maxleverage="100")]
            risk=dict(terms=terms,tiers=tiers,contracts=10,entry="50000",leverage="10",side=1,margin_after_funding="5.0375")
            self.assertFalse(isolated_one_way(mark="50000",**risk)["liquidation_trigger"])
            clock.at=T+timedelta(seconds=150)
            trigger=isolated_one_way(mark="45000",**risk)
            self.assertTrue(trigger["liquidation_trigger"]);self.assertIsNone(trigger["actual_settlement"])
            sell=paper("sell","sell",240)
            self.assertEqual(D(dict(((v,a),q) for v,a,q in sell["state"]["balances"]).get(("upbit","BTC"),0)),0)
            self.assertEqual(len(s.runner.pending_fx()),3)
            self.assertFalse(release.is_set());self.assertTrue(th.is_alive())
            clock.at=T+timedelta(seconds=301)
        finally:release.set();th.join(5)
        self.assertFalse(th.is_alive());self.assertFalse(errors,errors);self.assertEqual(len(result),1)
        self.assertEqual(result[0]["output"]["selected_offset"],5)
        self.assertEqual(len(s.runner.pending_fx()),2)
        r=CapturedSpot(self.root,W);head=s.runner.replay()[1];self.assertEqual(r.replay(head)[1],head)
        self.assertEqual(r.host_rank_mdd()["pending_count"],2)
        self.assertGreater(r.host_rank_mdd()["rank_mdd_pct"],0)

if __name__=="__main__":unittest.main()
