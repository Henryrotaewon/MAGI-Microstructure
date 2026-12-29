from pathlib import Path
from tempfile import TemporaryDirectory
import copy,json,unittest
from preflight import Blocked
from run_common_fixture_draft import run

class TestCommonDraft(unittest.TestCase):
    def setUp(self):
        self.path=Path(__file__).with_name("common_fixture_draft.json")
        self.data=json.loads(self.path.read_text())
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.changed=Path(self.tmp.name)/"fixture.json"
    def write(self):
        self.changed.write_text(json.dumps(self.data));return self.changed
    def test_portable_draft_all(self):
        r=run(self.path);self.assertEqual(r["draft_passed"],10)
        self.assertFalse(r["official_fixture_pass"]);self.assertFalse(r["score_eligible"])
    def test_wrong_expected_fails(self):
        self.data["spot_cases"][0]["expected_balances"]["upbit/KRW"]="4998802"
        with self.assertRaises(AssertionError):run(self.write())
    def test_rejected_action_mutation_detected(self):
        self.data["spot_cases"][0]["actions"][0]["side"]="buy"
        # Supply expected gross/cost to ensure it fails for wrong acceptance.
        self.data["spot_cases"][0]["actions"][0].update(gross="100000",cost="100")
        with self.assertRaisesRegex(AssertionError,"expected rejection"):run(self.write())
    def test_no_self_certifying_official(self):
        self.data["status"]="OFFICIAL"
        with self.assertRaises(Blocked):run(self.write())
    def test_tolerance_cannot_expand(self):
        self.data["final_krw_tolerance"]="100"
        with self.assertRaises(Blocked):run(self.write())
    def test_unconfirmed_liquidation_rejected(self):
        self.data["derivative_cases"][-1]["settlement_confirmed"]=False
        with self.assertRaises(Blocked):run(self.write())
    def test_funding_not_double_deducted(self):
        self.data["derivative_cases"][-1]["expected_cash_krw"]="4872500"
        with self.assertRaises(AssertionError):run(self.write())
if __name__=="__main__":unittest.main()
