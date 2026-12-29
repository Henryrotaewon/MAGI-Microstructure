import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from datetime import timedelta
from preflight import D,Blocked
from test_durable_spot import T,W,q,at,signal
from host_round_policy import HostTransferBook,audit_required,HOST_TRANSFER_DURATION

class HostPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.path=Path(self.tmp.name)/"aurora-candidate-r1.jsonl"
        self.b=HostTransferBook(self.path,W)
        book=q()
        self.b.spot("buy",book,"buy",D(2),at(book),signal(book))
        self.depart=T+timedelta(seconds=3)
        # Explicit synthetic references, not real corridor evidence.
        self.e=dict(src="upbit",dest="bithumb",asset="BTC",network="synthetic",
            withdrawal_enabled=True,deposit_enabled=True,withdrawal_ref="synthetic source",
            deposit_ref="synthetic dest",fee_ref="synthetic fee",checked_at=self.depart.isoformat(),
            fee_asset="BTC",fee_qty=".01")
    def tearDown(self): self.tmp.cleanup()
    def move(self,e=None,arrival=None,fee=".01"):
        if arrival is None:
            return self.b.transfer_confirmed("lock","t1","upbit","bithumb","BTC","2",fee,
                self.depart,network="synthetic",evidence=e or self.e)
        return self.b.transfer("lock","t1","upbit","bithumb","BTC","2",fee,self.depart,arrival,
                network="synthetic",evidence=e or self.e,enabled=True)
    def test_15_minute_lock_restart_and_fee(self):
        out,head=self.move()
        self.assertEqual(out["pending"][0]["amount"],"1.99")
        b=HostTransferBook(self.path,W)
        self.assertEqual(b.replay(head),(out,head))
        arrival=self.depart+HOST_TRANSFER_DURATION
        with self.assertRaises(Blocked): b.arrive("arrive","t1",arrival-timedelta(microseconds=1),evidence="synthetic")
        self.assertEqual(b.replay(head),(out,head))
        out,head=b.arrive("arrive","t1",arrival,evidence="synthetic scheduled completion")
        self.assertEqual(out["pending"],[])
        self.assertIn(["bithumb","BTC","1.99"],out["balances"])
        self.assertEqual(HostTransferBook(self.path,W).replay(head),(out,head))
    def test_10_or_30_minute_rejected(self):
        prior=self.b.replay()
        for minutes in (10,30):
            with self.assertRaises(Blocked): self.move(arrival=self.depart+timedelta(minutes=minutes))
        self.assertEqual(self.b.replay(),prior)
    def test_unconnected_or_unverified_fee_rejected(self):
        prior=self.b.replay()
        for change in (dict(deposit_enabled=False),dict(fee_ref=""),dict(network="other"),
                       dict(checked_at=(self.depart+timedelta(seconds=1)).isoformat()),dict(fee_qty="0")):
            with self.assertRaises(Blocked): self.move(e={**self.e,**change})
        self.assertEqual(self.b.replay(),prior)
    def test_audit_threshold(self):
        self.assertFalse(audit_required("2","17"))
        self.assertTrue(audit_required("2","17.000001"))
        self.assertTrue(audit_required("2","-13.000001"))
        self.assertFalse(audit_required("2","-13"))
        self.assertTrue(audit_required("2","2",goal_reached=True))
        self.assertTrue(audit_required(None,None,round_end=True))
        with self.assertRaises(Blocked):audit_required("2",None)

if __name__=="__main__": unittest.main()
