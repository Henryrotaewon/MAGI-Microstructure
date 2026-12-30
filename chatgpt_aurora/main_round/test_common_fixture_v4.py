import json,unittest
from pathlib import Path
from hashlib import sha256
from tempfile import TemporaryDirectory
from run_common_fixture_v4 import run
from readiness_v2 import canonical,schedule
from round_entrypoint import official_preflight,V4_FIXTURE_HASH
ROOT=Path(__file__).parent
class V4Tests(unittest.TestCase):
    def test_previous_v3_commit_and_retained_cases_immutable(self):
        v3=ROOT/"common_fixture_v3_lean_draft.json";v4=json.loads((ROOT/"common_fixture_v4_lean.json").read_text())
        self.assertEqual(sha256(v3.read_bytes()).hexdigest(),v4["baseline"]["sha256"])
        d=json.loads(v3.read_text());old={x["id"]:x for k in ("spot_cases","derivative_cases","mdd_cases","fx_cases") for x in d[k]}
        for k in ("retained_spot_cases","retained_derivative_cases","retained_fx_cases"):
            for x in v4[k]:self.assertEqual(x,old[x["id"]])
        self.assertEqual(set(old)-set(v4["baseline"]["retained_ids"]),set(v4["baseline"]["replaced_ids"]))
    def test_full_and_delta_same_results(self):
        path=ROOT/"common_fixture_v4_lean.json";a=run(path);b=run(path,True)
        self.assertEqual((a["self_passed"],a["delta_passed"],b["self_passed"]),(15,5,5))
        self.assertEqual(a["results"][-5:],b["results"])
        self.assertEqual(json.loads(canonical(a)),json.loads((ROOT/"common_fixture_v4_lean_result.json").read_text()))
        self.assertEqual(json.loads(canonical(b)),json.loads((ROOT/"common_fixture_v4_lean_delta_result.json").read_text()))
    def test_preflight_pins_updated_check_without_activation(self):
        a=official_preflight(schedule()[0].starts,1)
        self.assertEqual(a["current_common_fixture"]["sha256"],V4_FIXTURE_HASH)
        self.assertEqual(a["current_common_fixture"]["delta_cases"],5);self.assertFalse(a["score_eligible"])
        self.assertEqual(a["official_fixture"]["aurora_cases"],13)
if __name__=="__main__":unittest.main()
