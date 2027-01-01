"""Expanded PAPER approval and separate observed handoff. Neither is self-made approval."""
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
import json,re
from preflight import require
from durable_spot import timestamp
from readiness_v2 import schedule
from host_runtime_gate import V4_SHA,FINAL_RULES
SCOPE=["upbit_krw_spot","binance_usdt_perp_okx_btcusdt"]
def sha(x):return isinstance(x,str) and bool(re.fullmatch("[0-9a-f]{40}",x))
def h256(x):return isinstance(x,str) and bool(re.fullmatch("[0-9a-f]{64}",x))
@dataclass(frozen=True)
class CutoverGate:
    candidate_commit:str
    m:dict
    def validate_approval(self,window,now):
        a=self.m
        require(window==schedule()[window.number-1],"wrong official window")
        require(a.get("approved") is True and a.get("mode")=="PAPER_ONLY" and a.get("scope")==SCOPE,"explicit expanded host approval required")
        require(a.get("round")==window.number and a.get("rules_url")==FINAL_RULES and a.get("v4_fixture_sha256")==V4_SHA,"wrong rule/fixture/round")
        require(sha(self.candidate_commit) and a.get("code_commit")==self.candidate_commit and sha(a.get("independent_audit_commit")),"unapproved code or independent review")
        require(type(a.get("hosted_e2e_run_id")) is int and a["hosted_e2e_run_id"]>0 and a.get("runtime_verified") is True,"unverified full hosted E2E")
        require(type(a.get("scheduled_handoff_rehearsal_run_id")) is int and a["scheduled_handoff_rehearsal_run_id"]>0,"unverified real-clock handoff")
        require(isinstance(a.get("host_approval_ref"),str) and a["host_approval_ref"].startswith("https://"),"host approval reference missing")
        reported=timestamp(a["product_reported_at"]);approved=timestamp(a["approved_at"]);effective=timestamp(a["effective_at"])
        earliest=(reported+timedelta(days=1)).replace(hour=9,minute=0,second=0,microsecond=0)
        require(approved<=effective and approved<=now and reported<=approved and effective>=earliest and effective.hour==9 and effective.minute==effective.second==effective.microsecond==0,
                "4-3 next-day 09:00 or later; no backdating")
        require(window.starts<effective<window.ends,"midround effective time outside window")
        require(a.get("source_state_branch")==f"aurora-paper-runtime-state-round{window.number}" and
                a.get("target_state_branch")==f"aurora-paper-runtime-portfolio-state-round{window.number}","source and target must be separate scoped branches")
        require(h256(a.get("old_routing_guard_sha256")),"reviewed old workflow routing guard required")
        require(a.get("preserve_seed_krw")=="5000000" and a.get("engine")=="okx_exception","no reseed or exchange change")
        if a.get("pilot") is not None:
            from dot_active_pilot_policy import validate_pilot
            validate_pilot(a["pilot"],now)
        return True
    def validate(self,window,now,*,handoff,source_remote_commit,source_head,old_writer_active):
        self.validate_approval(window,now)
        a=self.m;h=handoff;effective=timestamp(a["effective_at"])
        require(effective<=now,"economic runtime cannot begin before effective time")
        require(h.get("mode")=="PAPER_HANDOFF" and h.get("round")==window.number and timestamp(h["effective_at"])==effective,"wrong handoff clock or round")
        require(h.get("source_state_branch")==a["source_state_branch"] and h.get("target_state_branch")==a["target_state_branch"],"wrong handoff branches")
        require(sha(source_remote_commit) and h.get("source_checkpoint_commit")==source_remote_commit and h256(source_head) and h.get("source_journal_head")==source_head,"exact predecessor head required")
        require(old_writer_active is False and h.get("old_writer_quiesced") is True and h.get("old_run_conclusion")=="success" and type(h.get("old_run_id")) is int and h["old_run_id"]>0,"old spot writer active or unverified; no duplicate writers")
        require(h.get("effective_slot_final") is True and h.get("pending_fx_count")==0 and effective<=timestamp(h["published_at"])<=now,"old 09:00 assessment and final FX must precede handoff")
        require(h.get("code_commit")==self.candidate_commit,"handoff not bound to approved code")
        return True

def load_cutover(path,commit,window,now,**evidence):
    p=Path(path);require(p.is_file() and not p.is_symlink(),"host-approved cutover manifest absent")
    g=CutoverGate(commit,json.loads(p.read_text()));g.validate(window,now,**evidence);return g
