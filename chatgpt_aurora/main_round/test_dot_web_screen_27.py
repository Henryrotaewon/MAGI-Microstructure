import copy,json,sys,subprocess,unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from datetime import datetime,timedelta
from dataclasses import replace
from preflight import D,Blocked,Quote,sync_pair
from readiness_v2 import canonical
from dot_web_screen_27 import *
R=Path(__file__).parent/"screen_public_20261230_1719"
I=datetime.fromisoformat("2026-12-30T08:17:33.567360+00:00")
class WebScreen27(unittest.TestCase):
    def setUp(self):
        self.rows=json.loads((R/"manifest.json").read_text())
        self.q,self.shown=load_quote(R,self.rows[0],signal=I,now=datetime.fromisoformat("2026-12-30T08:19:31.717Z"))
        self.q2,_=load_quote(R,self.rows[1],signal=I,now=datetime.fromisoformat("2026-12-30T08:19:38.253Z"))
    def test_real_screen_paper_replay_and_marker(self):
        got=inspect(R,probe_intent=I)
        self.assertEqual(D(got["last_cash_krw"]),D("4999968.648"));self.assertEqual(got["last_btc"],D(0))
        for row in got["ledger"]:
            self.assertIsNone(row["data"]["quote_at"]);self.assertEqual(row["data"]["quote_source"],MARKER)
            self.assertEqual(row["data"]["quote_age_basis"],"received_at")
        self.assertFalse(got["strategy_trade"]);self.assertFalse(got["score_eligible"])
        self.assertEqual(json.loads(canonical(got)),json.loads((R/"result.json").read_text()))
    def test_receipt_age_5_inclusive_and_signal_required(self):
        self.q.validate(self.q.receipt+timedelta(seconds=5),I)
        with self.assertRaises(Blocked):self.q.validate(self.q.receipt+timedelta(seconds=5,microseconds=1),I)
        with self.assertRaises(Blocked):self.q.validate(self.q.receipt,self.q.capture_start)
        with self.assertRaises(Blocked):replace(self.q,venue_at=self.q.receipt).validate(self.q.receipt,I)
    def test_actual_displayed_size_conservative_and_zero_skipped(self):
        self.assertEqual(self.shown["displayed_asks"][0],(D("65393000"),D(".024"),D(".023")))
        self.assertNotIn(D("65424000"),[p for p,q in self.q.asks])
        self.assertEqual(self.q.asks[0][1],D(".023"))
    def changed(self,mutate):
        with TemporaryDirectory() as d:
            root=Path(d);data=json.loads((R/self.rows[0]["file"]).read_text());mutate(data)
            raw=json.dumps(data,ensure_ascii=False).encode();(root/"screen_1.json").write_bytes(raw)
            r={**self.rows[0],"sha256":sha256(raw).hexdigest()}
            with self.assertRaises((Blocked,KeyError)):load_quote(root,r,signal=I,now=self.q.receipt)
    def test_bad_identity_missing_side_quantity_or_receipt_blocked(self):
        for fn in (lambda d:d["screen"].update(url="https://other.invalid"),lambda d:d["screen"].update(bidRows=[]),
                   lambda d:d["screen"]["askRows"][0].__setitem__(1,""),lambda d:d.pop("received"),
                   lambda d:d["screen"].update(unitText="수량(ETH)"),lambda d:d["screen"].update(exchangeTimestamp=1798618771000)):
            self.changed(fn)
    def test_no_repeat_depth_even_same_visible_quote_later(self):
        depth=ReceiptAwareDepth();q=self.q;p=depth.plan(q,"buy",D(".0023"),q.receipt,I);depth.commit(p)
        same=replace(q,receipt=q.receipt+timedelta(seconds=1),capture_start=q.capture_start+timedelta(seconds=1))
        x=depth.plan(same,"buy",D(".0002"),same.receipt,I)
        self.assertGreater(x[2],D(".0002")*q.asks[0][0])
        # Changed screen elsewhere cannot reload the same best ask (price AND size unchanged).
        self.assertNotEqual(self.q2.update_id,q.update_id)
        x=depth.plan(self.q2,"buy",D(".0002"),self.q2.receipt,I)
        self.assertGreater(x[2],D(".0002")*q.asks[0][0])
    def test_cross_transport_cannot_duplicate_used_price(self):
        q=self.q
        native=Quote(q.venue,q.symbol,q.product,"native:j",q.receipt-timedelta(seconds=1),
                     q.receipt-timedelta(milliseconds=100),q.bids,q.asks)
        depth=ReceiptAwareDepth();p=depth.plan(native,"buy",D(".0023"),native.receipt,I);depth.commit(p)
        x=depth.plan(q,"buy",D(".0002"),q.receipt,I);self.assertGreater(x[2],D(".0002")*q.asks[0][0])
        depth.commit(x)
        fresh=Quote(q.venue,q.symbol,q.product,"native:new",q.receipt+timedelta(seconds=1),
                    q.receipt+timedelta(seconds=1,milliseconds=100),q.bids,q.asks)
        y=depth.plan(fresh,"buy",D(".0002"),fresh.receipt,I);self.assertEqual(y[2],D(".0002")*q.asks[0][0])
    def test_pair_two_second_receipt_boundary(self):
        q=self.q
        other=Quote("bithumb",q.symbol,"spot","synthetic",q.receipt+timedelta(seconds=1),
                    q.receipt+timedelta(seconds=2),q.bids,q.asks)
        sync_pair(q,other,other.receipt,I)
        bad=replace(other,receipt=other.receipt+timedelta(microseconds=1))
        with self.assertRaises(Blocked):sync_pair(q,bad,bad.receipt,I)
    def test_entrypoint_reproduces_screen_result(self):
        raw=subprocess.check_output([sys.executable,str(R.parent/"round_entrypoint.py"),"paper-web-screen-check",str(R),"--probe-intent",I.isoformat()],text=True)
        self.assertEqual(json.loads(raw),json.loads((R/"result.json").read_text()))
if __name__=="__main__":unittest.main()
