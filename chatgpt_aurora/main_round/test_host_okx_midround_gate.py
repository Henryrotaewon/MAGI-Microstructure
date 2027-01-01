import unittest
from datetime import timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from readiness_v2 import schedule
from preflight import Blocked
from host_okx_midround_gate import CutoverGate,load_cutover,SCOPE,FINAL_RULES,V4_SHA
C="a"*40;S="b"*40;H="c"*64
class MidroundGateTests(unittest.TestCase):
    def setUp(self):
        self.w=schedule()[0];self.t=self.w.starts+timedelta(days=1)
        self.a=dict(approved=True,mode="PAPER_ONLY",scope=SCOPE,round=1,rules_url=FINAL_RULES,v4_fixture_sha256=V4_SHA,
            code_commit=C,independent_audit_commit="d"*40,strategy_passed=True,strategy_evidence_sha256="e"*64,
            hosted_e2e_run_id=123,runtime_verified=True,host_approval_ref="https://example.test/fixture",
            product_reported_at=(self.t-timedelta(hours=16)).isoformat(),approved_at=(self.t-timedelta(hours=15)).isoformat(),effective_at=self.t.isoformat(),
            source_state_branch="aurora-paper-runtime-state-round1",target_state_branch="aurora-paper-runtime-portfolio-state-round1",
            source_checkpoint_commit=S,source_journal_head=H,old_writer_quiesced=True,preserve_seed_krw="5000000",engine="okx_exception")
        self.ev=dict(source_remote_commit=S,source_head=H,old_writer_active=False)
    def test_valid_fixture_only(self):self.assertTrue(CutoverGate(C,self.a).validate(self.w,self.t,**self.ev))
    def test_legacy_scope_and_unproven_strategy_blocked(self):
        for change in (dict(scope=["upbit_krw_spot"]),dict(strategy_passed=False),dict(runtime_verified=False),dict(code_commit="d"*40)):
            with self.assertRaises(Blocked):CutoverGate(C,self.a|change).validate(self.w,self.t,**self.ev)
    def test_activation_date_and_concurrent_writer(self):
        for change in (dict(effective_at=(self.t-timedelta(hours=1)).isoformat()),dict(effective_at=(self.t+timedelta(days=1)).isoformat()),dict(old_writer_quiesced=False),dict(source_journal_head="f"*64)):
            with self.assertRaises(Blocked):CutoverGate(C,self.a|change).validate(self.w,self.t,**self.ev)
        with self.assertRaises(Blocked):CutoverGate(C,self.a).validate(self.w,self.t,**(self.ev|dict(old_writer_active=True)))
    def test_no_manifest_no_activation(self):
        with TemporaryDirectory() as d:
            with self.assertRaisesRegex(Blocked,"manifest absent"):load_cutover(Path(d)/"approval.json",C,self.w,self.t,**self.ev)
if __name__=="__main__":unittest.main()
