import unittest,json
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime,timezone,timedelta
from base64 import b64encode
from hashlib import sha256
from preflight import D,Blocked
from readiness_v2 import canonical
from durable_spot import normalize
from dot_binance_funding_backfill import FundingTracker,read,url,milliseconds
T=datetime(2027,1,1,8,tzinfo=timezone.utc)
def fixture(root,start,end,rows,status=200):
    raw=json.dumps(rows).encode()
    d=normalize(dict(url=url(start,end),start=start,end=end,requested=end+timedelta(seconds=1),received=end+timedelta(seconds=2),
       status=status,raw=b64encode(raw).decode(),raw_sha256=sha256(raw).hexdigest(),error="" if status==200 else "fixture failure"))
    b=canonical(d).encode();h=sha256(b).hexdigest();Path(root,h+".json").write_bytes(b);return "sha256:"+h
class TestFundingRange(unittest.TestCase):
    def test_exact_settlement_history_and_tamper(self):
        with TemporaryDirectory() as root:
            a=T-timedelta(minutes=60);b=T+timedelta(minutes=60);row=dict(symbol="BTCUSDT",fundingTime=milliseconds(T+timedelta(milliseconds=1)),fundingRate=".0001",markPrice="50000")
            ref=fixture(root,a,b,[row]);s,e,r=read(root,ref,b+timedelta(seconds=3))
            self.assertEqual(r,[(T+timedelta(milliseconds=1),D(".0001"),D(50000))])
            Path(root,ref[7:]+".json").write_text("{}")
            with self.assertRaises(Blocked):read(root,ref,b+timedelta(seconds=3))
    def test_malformed_wrong_symbol_and_duplicate_rejected(self):
        with TemporaryDirectory() as root:
            a=T-timedelta(hours=1);b=T+timedelta(hours=1);row=dict(symbol="BTCUSDT",fundingTime=milliseconds(T),fundingRate=".0001",markPrice="50000")
            for rows in [[row,row],[dict(row,symbol="ETHUSDT")],[dict(row,markPrice="")]]:
                ref=fixture(root,a,b,rows)
                with self.assertRaises(Blocked):read(root,ref,b+timedelta(seconds=3))
    def test_failed_query_not_zero(self):
        with TemporaryDirectory() as root:
            a=T-timedelta(hours=1);b=T+timedelta(hours=1);ref=fixture(root,a,b,[],503)
            with self.assertRaises(Blocked):read(root,ref,b+timedelta(seconds=3))
    def test_missing_due_and_recovery_even_when_closed(self):
        q=FundingTracker();a=T-timedelta(hours=1);b=T+timedelta(hours=1);q.register(T,"mark-1",a)
        held=[(a,1,D(".002")),(T+timedelta(minutes=1),1,-D(".002"))]
        self.assertEqual(q.reconcile(a,b,[],held,set(),b),[]);self.assertEqual(q.pending(b),[T])
        t=T+timedelta(milliseconds=1);r=[(t,D(".0001"),D(50000))]
        self.assertEqual(q.reconcile(a,b,r,held,set(),b),r);self.assertEqual(q.pending(b),[])
        self.assertEqual(q.reconcile(a,b,r,held,{t},b),[])
    def test_new_expected_does_not_erase_old(self):
        q=FundingTracker();q.register(T,"old",T-timedelta(seconds=5));q.register(T+timedelta(hours=8),"new",T+timedelta(seconds=5))
        self.assertEqual(q.pending(T+timedelta(seconds=6)),[T]);self.assertEqual(len(q.state()["expected"]),2)
if __name__=="__main__":unittest.main()
