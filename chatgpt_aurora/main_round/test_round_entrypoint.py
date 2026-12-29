from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import json,unittest,subprocess,sys
from preflight import KST,Blocked
from readiness_v2 import schedule,canonical,RoundWindow
from dot_slot_scheduler import REHEARSAL,HostMDDShadowScheduler
from dot_spot_runtime import CapturedSpot
from round_entrypoint import official_preflight,verify_shadow,step_shadow,ROOT

class EntryTests(unittest.TestCase):
    def test_preflight_fixed_test_and_never_enables(self):
        w=schedule()[0]
        for at,clock in ((w.starts-timedelta(seconds=1),"before_start"),
                         (w.starts,"within_window"),(w.ends,"after_end")):
            out=official_preflight(at,1)
            self.assertEqual(out["clock"],clock)
            self.assertEqual(out["official_fixture"]["aurora_cases"],13)
            self.assertEqual(out["status"],"BLOCKED")
            self.assertFalse(out["score_eligible"])
    def test_shadow_same_journal_across_process(self):
        with TemporaryDirectory() as tmp:
            parent=Path(tmp);root=parent/"aurora-shadow-r1";meta=parent/"window.json"
            st=datetime(2026,12,30,2,tzinfo=KST)
            w=RoundWindow(1,st,st+timedelta(hours=1),REHEARSAL)
            meta.write_text(canonical(dict(number=1,starts=w.starts,ends=w.ends,approval_ref=REHEARSAL)))
            r=CapturedSpot(root,w)
            out,head=r.snapshot("start","start",st,st+timedelta(seconds=2),signal=st-timedelta(microseconds=1),books=[],fx=None)
            before=r.journal.path.read_bytes()
            cmd=[sys.executable,str(ROOT/"round_entrypoint.py"),"verify-shadow",str(root),"--window",str(meta),"--expected-head",head]
            v=json.loads(subprocess.check_output(cmd,text=True))
            self.assertEqual(v["head"],head);self.assertEqual(v["rows"],2)
            self.assertFalse(v["score_eligible"])
            self.assertEqual(v["rank_mdd"]["pending_count"],1)
            self.assertEqual(r.journal.path.read_bytes(),before)
            with self.assertRaises(Blocked):verify_shadow(root,meta,"0"*64)
            with self.assertRaises(Blocked):step_shadow(root,meta,"0"*64)
            self.assertEqual(r.journal.path.read_bytes(),before)
            # An official window cannot enter the shadow runner.
            w2=schedule()[0]
            meta.write_text(canonical(dict(number=1,starts=w2.starts,ends=w2.ends,approval_ref=w2.approval_ref)))
            with self.assertRaises(Blocked):verify_shadow(root,meta,head)
    def test_pinned_fixture_tamper_blocks_before_execution(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp);(p/"common_fixture_v3_lean_draft.json").write_text("{}")
            with self.assertRaises(Blocked):official_preflight(schedule()[0].starts,1,p)
if __name__=="__main__":unittest.main()
