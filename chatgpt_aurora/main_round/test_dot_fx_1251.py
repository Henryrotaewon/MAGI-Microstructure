"""Host 12:51 regression: synthetic timestamps and amounts, no order API."""
from datetime import timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json,unittest,threading
from preflight import D,Blocked
from readiness_v2 import canonical
from dot_fx_1251 import POLICY,prior_kind,select,convert_execution,ExecutionFXJournal,audit_prior
from dot_public_capture import Capture,url_for
from dot_spot_runtime import CapturedSpot
from dot_slot_scheduler import PriorValuationShadowScheduler
from round_entrypoint import verify_shadow,poll_shadow_fx
from test_dot_slot_scheduler import T,W,FakeClock
from dot_paper_trade_loop import step

class FX1251(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"aurora-shadow-r1";self.r=CapturedSpot(self.root,W)
        self.meta=self.root.parent/"window.json"
        self.meta.write_text(canonical(dict(number=1,starts=W.starts,ends=W.ends,approval_ref=W.approval_ref)))
    def capture(self,offsets,seconds,*,kind="fx_eval",reference=T,status=200,venue="upbit"):
        req=T+timedelta(seconds=seconds-.1);recv=T+timedelta(seconds=seconds)
        rows=[]
        for offset in offsets:
            st=(reference.replace(second=0,microsecond=0)+timedelta(minutes=offset-1)).astimezone(timezone.utc)
            rows.append(dict(market="KRW-USDT",candle_date_time_utc=st.replace(tzinfo=None).isoformat(),
                        timestamp=int((st+timedelta(seconds=59)).timestamp()*1000),trade_price=1300+offset))
        return self.r.archive.save(Capture(venue,kind,"KRW-USDT",url_for(venue,kind,"KRW-USDT"),req,recv,
            status,json.dumps(rows).encode(),"" if status==200 else "HTTP "+str(status)))
    def start(self):
        return self.r.snapshot("start","start",T,T+timedelta(milliseconds=100),signal=T-timedelta(microseconds=1),
                               books=[],fx=None,valuation_policy=POLICY)
    def poll(self,offsets,seconds,kind="fx_eval",**kw):
        ref=self.capture(offsets,seconds,kind=kind,**kw)
        return self.r.poll_valuation_fx("p:"+str(seconds),"start",ref,T+timedelta(seconds=seconds))
    def exec(self,offsets,seconds,kind="fx",reference=T):
        ref=self.capture(offsets,seconds,kind=kind,reference=reference)
        return convert_execution(self.r.archive,ref,reference,T+timedelta(seconds=seconds),"12.5")
    def test_execution_exact_60(self):
        got=self.exec([0],60);self.assertEqual(got["krw_amount"],D("16250"));self.assertEqual(got["selection"],"original")
    def test_execution_late_original_future_forbidden(self):
        self.assertIsNone(self.exec([0,1,-1],61));self.assertIsNone(self.exec([1,-1],59))
    def test_execution_gap_previous_exclusive(self):
        got=self.exec([-2],61,prior_kind(T))
        self.assertEqual(got["selected_offset"],-2);self.assertEqual(got["krw_amount"],D("16225"))
        self.assertEqual(got["candle_close"],T-timedelta(minutes=2));self.assertEqual(got["historical_exclusive_to"],T-timedelta(minutes=1))
        self.assertIn("count=1",url_for("upbit",prior_kind(T),"KRW-USDT"))
        self.assertIn("2026-12-29T06%3A59%3A00Z",url_for("upbit",prior_kind(T),"KRW-USDT"))
    def test_independent_round_end_audit_no_mutation(self):
        got=self.exec([-2],61,prior_kind(T))
        ref=self.capture([-2],7200,kind=prior_kind(T))
        self.assertTrue(audit_prior(self.r.archive,got,T,ref,T+timedelta(seconds=7200))["matches"])
        ref=self.capture([-3],7201,kind=prior_kind(T))
        self.assertFalse(audit_prior(self.r.archive,got,T,ref,T+timedelta(seconds=7201))["matches"])
        self.assertEqual(got["selected_offset"],-2)
    def test_execution_unlimited_receipt(self):
        got=self.exec([-7],86400,prior_kind(T));self.assertEqual(got["selected_offset"],-7)
    def test_execution_early_or_wrong_historical_rejected(self):
        for offsets,seconds,kind in [([-1],59,prior_kind(T)),([0],61,prior_kind(T)),
                ([-1,-2],61,prior_kind(T)),([-1],61,prior_kind(T+timedelta(minutes=1)))]:
            with self.assertRaises(Blocked):self.exec(offsets,seconds,kind)
    def test_execution_missing_history_retries(self):
        self.assertIsNone(self.exec([],61,prior_kind(T)));self.assertEqual(self.exec([-2],86400,prior_kind(T))["selected_offset"],-2)
    def test_execution_append_only_restart_and_retry(self):
        r=ExecutionFXJournal(self.root.parent/"aurora-execution-fx-r1",W)
        r.register("funding-1",T,"-12.5",T)
        def evidence(offsets,seconds,kind):
            ref=self.capture(offsets,seconds,kind=kind)
            return r.archive.save(self.r.archive.read(ref))
        x,h=r.poll("funding-1",evidence([1,-1],60,"fx"),T+timedelta(seconds=60))
        self.assertIsNone(x)
        r=ExecutionFXJournal(r.root,W);self.assertIn("funding-1",r.replay(h)["pending"])
        x,h=r.poll("funding-1",evidence([],61,prior_kind(T)),T+timedelta(seconds=61))
        self.assertIsNone(x)
        x,h=r.poll("funding-1",evidence([-4],86400,prior_kind(T)),T+timedelta(days=1))
        self.assertEqual(x["krw_amount"],D("-16200"))
        self.assertEqual(r.replay(h)["final"]["funding-1"],x);self.assertFalse(r.replay(h)["pending"])
        with self.assertRaises(Blocked):r.poll("funding-1",evidence([0],86401,"fx"),T+timedelta(seconds=86401))
        self.assertEqual(r.replay(h)["head"],h)

    def test_valuation_original_priority_and_immutable(self):
        self.start();o,h=self.poll([2,0,1],121);self.assertEqual(o["selected_offset"],0)
        with self.assertRaises(Blocked):self.poll([-1],361,prior_kind(T))
        self.assertEqual(self.r.replay(h)[1],h)
    def test_valuation_successor_earliest(self):
        self.start();o,_=self.poll([2,1,-1],121);self.assertEqual(o["selected_offset"],1)
    def test_valuation_deadline_inclusive(self):
        self.start();o,_=self.poll([5],360);self.assertEqual(o["selected_offset"],5)
    def test_valuation_all_missing_never_hold(self):
        self.start();o,_=self.poll([-1],360);self.assertEqual(o["fx_status"],"pending")
        with self.assertRaisesRegex(Blocked,"prohibits final hold"):self.r.hold_valuation_fx("hold","start",T+timedelta(seconds=361))
        o,_=self.poll([5,0],361);self.assertEqual(o["fx_status"],"pending")
        o,_=self.poll([],362,prior_kind(T));self.assertEqual(o["fx_status"],"pending")
        o,h=self.poll([-4],400,prior_kind(T))
        self.assertEqual(o["fx_status"],"final");self.assertEqual(o["selection"],"prior_upbit")
        self.assertEqual(o["selected_offset"],-4);self.assertEqual(o["candle_open"],(T-timedelta(minutes=5)).astimezone(timezone.utc).isoformat())
        self.assertFalse(self.r.pending_fx());self.assertEqual(self.r.replay(h)[1],h)
        self.assertEqual(self.r.host_rank_mdd()["held_count"],0)
        self.assertEqual(self.r.host_rank_mdd()["samples"][0]["fx_status"],"final")
    def test_valuation_wrong_cutoff_or_predeadline_prohibited(self):
        self.start()
        with self.assertRaises(Blocked):self.poll([-1],359,prior_kind(T))
        with self.assertRaises(Blocked):self.poll([-1],361,prior_kind(T+timedelta(minutes=1)))
    def test_worker_restart_and_unbounded_history_retry(self):
        self.start();clock=FakeClock(T+timedelta(seconds=361));seen=[]
        def capture(a,v,k,m,timeout=4):
            clock.sleep(1);seen.append(k)
            return self.capture([] if len(seen)==1 else [-3],(clock.at-T).total_seconds(),kind=k,status=503 if len(seen)==1 else 200)
        s=PriorValuationShadowScheduler(self.root,W,clock=clock.clock,sleep=clock.sleep,capture=capture)
        a=s.poll_once()[0];self.assertEqual(a["output"]["fx_status"],"pending")
        self.assertFalse(verify_shadow(self.root,self.meta,a["head"])["complete"])
        clock.at=T+timedelta(days=1)
        s=PriorValuationShadowScheduler(self.root,W,clock=clock.clock,sleep=clock.sleep,capture=capture)
        b=s.poll_once()[0];self.assertEqual(b["output"]["selected_offset"],-3);self.assertEqual(seen,[prior_kind(T)]*2)
        self.assertFalse(s.runner.pending_fx())
    def test_valuation_worker_wait_does_not_block_actual_paper_entry(self):
        self.start();clock=FakeClock(T+timedelta(seconds=361));entered=threading.Event();release=threading.Event();errors=[]
        def blocked(a,v,k,m,timeout=4):
            entered.set()
            if not release.wait(5):raise AssertionError("FX request blocked risk thread")
            return self.capture([-3],(clock.at-T).total_seconds(),kind=k)
        s=PriorValuationShadowScheduler(self.root,W,clock=clock.clock,sleep=clock.sleep,capture=blocked,allow_one_holding=True)
        def worker():
            try:s.poll_once()
            except BaseException as e:errors.append(e)
        th=threading.Thread(target=worker);th.start()
        try:
            self.assertTrue(entered.wait(2))
            def capture_book(a,v,k,m,timeout=4):
                clock.sleep(.01);req=clock.at;clock.sleep(.1);recv=clock.at
                data=[dict(market=m,timestamp=int(req.timestamp()*1000),level=0,orderbook_units=[dict(bid_price=64990000,ask_price=65000000,bid_size=2,ask_size=2)])]
                return a.save(Capture(v,k,m,url_for(v,k,m),req,recv,200,json.dumps(data).encode()))
            buy=step(self.root,self.meta,s.runner.replay()[1],"buy",clock=clock.clock,capture=capture_book,valuation_v3=True)
            clock.sleep(2)
            sell=step(self.root,self.meta,buy["head"],"sell",clock=clock.clock,capture=capture_book,valuation_v3=True)
            self.assertTrue(sell["settlement"]["pending"])
            self.assertEqual(len(s.runner.pending_fx()),3)
            clock.sleep(1)
        finally:release.set();th.join(5)
        self.assertFalse(th.is_alive());self.assertFalse(errors,errors)
        self.assertEqual(len(s.runner.pending_fx()),2);self.assertEqual(s.runner.host_rank_mdd()["held_count"],0)

if __name__=="__main__":unittest.main()
