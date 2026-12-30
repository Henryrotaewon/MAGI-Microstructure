import json,unittest,subprocess,sys
from datetime import datetime,timedelta
from pathlib import Path
from preflight import D,Blocked,Depth
from readiness_v2 import canonical
from dot_browser_public_ingest import inspect,quote_from_document,fx_original_from_document
R=Path(__file__).parent/"browser_public_20261230_1710"
def dt(s):return datetime.fromisoformat(s)
I=dt("2026-12-30T08:08:28.919418+00:00")
class BrowserPublic(unittest.TestCase):
    def setUp(self):self.rows=json.loads((R/"manifest.json").read_text());self.a=self.rows[0];self.b=self.rows[1];self.f=self.rows[2]
    def q(self,e,now=None,signal=I):
        return quote_from_document(R,e,signal=signal,now=now or dt(e["received"]))
    def test_actual_documents_depth_and_candle(self):
        x=inspect(R,probe_intent=I)
        self.assertEqual([q["age_ms"] for q in x["records"] if "age_ms" in q],[1087,952,416])
        self.assertTrue(x["distinct_btc_updates"]);self.assertFalse(x["trade_executed"])
        self.assertEqual(x["records"][2]["rate_krw_usdt"],D("1346"))
        self.assertEqual(x["example_buy_gross"],D("13085"));self.assertEqual(x["example_sell_gross"],D("13081"))
        self.assertEqual(json.loads(canonical(x)),json.loads((R/"result.json").read_text()))
    def test_entrypoint_matches_archived_evidence(self):
        out=subprocess.check_output([sys.executable,str(R.parent/'round_entrypoint.py'),'paper-browser-check',str(R),'--probe-intent',I.isoformat()],text=True)
        self.assertEqual(json.loads(out),json.loads((R/'result.json').read_text()))
    def test_actual_source_rejected_on_url_or_hash_or_fabricated_status(self):
        for delta in (dict(url="https://invalid.example/v1/orderbook?markets=KRW-BTC"),dict(raw_sha256="0"*64),
                      dict(market="KRW-ETH"),dict(http_status_observed=200),dict(source="http")):
            with self.assertRaises(Blocked):self.q({**self.a,**delta})
    def test_live_staleness_and_pre_signal_are_rejected(self):
        with self.assertRaises(Blocked):self.q(self.a,dt(self.a["received"])+timedelta(seconds=6))
        with self.assertRaises(Blocked):self.q(self.a,signal=dt(self.a["requested"]))
    def test_depth_not_reused_across_transport(self):
        q=self.q(self.a);depth=Depth();qty=q.asks[0][1]*D(".10")
        p=depth.plan(q,"buy",qty,q.receipt,I);depth.commit(p)
        # same timestamp/identity as native observation, do not reuse consumed first level;
        # another fill can use a higher ask level, not the consumed price.
        p2=depth.plan(q,"buy",D(".0001"),q.receipt,I)
        self.assertGreater(p2[2],q.asks[0][0]*D(".0001"))
        q2=self.q(self.b);p3=depth.plan(q2,"buy",D(".0001"),q2.receipt,I)
        self.assertEqual(p3[2],q2.asks[0][0]*D(".0001"))
    def test_fx_uses_only_completed_original_and_no_late_repricing(self):
        ref=dt("2026-12-30T08:10:00Z")
        f=fx_original_from_document(R,self.f,reference=ref,now=dt(self.f["received"]))
        self.assertEqual(f.candle_open,dt("2026-12-30T08:09:00Z"))
        with self.assertRaises(Blocked):fx_original_from_document(R,self.f,reference=ref,now=ref+timedelta(seconds=61))
        with self.assertRaises(Blocked):fx_original_from_document(R,self.f,reference=ref-timedelta(minutes=1),now=dt(self.f["received"]))
if __name__=="__main__":unittest.main()
