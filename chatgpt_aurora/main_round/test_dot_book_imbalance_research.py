import unittest,json
from pathlib import Path
from types import SimpleNamespace
from decimal import Decimal as D
from dot_book_imbalance_research import pressure,initial,hashobj,ts
from dot_public_capture import Archive
from preflight import Blocked
from readiness_v2 import canonical
class BookPressure(unittest.TestCase):
    def test_value_pressure(self):
        q=SimpleNamespace(bids=[(D(100-i),D(2)) for i in range(5)],
                          asks=[(D(101+i),D(1)) for i in range(5)])
        p,s=pressure(q);self.assertEqual(p,D(980)/D(1495));self.assertEqual(s,D(1)/D("100.5"))
        q.bids=q.bids[:4]
        with self.assertRaises(Blocked):pressure(q)
    def test_real_initial_replay(self):
        root=Path("imbalance_sample_20261230_0758")
        if not root.exists():self.skipTest("independent sample archive not restored")
        row=json.loads((root/"initial.json").read_text());b=row["body"]
        self.assertEqual(row["hash"],hashobj(b))
        if "selected_long" not in b:self.skipTest("blocked first sample")
        actual=initial(Archive(root/"books"),ts(b["pre"]),b["feature_ref"],ts(b["signal"]),b["entry_ref"])
        self.assertEqual(b,json.loads(canonical(actual)))
if __name__=="__main__":unittest.main()
