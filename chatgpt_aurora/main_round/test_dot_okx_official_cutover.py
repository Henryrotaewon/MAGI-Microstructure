"""Isolated local Git/fixture tests; no remote production changes."""
import json,shutil,unittest
from pathlib import Path
from hashlib import sha256
from datetime import timedelta
import test_dot_portfolio_migration as migration_test
import test_host_okx_midround_gate as gate_test
from dot_okx_official_cutover import verify_predecessor,verify_old_disabled,OfficialPortfolioRelay,resume
from dot_remote_checkpoint import run,githead
from dot_cutover_handoff import make_handoff
from dot_okx_exception_portfolio import copy_okx_prefix,OKXPortfolio
from dot_portfolio_checkpoint import pack
from host_okx_midround_gate import CutoverGate
from dot_fx_1251 import POLICY
from preflight import Blocked
class OfficialCutoverTests(unittest.TestCase):
    def setUp(self):
        self.f=migration_test.MigrationTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.base=self.f.base;self.w=self.f.w
        self.g=gate_test.MidroundGateTests();self.g.setUp()
        self.eff=self.g.t;self.at=self.eff+timedelta(seconds=5)
        for i,(kind,slot) in enumerate(self.f.old.due(self.eff)[1:]):
            uid="test-hour-"+str(i)
            _,h=self.f.old.snapshot(uid,kind,slot,slot+timedelta(milliseconds=1),signal=slot-timedelta(microseconds=1),books=[],fx=None,valuation_policy=POLICY)
            q=self.f.fx(self.f.old.archive,slot,slot+timedelta(seconds=1))
            _,h=self.f.old.poll_valuation_fx("fx-"+uid,uid,q,slot+timedelta(seconds=2))
        self.f.head=h
        self.src=self.base/"old-checkout";self.src.mkdir();self.target=self.base/"target-checkout"
        self.bare=self.base/"bare";self.bare.mkdir();run(self.bare,"init","--bare")
        run(self.src,"init","-b","aurora-paper-runtime-state-round1");self.gitconfig(self.src)
        root=self.src/"checkpoint";root.mkdir()
        shutil.copytree(self.f.old.journal.path.parent,root/"aurora-paper-r1",ignore=shutil.ignore_patterns("*.lock"))
        files={str(p.relative_to(root)):sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}
        (self.src/"checkpoint_manifest.json").write_text(json.dumps(dict(files=files,journal_head=self.f.head)))
        run(self.src,"add",".");run(self.src,"commit","-m","old fixture");self.sha=githead(self.src)
        self.gate=CutoverGate(gate_test.C,self.g.a)
        run(self.src,"remote","add","origin",str(self.bare));run(self.src,"push","-u","origin","HEAD")
        self.job=dict(databaseId=100,status="completed",conclusion="success",updatedAt=self.at.isoformat())
        self.handoff=make_handoff(self.src,self.w,self.gate,self.at,old_run=self.job,active_runs=[])
    def gitconfig(self,p):
        run(p,"config","user.name","test");run(p,"config","user.email","fixture@example.test")
    def verify(self,active=False):
        return verify_predecessor(self.src,self.w,self.gate,self.at,handoff=self.handoff,remote_commit=self.sha,old_writer_active=active)
    def test_predecessor_verify_and_immutable_bytes(self):
        src,head=self.verify();self.assertEqual(head,self.f.head)
        self.assertEqual((src/self.f.old.journal.path.name).read_bytes(),self.f.old.journal.path.read_bytes())
        with self.assertRaises(Blocked):self.verify(True)
        with self.assertRaises(Blocked):make_handoff(self.src,self.w,self.gate,self.at,old_run=self.job|dict(status="in_progress"),active_runs=[])
        with self.assertRaises(Blocked):make_handoff(self.src,self.w,self.gate,self.at,old_run=self.job,active_runs=[{"status":"queued"}])
        (src/"window.json").write_text("tampered")
        with self.assertRaisesRegex(Blocked,"manifest mismatch"):self.verify()
    def test_old_scope_and_active_runs(self):
        p=self.base/"old.json";a=dict(approved=True,mode="PAPER_ONLY",scope=["upbit_krw_spot"],rounds=[2,3]);p.write_text(json.dumps(a))
        self.assertTrue(verify_old_disabled(p,1,active_runs=[]))
        with self.assertRaises(Blocked):verify_old_disabled(p,1,active_runs=[{"status":"queued"}])
        p.write_text(json.dumps(a|dict(rounds=[1,2,3])))
        with self.assertRaises(Blocked):verify_old_disabled(p,1,active_runs=[])
    def test_failed_handoff_old_prefix_can_resume_without_reseed(self):
        from dot_spot_runtime import CapturedSpot
        from dot_remote_checkpoint import remotehead
        with self.assertRaises(Blocked):make_handoff(self.src,self.w,self.gate,self.at,old_run=self.job|dict(conclusion="failure"),active_runs=[])
        self.assertIsNone(remotehead(self.src,self.gate.m["target_state_branch"]))
        oldsrc=self.src/"checkpoint"/"aurora-paper-r1";dest=self.base/"fallback"/"aurora-shadow-r1";dest.parent.mkdir()
        shutil.copytree(oldsrc,dest);r=CapturedSpot(dest,self.w)
        r.replay(self.f.head)
        slot=self.eff+timedelta(hours=1)
        _,h=r.snapshot("fallback-next-hour","hourly",slot,slot+timedelta(milliseconds=1),signal=slot-timedelta(microseconds=1),books=[],fx=None,valuation_policy=POLICY)
        ref=self.f.fx(r.archive,slot,slot+timedelta(seconds=1));_,h=r.poll_valuation_fx("fallback-fx","fallback-next-hour",ref,slot+timedelta(seconds=2))
        state,actual=r.replay(h)
        self.assertEqual(actual,h)
        self.assertEqual(state["balances"],[["upbit","KRW","5000000"]])
        self.assertTrue(r.journal.path.read_bytes().startswith((oldsrc/r.journal.path.name).read_bytes()))
        self.assertEqual(githead(self.src),self.sha)
    def test_actual_git_defer_marker_preserves_old_and_blocks_new_date(self):
        from dot_cutover_fallback import write_deference,CONTROL,verified_old_prefix
        from dot_cutover_routing import deferred_matches
        from dot_remote_checkpoint import remotehead
        before=(self.src/"checkpoint"/"aurora-paper-r1"/self.f.old.journal.path.name).read_bytes()
        at=self.eff+timedelta(minutes=9)
        with self.assertRaises(Blocked):write_deference(self.src,self.w,self.gate.m,at,active=[4],unsafe_old=False)
        with self.assertRaises(Blocked):write_deference(self.src,self.w,self.gate.m,at,active=[],unsafe_old=True)
        rec=write_deference(self.src,self.w,self.gate.m,at,active=[],unsafe_old=False)
        self.assertTrue(deferred_matches(rec,self.gate.m))
        self.assertEqual((self.src/"checkpoint"/"aurora-paper-r1"/self.f.old.journal.path.name).read_bytes(),before)
        new,h=verified_old_prefix(self.src,self.w,self.gate.m["source_state_branch"])
        self.assertEqual(h,self.f.head)
        self.assertEqual(githead(self.src),new)
        self.assertNotEqual(new,self.sha)
        self.assertIsNone(remotehead(self.src,self.gate.m["target_state_branch"]))
        self.assertEqual(write_deference(self.src,self.w,self.gate.m,at,active=[],unsafe_old=False),rec)
        self.assertEqual(githead(self.src),new)
        run(self.src,"push","origin","HEAD:refs/heads/"+self.gate.m["target_state_branch"])
        with self.assertRaises(Blocked):write_deference(self.src,self.w,self.gate.m,at,active=[],unsafe_old=False)
    def test_relay_restart_and_source_changed(self):
        src,head=self.verify()
        root=self.base/"aurora-portfolio-shadow-r1";copy_okx_prefix(src,root,self.w,head);r=OKXPortfolio(root,self.w)
        _,h=r.submit("attach","portfolio_attach",dict(source_head=head,mode="PAPER_CANDIDATE_ONLY"),self.at,expected=head)
        self.target.mkdir();branch=self.gate.m["target_state_branch"];run(self.target,"init","-b",branch);self.gitconfig(self.target)
        run(self.target,"remote","add","origin",str(self.bare))
        pack(r,self.target/"portfolio-checkpoint-shadow-state",h);run(self.target,"add",".");run(self.target,"commit","-m","seed fixture");run(self.target,"push","-u","origin","HEAD")
        later=self.at+timedelta(seconds=1)
        relay=OfficialPortfolioRelay(self.target,r,self.gate,handoff=self.handoff,old_writer_active=False,source_remote_commit=self.sha,source_head=head,clock=lambda:later)
        self.assertTrue(relay.entry_allowed())
        root2=self.base/"restored"/root.name
        r2,relay2=resume(root2,self.target,self.w,self.gate,handoff=self.handoff,old_writer_active=False,source_remote_commit=self.sha,source_head=head,clock=lambda:later)
        self.assertEqual(r2.replay(),r.replay());self.assertEqual(r2.j.path.read_bytes(),r.j.path.read_bytes())
        self.assertEqual(r2.replay()["state"]["spot"]["balances"],[["upbit","KRW","5000000"]])
        (self.src/"changed.txt").write_text("old writer changed");run(self.src,"add",".");run(self.src,"commit","-m","change old");run(self.src,"push")
        self.assertFalse(relay2.entry_allowed())
        with self.assertRaisesRegex(Blocked,"old spot branch changed"):relay2.publish()
if __name__=="__main__":unittest.main()
