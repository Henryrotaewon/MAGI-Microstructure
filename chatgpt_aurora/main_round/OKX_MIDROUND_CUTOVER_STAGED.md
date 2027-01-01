# Staged mid-round OKX cutover, not activated

Existing official Upbit KRW spot / PAPER ONLY approval remains unchanged.
Organizer 2027-01-01 17:06 removed profitability-test passage from product
admission; independent strategy selection under §4-3 remains. Default
derivative policy: initial cash/no entry. Existing spot strategy retained.
No automatic new capital, transfer or actual-money orders. Later deployment
of an unvalidated strategy would disclose amount, leverage and stop policy.

## 17:17 independent review and corrected cutover

 1. New host approval is immutable, created **only after** the exact final
    candidate and expanded scope are independently reviewed and approved.
    It pins code, scope, round, next-day 09:00 or later effective time,
    product posted time, independent audit, hosted E2E + real-clock
    rehearsal evidence, exact old routing-workflow hash, and original
    5M seed. It contains no dynamic source checkpoint/head.
 2. Install the two reviewed workflow templates together only under that
    approval. Old route retains the original spot engine and old approval;
    for round 1 the already-running bridge takes responsibility for the
    actual 09:00 evaluation when its normal work window approaches that
    boundary. It performs FX finalization, worker shutdown and final
    verified publish before directly dispatching the combined workflow.
    No new entry in the last 30 seconds and during old-to-new handoff.
    Protective exits still run while old worker is active; their FX must
    also finish. If it fails, preserve and reconcile the original branch.
 3. Only after old job success and no conflicting old workflow may the
    next job generate a **separate observed handoff**: job ID/conclusion,
    actual final source commit/head, original byte count/hash, effective
    slot and final FX, code and scope. Independently replay source and
    require exactly one on-time 09:00 mark, no pending FX, no old buys
    after boundary. Changed remote source, failed/active old job, or
    missing approval blocks new runtime. No backdating.
 4. Copy all original evidence and economic rows byte-for-byte, append one
    explicit engine attach, preserve old branch. Target separate
    aurora-paper-runtime-portfolio-state-round1. If attach already
    committed, restore it, original handoff record and exact journal
    rather than seed again. A failed pre-attach transition leaves the
    old ledger untouched; safe old recovery must explicitly verify no
    target branch, no new writer, and remote old state before resuming.
    Do not restart old automatically after target exists.
 5. New engine owns next 10:00 evaluation, risk, funding, FX, spot and
    checkpoint workers independently; retain handoff manifest with old
    source hash on every successor. Both economic writer jobs use a shared concurrency
    lock; their configuration and dispatch jobs do not. Fail closed on failed prior combined run and preserve evidence
    for independent reconciliation. Host score subject to audit.

## Evidence and remaining gate

Actual unscored hosted E2E 53109208346: 15-minute transfer, actual OKX
entry, position held across new runner, risk check, full close, third
restore: 100 -> 99.80221220 USDT. Separate local copy of actual Jan1
17:00 official checkpoint: 19 exact preserved rows, one attach, 5M,
same restored state. New actual-clock isolated rehearsal 53112281521
scheduled old 18:00 evaluation to combined 19:00 evaluation, with no
entries and isolated branches. Its result is pending; never claim
success before actual evidence and independent replay are checked.

The templates are **not installed** and no new approval is supplied.
Review of staged launcher, actual-clock result, explicit final host
approval and verified live coordinated handoff are still mandatory.
A late old runner, workflow scheduling delay or unavailable final
evidence must be reported and cutover deferred rather than backdated.

## 17:54 review correction (supersedes the 08:50 handoff plan)

- The predecessor/bridge owns the actual 09:00 assessment and final FX
  itself when its normal 5-hour work window reaches that boundary. It
  does not stop ten minutes before the hour. Its verified, completed
  writer job directly dispatches the combined workflow from an unlocked
  dispatch job. Cron 09:05 is a backup only.
- Workflow-level shared concurrency is removed. Read-only routing jobs
  check scope/clock/target and stale scheduled requests **before** an
  economic writer claims the shared job-level lock. Both writer jobs
  recheck after obtaining the lock. Old and new route jobs, pending
  schedules and never-started cancellations are not economic writers.
  The newest completed writer attempt is judged by whether its economic
  step actually started; interrupted/failed writers remain blocked.
- If no combined target exists after 09:08, clean old remote prefix,
  absent active combined writer and no unverified prior old writer permit
  a durable non-economic deference record on the old branch. The original
  spot worker continues from the original financial ledger. No new seed
  or modified economic record. The same dated expanded approval is
  blocked; a subsequent 09:00 requires a new dated explicit host
  approval. A successful target publish permanently blocks old fallback.
  An uncertain old writer, non-remotely verified source or target
  present remains fail-closed for independent reconciliation.
- This deliberately does not deploy a derivative entry strategy:
  cash_no_entry_initial. No USDT purchase/transfer or derivative entry
  is triggered by the official candidate. A future entry strategy
  requires its own review, allocation/leverage/stop disclosure and
  additional exact approval if code/scope changes.

Hosted clock rehearsal 53112281521 old 18:00 writer completed
successfully; combined 19:00 pending. Additional dual-workflow test
53116415177 (first pin e2f3467; dispatched proof pin ef2634d) uses the actual 18:00 isolated
old checkpoint, records actual 19:00, dispatches a separate combined
workflow plus a scheduled-equivalent stale request outside the writer
lock, checks 20:00 combined evaluation and independent successor
readback. It also dispatches a separate isolated fallback copy that
records the next 20:00 old evaluation after simulated pre-attach failure.
The test uses existing Aurora workflow filenames overridden **only on
the isolated feature branch**; main and official state remain untouched.
The stale request is a manually dispatched simulation of a scheduled
request, not a claim of a naturally triggered cron collision.
No successful dual-workflow result may be claimed before all jobs and
the exact remote state independently verify.

Installation, if explicitly approved later: copy the two reviewed
staged templates to their target main workflow paths and include the
reviewed routing helper in main; verify the exact workflow hash in the
static approval. The current main official runner remains unchanged.
