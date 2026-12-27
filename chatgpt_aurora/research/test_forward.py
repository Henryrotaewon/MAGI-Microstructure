import unittest
from unittest.mock import patch
from forward import Research, valid, signal, fill, MIN_START, STOP, replay
import tempfile, json

def obs(t=MIN_START+120,price=100):
    end=int(t//60)*60-60
    return dict(t=t,book_t=t-1,mark_t=t-1,next_funding=MIN_START+10000,mark=price,
                bids=[[price-.01,1000]],asks=[[price+.01,1000]],
                closes=[[end-(59-i)*60,100.] for i in range(60)])
class Tests(unittest.TestCase):
    def test_signal_long_short(self):
        for side in (1,-1):
            o=obs()
            for i,r in enumerate(o["closes"]): r[1]=100+side*.05*i
            self.assertEqual(signal(o,"trend"),side)
    def test_reversion(self):
        for side in (1,-1):
            o=obs()
            o["closes"][-3][1]=100-side*1.1
            o["closes"][-2][1]=100-side*1.2
            o["closes"][-1][1]=100-side*.7
            self.assertEqual(signal(o,"revert"),side)
    def test_both_sides_profit_and_cost(self):
        for side in (1,-1):
            r=Research("trend",1000)
            with patch("forward.signal",return_value=side): r.step(obs())
            p=r.pos; self.assertIsNotNone(p)
            self.assertLessEqual(p.qty*p.price,250)
            self.assertLess(r.nav,1000)
            r.step(obs(MIN_START+180,100+side*3))
            self.assertEqual(len(r.trades),1); self.assertGreater(r.nav,1000)
            self.assertAlmostEqual(r.nav-1000,sum(r.trades))
            self.assertFalse(r.report()["eligible"])
    def test_loss(self):
        r=Research("trend",1000)
        with patch("forward.signal",return_value=-1): r.step(obs())
        r.step(obs(MIN_START+180,103))
        self.assertLess(r.nav,1000)
        self.assertAlmostEqual(r.nav-1000,sum(r.trades))
    def test_funding_avoidance(self):
        r=Research("trend",1000); o=obs(); o["next_funding"]=o["t"]+600
        with patch("forward.signal",return_value=1): r.step(o)
        self.assertIsNone(r.pos)
    def test_funding_schedule_failure(self):
        r=Research("trend",1000)
        with patch("forward.signal",return_value=1): r.step(obs())
        o=obs(MIN_START+180); o["next_funding"]+=1; r.step(o)
        self.assertIn("funding",r.invalid)
    def test_stale_gap_depth(self):
        o=obs(); o["book_t"]-=20; self.assertFalse(valid(o))
        r=Research("trend",1000); r.step(obs()); r.step(obs(MIN_START+300))
        self.assertIn("gap",r.invalid)
        o=obs(); o["bids"]=[[99.99,.01]]; self.assertIsNone(fill(o,-1,1))
    def test_duplicate_candle(self):
        r=Research("trend",1000)
        with patch("forward.signal",return_value=0) as s:
            r.step(obs()); r.step(obs(MIN_START+150))
            self.assertEqual(s.call_count,1)
    def test_replay_independence(self):
        with tempfile.NamedTemporaryFile(mode="w") as f:
            f.write(json.dumps(obs())+"\n");f.flush()
            a,b=replay(f.name,1000)
            self.assertEqual(a["nav"],1000); self.assertEqual(b["nav"],1000)
            self.assertFalse(a["eligible"]); self.assertFalse(b["eligible"])
if __name__=="__main__": unittest.main()
