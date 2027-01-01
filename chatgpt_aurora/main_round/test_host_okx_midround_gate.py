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
            code_commit=C,independent_audit_commit="d"*40,scheduled_handoff_rehearsal_run_id=456,
            hosted_e2e_run_id=123,runtime_verified=True,host_approval_ref="https://example.test/fixture",
            product_reported_at=(self.t-timedelta(hours=16)).isoformat(),approved_at=(self.t-timedelta(hours=15)).isoformat(),effective_at=self.t.isoformat(),
            source_state_branch="aurora-paper-runtime-state-round1",target_state_branch="aurora-paper-runtime-portfolio-state-round1",
            old_routing_guard_sha256="e"*64,preserve_seed_krw="5000000",engine="okx_exception")
        self.h=dict(mode="PAPER_HANDOFF",round=1,effective_at=self.t.isoformat(),source_state_branch=self.a["source_state_branch"],target_state_branch=self.a["target_state_branch"],
            code_commit=C,source_checkpoint_commit=S,source_journal_head=H,old_writer_quiesced=True,old_run_id=123,old_run_conclusion="success",
            effective_slot_final=True,pending_fx_count=0,published_at=self.t.isoformat())
        self.ev=dict(handoff=self.h,source_remote_commit=S,source_head=H,old_writer_active=False)
    def test_valid_fixture_only(self):self.assertTrue(CutoverGate(C,self.a).validate(self.w,self.t,**self.ev))
    def test_no_strategy_pass_needed_when_other_approval_complete(self):
        self.assertTrue(CutoverGate(C,self.a).validate(self.w,self.t,**self.ev))
        self.assertTrue(CutoverGate(C,self.a|dict(strategy_passed=False,strategy_evidence_sha256=None)).validate(self.w,self.t,**self.ev))
    def test_remaining_approval_conditions_block(self):
        changes=[dict(scope=["upbit_krw_spot"]),dict(runtime_verified=False),dict(code_commit="d"*40),dict(approved=False),
                 dict(independent_audit_commit=None),dict(hosted_e2e_run_id=0),dict(scheduled_handoff_rehearsal_run_id=0),dict(host_approval_ref=None),
                 dict(preserve_seed_krw="10000000"),dict(v4_fixture_sha256=None),dict(target_state_branch="aurora-paper-runtime-state-round1")]
        for change in changes:
            with self.subTest(change=change),self.assertRaises(Blocked):CutoverGate(C,self.a|change).validate(self.w,self.t,**self.ev)
    def test_handoff_conditions_block(self):
        for change in (dict(old_writer_quiesced=False),dict(source_journal_head="f"*64),dict(source_checkpoint_commit="f"*40),dict(effective_slot_final=False),
                       dict(pending_fx_count=1),dict(old_run_conclusion="failure"),dict(old_run_id=0)):
            with self.subTest(change=change),self.assertRaises(Blocked):CutoverGate(C,self.a).validate(self.w,self.t,**(self.ev|dict(handoff=self.h|change)))
        with self.assertRaises(Blocked):CutoverGate(C,self.a).validate(self.w,self.t,**(self.ev|dict(old_writer_active=True)))
    def test_approval_before_final_handoff(self):
        g=CutoverGate(C,self.a)
        self.assertTrue(g.validate_approval(self.w,self.t-timedelta(hours=3)))
        self.assertNotIn("source_checkpoint_commit",self.a)
        with self.assertRaises(Blocked):g.validate(self.w,self.t-timedelta(minutes=1),**self.ev)
    def test_no_manifest_no_activation(self):
        with TemporaryDirectory() as d:
            with self.assertRaisesRegex(Blocked,"manifest absent"):load_cutover(Path(d)/"approval.json",C,self.w,self.t,**self.ev)
if __name__=="__main__":unittest.main()
