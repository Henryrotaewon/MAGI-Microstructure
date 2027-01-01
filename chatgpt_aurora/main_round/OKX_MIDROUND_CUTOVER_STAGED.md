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
    for round 1 the bridge caps its normal run to effective minus 10 min.
    Old ordinary dispatch then yields. The combined workflow's first job
    restores the exact old branch and uses the old scheduler to perform 09:00
    evaluation, FX finalization, worker shutdown and final verified publish.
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
    source hash on every successor. Both workflows use a shared concurrency
    lock. Fail closed on failed prior combined run and preserve evidence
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
