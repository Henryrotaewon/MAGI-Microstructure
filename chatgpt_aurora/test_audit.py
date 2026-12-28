import tempfile, unittest
from pathlib import Path
import engine as e
class AuditTests(unittest.TestCase):
    def test_read_only_and_drift(self):
        with tempfile.TemporaryDirectory() as d:
            old=e.FILE; state=e.STATE; e.FILE=Path(d)/"state.json"
            try:
                e.initialize(1400,100)
                self.assertTrue(e.audit(100,e.snapshot(100))["ok"])
                before=e.FILE.read_bytes()
                e.STATE["sleeves"]["upbit"]["cash"]-=50
                result=e.audit(100,e.snapshot(100))
                self.assertFalse(result["ok"])
                self.assertEqual(result["drift_krw"]["upbit"],-50)
                self.assertEqual(e.FILE.read_bytes(),before)
            finally:e.FILE=old;e.STATE=state
