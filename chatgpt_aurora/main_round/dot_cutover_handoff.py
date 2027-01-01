"""Observed predecessor handoff record. Never writes a host approval."""
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
import json,shutil
from datetime import timedelta
from preflight import require
from durable_spot import timestamp
from dot_spot_runtime import CapturedSpot
from dot_integrated_shadow import Strategy
from dot_remote_checkpoint import githead,remotehead
from readiness_v2 import canonical

def inspect_final(source,window,effective,expected_commit):
    source=Path(source);m=json.loads((source/"checkpoint_manifest.json").read_text());root=source/"checkpoint"
    require(githead(source)==expected_commit,"predecessor checkout not exact")
    actual={str(p.relative_to(root)):sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file() and not p.is_symlink()}
    require(actual==m["files"],"predecessor manifest mismatch")
    src=root/f"aurora-paper-r{window.number}"
    with TemporaryDirectory() as temp:
        old=Path(temp)/f"aurora-shadow-r{window.number}";shutil.copytree(src,old)
        prior=CapturedSpot(old,window)
        prior.replay(m["journal_head"]);Strategy(prior).verify_intents(m["journal_head"])
        with prior._locked():
            _,_,slots,pending,rows=prior._rebuild(m["journal_head"])
        require(not pending,"old evaluation FX not finalized")
        slot=[x["body"] for x in rows if x["body"]["payload"]["command"]=="snapshot" and
            x["body"]["payload"].get("output",{}).get("slot") and timestamp(x["body"]["payload"]["output"]["slot"])==effective]
        require(len(slot)==1 and slot[0]["payload"]["output"]["kind"]=="hourly","old effective hour not recorded exactly once")
        require(effective<=timestamp(slot[0]["payload"]["output"]["observed"])<=effective+timedelta(seconds=5),"old effective hour late")
        require(("hourly",effective) in slots,"old effective hour missing")
        require(not any(x["body"]["payload"]["command"]=="fill" and x["body"]["payload"]["inputs"].get("side")=="buy" and timestamp(x["body"]["at"])>=effective for x in rows),"old writer opened new entry after cutover boundary")
        require(not any(timestamp(x["body"]["at"])>=effective+timedelta(hours=1) for x in rows),"predecessor continued into next hour")
    return src,m["journal_head"],dict(effective_slot_final=True,pending_fx_count=0,source_rows=len(rows),
        source_prefix_sha256=sha256((src/prior.journal.path.name).read_bytes()).hexdigest())

def make_handoff(source,window,gate,now,*,old_run,active_runs):
    a=gate.m;gate.validate_approval(window,now);effective=timestamp(a["effective_at"])
    require(now>=effective,"not yet cutover")
    require(not active_runs and old_run.get("status")=="completed" and old_run.get("conclusion")=="success","old writer not confirmed stopped")
    require(type(old_run.get("databaseId")) is int and old_run["databaseId"]>0,"missing old run identity")
    require(timestamp(old_run["updatedAt"])>=effective,"old writer concluded before effective evaluation")
    remote=remotehead(source,a["source_state_branch"])
    _,head,evidence=inspect_final(source,window,effective,remote)
    h=dict(mode="PAPER_HANDOFF",round=window.number,effective_at=a["effective_at"],code_commit=gate.candidate_commit,
        source_state_branch=a["source_state_branch"],target_state_branch=a["target_state_branch"],source_checkpoint_commit=remote,
        source_journal_head=head,old_writer_quiesced=True,old_run_id=old_run["databaseId"],old_run_conclusion="success",published_at=now.isoformat(),**evidence)
    gate.validate(window,now,handoff=h,source_remote_commit=remote,source_head=head,old_writer_active=False)
    return h
