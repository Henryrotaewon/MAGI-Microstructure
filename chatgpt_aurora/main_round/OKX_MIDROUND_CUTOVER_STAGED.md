# Staged mid-round OKX cutover, not activated

The existing approved live scope remains upbit_krw_spot and code 9bf4271. A candidate
rehearsal branch and state branches are unscored; no change to main or to the
official spot state is made by this document. Organizer decision 2027-01-01 17:06 KST removes profitability-test passage
from product admission; strategy selection is independent under §4-3.
No tested strategy has passed yet. If using an unvalidated strategy, disclose
that status, allocation, leverage and stop policy. Host approval of exact
final product scope and code, evidence and actual runtime verification remain
mandatory; the candidate cannot self-approve or manufacture an approval file.

When the organizer explicitly approves the exact new code and product scope
after all required product and operational audits, prepare a prospective 09:00
KST cutover no earlier than the day after the rule §4-3 evidence post:

1. Independently recheck all fixed inputs and latest candidate hosted evidence.
2. Stop the old worker at a safe handoff just BEFORE 09:00, validate remote
   checkpoint and absence of any old worker that could mutate it. Keep official
   old branch, journal, and evidence intact. No switch during unresolved FX.
3. Verify the exact final old remote checkpoint commit, entire raw evidence
   and journal head with the original approved spot code. Copy byte-identical
   journal prefix and all evidence, append one explicit engine/source attach
   and use original 5M KRW capital; never seed again or replay old trades.
4. New state branch must be separate and named
   aurora-paper-runtime-portfolio-state-round1. New mode must be pinned
   to OKX data exception + Upbit spot, not silently authorized by spot-only
   approval. Validate host scope, code commit, product evidence posted date,
   independent audit commit and full hosted rehearsal ID, and exact predecessor remote + head. No concurrent
   writers. Maintain old official branch for audit. An absent or mismatched
   approval remains fail-closed.
5. Start the approved combined runner before the next actual 09:00 evaluation,
   keep open/stop/FX/funding independent, preserve every actual slot, reconcile
   transfer/funding and journal data, checkpoint/readback on every handoff.
   Host score remains subject to full independent audit; no retroactive changes.

host_okx_midround_gate.py models the new fail-closed scope and exact handoff
requirements. It is staged only, not a production launcher or an approval
manifest. Completion needs actual end-to-end venue/operating verification and live
activation approval, not a synthetic gate test.
