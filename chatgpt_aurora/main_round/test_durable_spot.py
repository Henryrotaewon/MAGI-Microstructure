from datetime import datetime,timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
import json
import unittest
from preflight import D, KST, Blocked, SEED_KRW, Quote
from readiness_v2 import RoundWindow, RULES_URL, MinuteFX, canonical, hash_row
from durable_spot import DurableSpotBook

T=datetime(2027,1,4,9,tzinfo=KST)
W=RoundWindow(1,T,T+timedelta(hours=2),RULES_URL)

def q(*,venue="upbit",asset="BTC",seq="1",shift=0,bid="99",ask="100",depth="100"):
    t=T+timedelta(seconds=shift)
    return Quote(venue,asset+"/KRW","spot",seq,t,t+timedelta(seconds=1),
                 ((D(bid),D(depth)),),((D(ask),D(depth)),))
def at(q): return q.receipt+timedelta(seconds=1)
def signal(q): return q.venue_at-timedelta(seconds=1)
def fx(t):
    bound=t.replace(second=0,microsecond=0)
    return MinuteFX("upbit",D("1400"),bound-timedelta(minutes=1),bound,"fixture preceding candle")

class TestDurable(unittest.TestCase):
    def setUp(self):
        self.dir=TemporaryDirectory()
        self.path=Path(self.dir.name)/"aurora-candidate-r1.jsonl"
        self.b=DurableSpotBook(self.path,W)
    def tearDown(self): self.dir.cleanup()
    def fill(self,id,book,side="buy",qty="1",b=None):
        return (b or self.b).spot(id,book,side,D(qty),at(book),signal(book))

    def test_restart_replays_trade_and_fixed_fee(self):
        out,head=self.fill("one",q(),qty="2")
        self.assertEqual(out["balances"],[["upbit","BTC","2"],["upbit","KRW","4999799.8000"]])
        b=DurableSpotBook(self.path,W)
        self.assertEqual(b.replay(head),(out,head))
        out2,_=self.fill("two",q(seq="2",shift=3),side="sell",qty="2",b=b)
        self.assertEqual(D(out2["balances"][1][2]),D("4999997.602"))

    def test_restart_preserves_depth(self):
        self.fill("one",q(),qty="6")
        b=DurableSpotBook(self.path,W)
        self.fill("two",q(),qty="4",b=b)
        previous=b.replay()
        with self.assertRaises(Blocked): self.fill("three",q(),b=b)
        self.assertEqual(b.replay(),previous)
        self.fill("three",q(seq="2",shift=3),qty="10",b=b)

    def test_duplicate_command_no_append(self):
        self.fill("one",q())
        prior=self.path.read_bytes()
        with self.assertRaises(Blocked): self.fill("one",q(seq="2",shift=3))
        self.assertEqual(self.path.read_bytes(),prior)

    def test_restart_transfer_lock_and_arrival(self):
        self.fill("buy",q(),qty="2")
        departure=T+timedelta(seconds=3); arrival=departure+timedelta(minutes=30)
        self.b.transfer("lock","t1","upbit","bithumb","BTC","2",".01",departure,arrival,
                        network="fixture network",evidence="fixture cost",enabled=True)
        b=DurableSpotBook(self.path,W)
        prior=b.replay()
        with self.assertRaises(Blocked): b.arrive("arrive","t1",departure,evidence="fixture")
        self.assertEqual(b.replay(),prior)
        b.arrive("arrive","t1",arrival,evidence="fixture confirmation")
        out,_=DurableSpotBook(self.path,W).replay()
        self.assertIn(["bithumb","BTC","1.99"],out["balances"])
        self.assertEqual(out["pending"],[])

    def test_genesis_cannot_reset(self):
        with self.assertRaises(Blocked): DurableSpotBook(self.path,W,{"bithumb":SEED_KRW})
        new=Path(self.dir.name)/"other";new.mkdir()
        with self.assertRaises(Blocked): DurableSpotBook(new/self.path.name,W,{"upbit":SEED_KRW,"bithumb":SEED_KRW})
        b=DurableSpotBook(new/self.path.name,W,{"upbit":D(2500000),"bithumb":D(2500000)})
        self.assertEqual(len(b.replay()[0]["balances"]),2)
        out,_=self.fill("buy",q(venue="bithumb"),b=b)
        self.assertEqual(D(out["balances"][1][2]),D("2499899.7"))

    def test_forged_output_rehashed_still_detected_by_replay(self):
        self.fill("one",q())
        rows=[json.loads(x) for x in self.path.read_text().splitlines()]
        rows[-1]["body"]["payload"]["output"]["balances"][0][2]="999"
        rows[-1]["hash"]=hash_row(rows[-1]["body"])
        self.path.write_text("".join(canonical(r)+"\n" for r in rows))
        with self.assertRaisesRegex(Blocked,"replay discrepancy"): DurableSpotBook(self.path,W)

    def test_nav_replay_and_missing_fill_detection(self):
        self.b.snapshot("start","start",T,[],fx(T))
        book=q()
        self.fill("one",book)
        with self.assertRaises(Blocked): self.b.mdd()
        nav,head=self.b.snapshot("pf","post_fill",at(book),[book],fx(at(book)))
        self.assertEqual(D(nav["nav_krw"]),D("4999998.801"))
        b=DurableSpotBook(self.path,W)
        self.assertEqual(b.replay()[1],head)
        self.assertGreater(b.mdd()[1],0)

    def test_nav_no_quote_or_insufficient_depth(self):
        book=q()
        self.fill("one",book,qty="10")
        previous=self.b.replay()
        with self.assertRaises(Blocked): self.b.snapshot("pf","post_fill",at(book),[],fx(at(book)))
        with self.assertRaises(Blocked): self.b.snapshot("pf","post_fill",at(book),[q(seq="2",depth="10",shift=1)],fx(at(book)))
        self.assertEqual(self.b.replay(),previous)

    def test_end_and_hour_snapshots(self):
        self.b.snapshot("start","start",T,[],fx(T))
        h=T+timedelta(hours=1)
        self.b.snapshot("h","hourly",h,[],fx(h))
        self.b.snapshot("end","end",W.ends,[],fx(W.ends))
        self.assertEqual(self.b.mdd(complete=True)[1],0)
        with self.assertRaises(Blocked): self.fill("late",q(shift=7200))

    def test_unverified_product_denied(self):
        with self.assertRaises(Blocked): self.fill("foreign",q(venue="okx"))
        with self.assertRaises(Blocked): self.b.spot("sell",q(),"sell",D(1),at(q()),signal(q()))

if __name__=="__main__": unittest.main()
