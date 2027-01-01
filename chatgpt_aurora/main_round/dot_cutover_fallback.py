"""Safe old PAPER continuation when an expanded cutover did not attach.
Writes only a non-economic control record on the already approved old branch,
never a host approval or a new capital journal.
"""
import json,shutil
from tempfile import TemporaryDirectory
from pathlib import Path
from hashlib import sha256
from preflight import require
from dot_remote_checkpoint import run,githead,remotehead
from dot_spot_runtime import CapturedSpot
from dot_integrated_shadow import Strategy
from readiness_v2 import canonical
from dot_cutover_routing import defer_record,deferred_matches
CONTROL="cutover_deference.json"
def verified_old_prefix(co,w,branch):
    co=Path(co);h=githead(co)
    require(h and h==remotehead(co,branch),"old remote not exact")
    require(not run(co,"status","--porcelain").stdout.strip(),"old checkout dirty")
    m=json.loads((co/"checkpoint_manifest.json").read_text());root=co/"checkpoint"
    actual={str(p.relative_to(root)):sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file() and not p.is_symlink()}
    require(actual==m["files"],"old checkpoint manifest mismatch")
    with TemporaryDirectory() as d:
        p=Path(d)/f"aurora-shadow-r{w.number}";shutil.copytree(root/f"aurora-paper-r{w.number}",p)
        r=CapturedSpot(p,w);r.replay(m["journal_head"]);Strategy(r).verify_intents(m["journal_head"])
    return h,m["journal_head"]
def write_deference(co,w,approval,now,*,active,unsafe_old):
    co=Path(co);source=approval["source_state_branch"]
    target=approval["target_state_branch"]
    require(not unsafe_old,"previous old writer ambiguous; reconcile evidence")
    require(remotehead(co,target) is None,"combined target exists: old writer prohibited")
    require(not active,"combined economic writer still active")
    h,head=verified_old_prefix(co,w,source)
    prior=co/CONTROL
    if prior.exists() and deferred_matches(json.loads(prior.read_text()),approval):return json.loads(prior.read_text())
    # The reviewed combined runtime cannot enter its economic loop until it
    # has successfully published a target checkpoint. No target + shared
    # writer lock + no active writer therefore means no new economic writes.
    rec=defer_record(approval,h,head,now,target_exists=False,active=active,clean_old=True,unsafe_combined=False)
    prior.write_text(canonical(rec)+"\n")
    run(co,"add","--",CONTROL);run(co,"commit","-m","[skip ci] defer PAPER cutover; preserve exact old prefix")
    run(co,"push","origin","HEAD:refs/heads/"+source,timeout=40)
    require(githead(co)==remotehead(co,source),"defer record not remotely verified")
    require(remotehead(co,target) is None,"combined target unexpectedly appeared")
    return rec
