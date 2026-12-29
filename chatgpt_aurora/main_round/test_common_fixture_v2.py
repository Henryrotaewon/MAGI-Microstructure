from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime,timedelta
from decimal import Decimal as D
import json,unittest
from preflight import Quote,sync_pair,Blocked,KST
from readiness_v2 import nav_snapshots,RoundWindow
from run_common_fixture_v2 import run,fx_case

T=datetime(2027,1,3,9,tzinfo=KST)
def q(v,p,s):
    return Quote(v,"BTC/KRW","spot",v,T+timedelta(seconds=p),T+timedelta(seconds=s),
                 ((D(99),D(100)),),((D(100),D(100)),))
class TestFinalCommonV2(unittest.TestCase):
    def test_all_cases(self):
        r=run(Path(__file__).with_name("common_fixture_v2_draft.json"))
        self.assertEqual(r["draft_passed"],17)
        self.assertFalse(r["official_fixture_pass"]);self.assertFalse(r["score_eligible"])
        x=[c for c in r["results"] if c["id"]=="quote-freshness-and-pair-skew"][0]
        self.assertFalse(x["trace"][3]["blocked"])
    def test_common_vs_local(self):
        a,b=q("upbit",0,4),q("bithumb",3,4)
        sync_pair(a,b,T+timedelta(seconds=5),T-timedelta(seconds=1))
        with self.assertRaises(Blocked):
            sync_pair(a,b,T+timedelta(seconds=5),T-timedelta(seconds=1),strict_exchange_skew=True)
    def test_stale_not_waived(self):
        a,b=q("upbit",0,4),q("bithumb",3,4)
        with self.assertRaises(Blocked):sync_pair(a,b,T+timedelta(seconds=5,microseconds=1),T-timedelta(seconds=1))
    def test_receipt_boundary_and_signal(self):
        a,b=q("upbit",0,1),q("bithumb",2,3)
        sync_pair(a,b,T+timedelta(seconds=4),T-timedelta(seconds=1))
        with self.assertRaises(Blocked):sync_pair(a,b,T+timedelta(seconds=4),T+timedelta(seconds=1))
        b=q("bithumb",2,4)
        with self.assertRaises(Blocked):sync_pair(a,b,T+timedelta(seconds=4),T-timedelta(seconds=1))
    def test_daily_changes_highwater(self):
        w=RoundWindow(1,T,T+timedelta(days=1),"fixture")
        obs=[(T,"start",D(5000000),D(1345))]
        obs.append((T+timedelta(hours=22,minutes=30),"daily",D(6000000),D(1345)))
        obs.append((w.ends,"end",D(5400000),D(1345)))
        report,mdd=nav_snapshots(w,obs)
        self.assertEqual(mdd,D(10));self.assertEqual(report[-1]["peak_krw"],D(6000000))
    def test_no_official_self_certification(self):
        p=Path(__file__).with_name("common_fixture_v2_draft.json")
        d=json.loads(p.read_text());d["status"]="OFFICIAL"
        with TemporaryDirectory() as root:
            f=Path(root)/"case.json";f.write_text(json.dumps(d))
            with self.assertRaises(Blocked):run(f)
    def test_bad_mdd_expectation_must_fail(self):
        d=json.loads(Path(__file__).with_name("common_fixture_v2_draft.json").read_text())
        d["mdd_cases"][0]["expected_order"]=["A","B"]
        with TemporaryDirectory() as root:
            f=Path(root)/"case.json";f.write_text(json.dumps(d))
            with self.assertRaises(AssertionError):run(f)
if __name__=="__main__":unittest.main()
