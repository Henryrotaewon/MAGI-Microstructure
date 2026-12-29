from datetime import datetime, timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from preflight import Blocked
from readiness_v2 import *

T=datetime(2027,1,3,9,tzinfo=KST)
W=RoundWindow(1,T,T+timedelta(hours=2),RULES_URL)
FX=D(1400)

def snap(at,kind,nav): return (at,kind,D(nav),FX)

class TestV2(unittest.TestCase):
    def test_common_fee_exact(self):
        for venue,prod,ccy,fee in [
            ("upbit","spot","KRW","500"),("bithumb","spot","KRW","2500"),
            ("binance","linear","USDT","500"),("okx","linear","USDT","500")]:
            self.assertEqual(execution_cost(venue,prod,ccy,"1000000"),(D(fee),D(500)))
        with self.assertRaises(Blocked): common_fee("binance","spot","USDT")
        with self.assertRaises(Blocked): common_fee("gate","spot","USDT")
        self.assertEqual(final_krw("100.5"),101)

    def test_early_window_not_auto_start(self):
        w=RoundWindow(1,T-timedelta(days=4),T+timedelta(days=3),"host-notice-fixture")
        self.assertFalse(w.eligible(w.starts))
        self.assertTrue(w.eligible(w.starts,explicit_host_start=True,official_test=True,
                                   runtime_verified=True,disclosed=True,preliminary_archived=True))
        self.assertFalse(w.eligible(w.ends,explicit_host_start=True,official_test=True,
                                    runtime_verified=True,disclosed=True,preliminary_archived=True))
        self.assertEqual(schedule()[0].starts,T)
        self.assertEqual(schedule([w,*schedule()[1:]])[0],w)
        with self.assertRaises(Blocked): schedule([w,w,w])

    def test_candle_fx(self):
        now=T+timedelta(seconds=15)
        self.assertEqual(MinuteFX("upbit",FX,T-timedelta(minutes=1),T,"candle-id").validate(now),FX)
        with self.assertRaises(Blocked): MinuteFX("upbit",FX,T,T,"incomplete").validate(now)
        with self.assertRaises(Blocked): MinuteFX("upbit",FX,T-timedelta(minutes=2),T,"stale").validate(now)
        with self.assertRaises(Blocked): MinuteFX("upbit",FX,T-timedelta(minutes=1),now+timedelta(seconds=1),"future").validate(now)
        with self.assertRaises(Blocked): MinuteFX("bithumb",FX,T-timedelta(minutes=1),T,"candle").validate(now)
        self.assertEqual(MinuteFX("bithumb",FX,T-timedelta(minutes=1),T,"candle","timeout-evidence").validate(now),FX)

    def test_hourly_mdd_and_end(self):
        obs=[snap(T,"start",5000000),snap(T+timedelta(hours=1),"hourly",6000000),
             snap(W.ends,"end",4500000)]
        rows,mdd=nav_snapshots(W,obs,complete=True)
        self.assertEqual(mdd,25)
        self.assertEqual(rows[-1]["peak_krw"],6000000)
        with self.assertRaises(Blocked): nav_snapshots(W,[obs[0],obs[2]],complete=True)

    def test_post_fill_completeness(self):
        f=T+timedelta(seconds=5)
        obs=[snap(T,"start",5000000),snap(f,"post_fill",3000000)]
        self.assertEqual(nav_snapshots(W,obs,fills=[f])[1],40)
        with self.assertRaises(Blocked): nav_snapshots(W,obs)
        with self.assertRaises(Blocked): nav_snapshots(W,[obs[0]],fills=[f])

    def test_daily_included_in_ranked_mdd(self):
        w=RoundWindow(1,T,T+timedelta(days=1),RULES_URL)
        daily=T+timedelta(hours=22,minutes=30)
        obs=[snap(T,"start",5000000)]
        for h in range(1,24):
            if h==23: obs.append(snap(daily,"daily",1000000))
            obs.append(snap(T+timedelta(hours=h),"hourly",4500000))
        obs.append(snap(w.ends,"end",4500000))
        self.assertEqual(nav_snapshots(w,obs,complete=True)[1],80)
        with self.assertRaises(Blocked): nav_snapshots(w,[x for x in obs if x[1]!="daily"],complete=True)

    def test_invalid_observations(self):
        for obs in [
            [snap(T,"start",4999999)], [snap(T,"start",5000000),snap(T+timedelta(minutes=5),"hourly",5000000)],
            [snap(T,"start",5000000),snap(T+timedelta(hours=1),"end",5000000)],
            [snap(T,"start",5000000),snap(W.ends,"end",-1)],
            [snap(T,"start",5000000),snap(W.ends,"end",5000000),snap(W.ends,"end",5000000)],
        ]:
            with self.assertRaises(Blocked): nav_snapshots(W,obs)

    def test_group_not_transitive(self):
        # A=10%, B=9.1%, C=8.2%. A/B group first even though C is close to B.
        rs=[Result("A",D("5500000"),D(20)),Result("B",D("5455000"),D(10)),
            Result("C",D("5410000"),D(1)),Result("D",D(0),D(100)),
            Result("E",D(6000000),D(0),False)]
        self.assertEqual(rank_round(2,rs),[("B",1,10),("A",2,8),("C",3,6),("D",4,4),("E",None,0)])

    def test_exact_tie_unresolved(self):
        with self.assertRaises(Blocked):
            rank_round(1,[Result("A",D(5000000),D(5)),Result("B",D(5000000),D(5))])

    def test_zero_and_dq(self):
        self.assertEqual(rank_round(3,[Result("zero",D(0),D(100)),Result("dq",D(5000000),D(1),True,True)]),
                         [("zero",1,15),("dq",None,0)])
        with self.assertRaises(Blocked): rank_round(1,[Result("zero",D(0),D(99))])

    def test_journal_persistence_integrity(self):
        with TemporaryDirectory() as d:
            p=Path(d)/"aurora-candidate-r1.jsonl"
            j=CandidateJournal(p,W)
            one=j.append(T,"snapshot",{"nav":SEED_KRW})
            two=j.append(T+timedelta(seconds=1),"trade",{"balance":D("4999999.99")})
            j2=CandidateJournal(p,W)
            self.assertEqual(len(j2.replay(expected_head=two)),2)
            with self.assertRaises(Blocked): j2.replay(expected_head=one)
            with self.assertRaises(Blocked): j2.append(T,"trade",{"bad":"backdated"})
            old=p.read_text()
            p.write_text(old.replace("4999999.99","4999998.99"))
            with self.assertRaises(ValueError): j2.replay()
            p.write_text(old[:-1])
            with self.assertRaises(ValueError): j2.replay()
            p.write_text(old.splitlines()[0]+"\n")
            with self.assertRaises(Blocked): j2.replay(expected_head=two)

    def test_journal_wrong_round_path(self):
        with TemporaryDirectory() as d:
            with self.assertRaises(Blocked): CandidateJournal(Path(d)/"arena_state.json",W)
            p=Path(d)/"aurora-candidate-r1.jsonl"
            CandidateJournal(p,W).append(T,"snapshot",{"nav":5000000})
            altered=RoundWindow(1,T,T+timedelta(hours=3),RULES_URL)
            with self.assertRaises(ValueError): CandidateJournal(p,altered).replay()

    def test_edge_gate_long_short_and_cost(self):
        args=dict(quantity="1",win_probability=".6",slippage_per_side="0",min_expected_net="0")
        self.assertFalse(cost_gate("bithumb","spot","KRW","100","100.4","99.5",side=1,**args)["eligible"])
        self.assertTrue(cost_gate("okx","linear","USDT","100","98","101",side=-1,**args)["eligible"])
        self.assertFalse(cost_gate("okx","linear","USDT","100","98","101",side=-1,
            **{**args,"win_probability":".2"})["eligible"])

if __name__=="__main__": unittest.main()
