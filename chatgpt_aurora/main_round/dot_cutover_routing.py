"""PAPER writer routing, based on economic job/step evidence, not run queue status.
Used by staged workflows; no activation, cancellation or exchange operation.
"""
import argparse,json,subprocess
from datetime import timedelta,datetime,timezone
from hashlib import sha256
from pathlib import Path
from preflight import require
from durable_spot import timestamp
from readiness_v2 import canonical
OLD_NAMES={"gated-paper","Old spot writer","Old spot final evaluation and checkpoint"}
NEW_NAMES={"Combined PAPER writer","combined"}
WRITER_STEPS={"Checkpoint checkout and gated PAPER runtime","Final old spot hour, no new entry across cutover, verify checkpoint","Verify completed predecessor, exact prefix, restore or attach once","Old PAPER writer execution","Combined PAPER writer execution"}
def started(step):
    return step.get("conclusion")!="skipped" and (bool(step.get("started_at")) or step.get("status")=="in_progress")
def writing_started(job):
    # The writer step, not checkout/config/pending, is the point at which
    # durable local economic evidence may exist.
    return any(x.get("name") in WRITER_STEPS and started(x) for x in job.get("steps",[]))
def writer_active(job,names=OLD_NAMES):
    return job.get("name") in names and job.get("status")=="in_progress" and writing_started(job)
def unsafe_prior(runs,jobs,names=OLD_NAMES):
    """Most recent completed writer attempt; skip no-writer runs and
    cancelled/skipped jobs that never started the economic step. Never skip
    a failed/interrupted writer after it could have persisted local evidence."""
    for run in runs:
        if run.get("status")!="completed":continue
        writers=[j for j in jobs(run["databaseId"]) if j.get("name") in names]
        for j in writers:
            if writing_started(j) and j.get("conclusion")!="success":
                return dict(run_id=run["databaseId"],job_id=j.get("id"),conclusion=j.get("conclusion"))
        if any(writing_started(j) and j.get("conclusion")=="success" for j in writers):
            return None
    return None
def query_runs(repo,workflow):
    return json.loads(subprocess.check_output(["gh","run","list","--repo",repo,"--workflow",workflow,"--branch","main","--limit","50","--json","databaseId,status,conclusion,updatedAt,event"],text=True))
def query_jobs(repo,run_id):
    data=json.loads(subprocess.check_output(["gh","api",f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"],text=True))
    require(data["total_count"]<=len(data["jobs"]),"incomplete job evidence")
    return data["jobs"]
def active_writers(runs,jobs,names):
    return [dict(run_id=r["databaseId"],job_id=j.get("id"),name=j["name"]) for r in runs if r["status"]!="completed" for j in jobs(r["databaseId"]) if writer_active(j,names)]
def route_old(now,effective,*,target_exists,deferred=False,event="workflow_dispatch",chain_busy=False):
    if target_exists or (event=="schedule" and chain_busy):return "stop"
    if deferred:return "spot"
    if now<effective:
        # Timed fallback is only allowed when direct dispatch chain is absent.
        # A config-only scheduled run doesn't acquire a writer lock.
        return "bridge"
    return "await_cutover"
def defer_record(approval,source_commit,source_head,now,*,target_exists,active,clean_old,unsafe_combined):
    """Automatically abandon this day's cutover only when no combined
    target exists, no actual writer runs, and the old prefix is independently
    clean. Failed combined before its target push cannot trade by construction.
    A new dated, explicit approval is required for a later cutover."""
    effective=timestamp(approval["effective_at"])
    require(now>=effective+timedelta(minutes=8),"cutover still inside initial window")
    require(not target_exists and not active and clean_old and not unsafe_combined,"cannot prove clean fallback")
    return dict(mode="PAPER_ONLY_DEFERRED",approval_sha256=sha256(canonical(approval).encode()).hexdigest(),effective_at=approval["effective_at"],
        next_eligible_at=(effective+timedelta(days=1)).isoformat(),source_checkpoint_commit=source_commit,source_journal_head=source_head,recorded_at=now.isoformat())
def deferred_matches(record,approval):
    return bool(record and record.get("mode")=="PAPER_ONLY_DEFERRED" and record.get("approval_sha256")==sha256(canonical(approval).encode()).hexdigest() and record.get("effective_at")==approval["effective_at"])
def fresh_approval_after_defer(record,approval,*,target_exists):
    """A newly approved later date may supersede a verified clean deferral;
    never use it to resume a failed existing combined target."""
    if target_exists or not record or record.get("mode")!="PAPER_ONLY_DEFERRED":return False
    try:
        return (not deferred_matches(record,approval) and
            timestamp(approval["effective_at"])>=timestamp(record["next_eligible_at"]) and
            timestamp(approval["approved_at"])>=timestamp(record["recorded_at"]) and
            isinstance(record.get("source_checkpoint_commit"),str) and len(record["source_checkpoint_commit"])==40 and
            isinstance(record.get("source_journal_head"),str) and len(record["source_journal_head"])==64)
    except (KeyError,TypeError,ValueError):return False
def recover_old_after_failed_cutover(approval,*,clock,remote_target,dispatch,sleep):
    """Dispatch only a request to the existing old gate, never a writer.
    Probe the exact target ref before/during the deadline and before every
    dispatch attempt. The separately locked old worker must independently
    verify the old prefix, prior writer evidence and absence of target again.
    Unknown ref/network state raises and cannot be treated as absence.
    """
    require(approval.get("approved") is True and approval.get("mode")=="PAPER_ONLY" and
            approval.get("scope")==["upbit_krw_spot","binance_usdt_perp_okx_btcusdt"] and approval.get("round")==1 and
            approval.get("source_state_branch")=="aurora-paper-runtime-state-round1" and
            approval.get("target_state_branch")=="aurora-paper-runtime-portfolio-state-round1","invalid fallback approval")
    effective=timestamp(approval["effective_at"])
    require(effective.hour==9 and effective.minute==effective.second==effective.microsecond==0 and datetime(2027,1,1,0,tzinfo=timezone.utc)<effective<datetime(2027,1,8,0,tzinfo=timezone.utc),"wrong fallback effective clock")
    now=clock()
    if now<effective:return "not_due"
    if now>=datetime(2027,1,8,0,tzinfo=timezone.utc):return "round_ended"
    require(timestamp(approval["approved_at"])<=effective,"fallback approval postdates effective")
    deadline=effective+timedelta(minutes=8)
    while True:
        if remote_target():return "target_exists"
        now=clock()
        if now>=deadline:break
        sleep(min(15,(deadline-now).total_seconds()))
    for attempt in range(3):
        if remote_target():return "target_exists"
        if clock()>=datetime(2027,1,8,0,tzinfo=timezone.utc):return "round_ended"
        if dispatch():return "old_dispatch_accepted"
        if attempt<2:sleep(15)
    require(False,"old fallback dispatch failed three times")
def main():
    p=argparse.ArgumentParser();p.add_argument("command",choices=["active-old","active-new","prior-old","prior-new"]);p.add_argument("--repo",required=True);p.add_argument("--current",type=int,default=0);a=p.parse_args()
    old=a.command.endswith("old");wf="aurora-official-paper.yml" if old else "aurora-okx-official-cutover.yml";names=OLD_NAMES if old else NEW_NAMES
    runs=[r for r in query_runs(a.repo,wf) if r["databaseId"]!=a.current]
    jobs=lambda rid:query_jobs(a.repo,rid)
    v=active_writers(runs,jobs,names) if a.command.startswith("active") else unsafe_prior(runs,jobs,names)
    print(canonical(v))
if __name__=="__main__":main()
