import subprocess,tempfile,json,unittest
from pathlib import Path
from datetime import timedelta
from preflight import Blocked
from readiness_v2 import RoundWindow,canonical
from dot_spot_runtime import CapturedSpot
from dot_slot_scheduler import REHEARSAL
from dot_fx_1251 import POLICY
from dot_remote_checkpoint import Publisher,restore
from test_dot_slot_scheduler import T

BR="aurora-paper-runtime-state-test"
def git(cwd,*args):
    return subprocess.check_output(["git","-C",str(cwd),*args],stderr=subprocess.STDOUT,text=True).strip()
class RemoteTest(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.tmp=Path(t.name);self.bare=self.tmp/"remote.git";self.co=self.tmp/"local";self.co.mkdir()
        git(self.tmp,"init","--bare",str(self.bare));git(self.co,"init","-b",BR)
        git(self.co,"config","user.name","Fixture");git(self.co,"config","user.email","test@example.invalid")
        git(self.co,"remote","add","origin",str(self.bare))
        self.parent=self.tmp/"state";self.parent.mkdir();self.w=RoundWindow(1,T,T+timedelta(hours=1),REHEARSAL)
        (self.parent/"window.json").write_text(canonical(dict(number=1,starts=T,ends=self.w.ends,approval_ref=REHEARSAL)))
        self.r=CapturedSpot(self.parent/"aurora-shadow-r1",self.w)
        self.p=Publisher(self.co,BR,self.parent,self.r)
    def open(self):
        self.r.snapshot("start","start",T,T+timedelta(seconds=1),signal=T-timedelta(microseconds=1),books=[],fx=None,valuation_policy=POLICY)
    def clone(self):
        d=self.tmp/"fresh";git(self.tmp,"clone","-b",BR,str(self.bare),str(d));return d
    def test_remote_verified_fresh_restore(self):
        self.open();o=self.p.checkpoint();self.assertTrue(o["changed"])
        c=self.clone();m=restore(c,BR,self.tmp/"restored");self.assertEqual(m["journal_head"],self.r.replay()[1])
        self.assertFalse(self.p.checkpoint()["changed"])
    def test_failed_push_preserves_local_commit_and_retries(self):
        self.open();hook=self.bare/"hooks/pre-receive";hook.write_text("#!/bin/sh\nexit 1\n");hook.chmod(0o755)
        with self.assertRaises(Blocked):self.p.checkpoint()
        self.assertTrue((self.co/"checkpoint_manifest.json").exists())
        with self.assertRaises(Blocked):Publisher(self.co,BR,self.parent,self.r)
        hook.unlink();out=self.p.checkpoint();self.assertIsNotNone(out["commit"])
        self.assertEqual(restore(self.clone(),BR,self.tmp/"restored")["journal_head"],self.r.replay()[1])
    def test_remote_change_block(self):
        self.open();self.p.checkpoint();other=self.clone()
        git(other,"config","user.name","Fixture");git(other,"config","user.email","fixture@example.invalid")
        (other/"unrecognized").write_text("x");git(other,"add","unrecognized");git(other,"commit","-m","unexpected");git(other,"push","origin","HEAD")
        with self.assertRaises(Blocked):self.p.checkpoint()
    def test_tampered_local_checkout_blocks_restore(self):
        self.open();self.p.checkpoint();other=self.clone()
        (other/"checkpoint"/"window.json").write_text("{}")
        with self.assertRaises(Blocked):restore(other,BR,self.tmp/"restored")
if __name__=="__main__":unittest.main()
