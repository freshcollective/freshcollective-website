# Deferred Commerce Risks — Register

> Companion to `docs/commerce-integrity-checklist.md`. One entry per
> accepted or open commerce-integrity risk. Seeded 2 January 2027 from
> the Commerce Integrity Review, conducted after every commerce
> feature flag was enabled in production. No known customer financial
> loss or impact at time of writing — this is preventative work.
>
> **How to use this file:** before a commerce-relevant release, read
> every entry whose Status is not `closed`. Before flipping a
> commerce feature flag, re-check every entry's Production
> reachability against what the flag newly exposes (Gate B in the
> checklist).
>
> Statuses: `reachable` (blocks a commerce release touching the same
> area) · `deferred (accepted)` (documented, not release-blocking,
> approver and date recorded) · `in remediation` (actively being
> fixed) · `closed` (evidence recorded below).

---

## F1 — Creator-initiated removal does not stop a live payment plan

- **Description.** A creator removing a member part-way through a
  finite instalment plan revokes their access and cancels their
  bookings while the Stripe `SubscriptionSchedule` keeps collecting
  the remaining instalments.
- **Intended business rule (approved 2 Jan 2027).** A creator-initiated
  removal that withdraws the purchased access must cancel every
  relevant active finite payment plan. Instalments already collected
  are not automatically refunded. Historical financial records are
  preserved. The creator is clearly informed. A provider cancellation
  failure must never be reported as success. Independently purchased
  access and entitlements are respected. Member-initiated departure
  is a separate policy and is already correctly guarded (refused
  outright on a live plan).
- **Actual behaviour.** `creator.routes.remove_member` has never
  consulted `purchase_plans`. Mitigated but not closed: removal is
  refused with **409** unless the reason is behavioural *and* the
  creator passes `acknowledge_active_payment_plan=True`
  (`creator/routes.py:7414-7440`), and a derived
  `payment_action_required` warning is raised. So the creator is
  stopped and told — the gap is that proceeding does not stop Stripe.
- **Potential impact.** Financial — a removed member continues to be
  charged for access they no longer hold.
- **Production reachability.** Reachable wherever a creator-owned
  Collective sells a finite payment plan and a creator removes a
  member mid-plan. Not dependent on any feature flag.
- **Approved deferral.** Not deferred as "accepted" — scheduled for
  **Phase 1 remediation**. Implementation requires resolving the
  multiple-live-plans gap below before proceeding (see Outstanding
  questions).
- **Release restrictions.** Any change to `remove_member`,
  `membership_removal.py`, or the finite-plan cancellation path is
  blocked pending this entry's closure, except the approved Phase 1
  remediation itself.
- **Closure evidence required.**
  - A test exercising a real removal against a member holding **two**
    live plans in the same Collective, asserting both are cancelled
    or the whole removal aborts with local state unchanged.
  - The two defect-locking tests below replaced with outcome-based
    tests in the same commit as the fix.
  - Reconciliation check 4 (candidates list) returns no *new* rows
    after the fix ships, checked against the same window before and
    after.
- **Defect-locking tests to replace (not delete) during remediation.**
  - `tests/test_payment_integrity_followup.py:489` —
    `test_removal_never_calls_stripe`
  - `tests/test_creator_removal_reasons_and_bans.py:901` —
    `test_no_stripe_schedule_is_touched`
- **Status.** `reachable`.
- **Commit references.** Identified in the Commerce Integrity Review,
  2 Jan 2027 (no fix commit yet).
- **Outstanding product decision.** Confirmed approach is **all the
  member's live plans in the Collective, provider-first, per plan**.
  Per explicit instruction, this must not be described as atomic —
  a database transaction cannot reverse a Stripe cancellation that has
  already succeeded. Before implementation, the mechanism must
  demonstrably handle: partial provider success across multiple
  plans; accurate local records surviving a partial failure (a plan
  Stripe confirmed cancelled must not be left looking live, and vice
  versa); an aborted removal leaving no inconsistent partial state;
  safe retry of a removal that partially succeeded; a plan that
  changes state concurrently (e.g. completes naturally mid-removal);
  and that independently purchased access/entitlements are
  unaffected throughout. `live_plans_by_member` (`membership_removal.py:354`)
  is documented as returning **at most one plan id per member** and
  cannot be the basis for this — a new enumeration is needed.

### Remediation, Phase 1 — 2 Jan 2027 · `51852bf`

**Closed.** Removing a member now cancels the instalments for what the
removal takes away, and leaves alone the instalments for what it does
not.

| Closure evidence required | State |
|---|---|
| Two live plans in one Collective, both cancelled | **Done** — `test_all_of_several_affected_plans_are_cancelled` |
| Defect-locking tests replaced in the same commit | **Done** — four, not the two named |
| Reconciliation check 4 returns no new rows | **Pending deployment** |

- **Affectedness is one function.** `affected_live_plans_for_member`
  is called by the warning, by the count inside it, and by the
  cancellation. Previously the warning counted every live plan while
  the action would have touched only some, so the number a creator
  consented to could differ from the number that stopped.
- **A plan is affected iff removal withdraws something it grants** —
  an entitlement, a pass or a booking. Not Offerings, which survive a
  removal untouched, so an Offerings-only plan keeps delivering and
  keeps collecting. This is the "independent entitlements" requirement
  and it is the half that protects the member: cancelling wrongly ends
  a payment arrangement for an intact purchase and cannot be undone
  once Stripe accepts it.
- **An unreadable snapshot is classified `unknown`, not `unaffected`.**
  Missing, unknown version, or granting nothing at all. It is left
  collecting and flagged, because of that same asymmetry — a missed
  cancellation an operator can still fix, a wrong one they cannot. A
  snapshot granting *nothing* is deliberately `unknown` rather than
  `unaffected`: it is not an Offerings-only purchase, it is a plan
  that collects and delivers nothing, and calling it harmless would
  be the wrong kind of confident.
- **Not atomic, and not described as one.** Each plan is its own
  provider call. On a partial failure the successes stay cancelled —
  no local rollback can un-cancel them at Stripe — the failures stay
  in a live status because that is what Stripe will do next, the
  removal still completes because it is often a safety decision, and
  `payment_action_required` is set. Recovery is the existing
  convergent admin cancel endpoint; re-running the sweep is a no-op
  because a cancelled plan is no longer live and is not enumerated.
- **Voluntary departure is unaffected.** Wired to
  `revoke_purchased_access`, which is the caller's own statement of
  what this ending is allowed to destroy, so a member who leaves keeps
  both their purchase and their payment arrangement.
- **The hard block was removed and the acknowledgement kept**
  (approved 2 Jan 2027). The block refused ordinary removals outright
  unless the reason was urgent behaviour; its only purpose was
  containing this defect. `may_override_live_plan` and
  `URGENT_REASONS` were deleted with it rather than left describing
  behaviour that no longer exists. The new wording states that
  remaining payments are cancelled and that money already paid is not
  automatically refunded.
- **Four defect-locking tests replaced, not two.** The register named
  `test_removal_never_calls_stripe` and
  `test_no_stripe_schedule_is_touched`. Two more asserted the same
  defect and were found during implementation:
  `test_the_warning_says_billing_continues` and
  `test_an_ordinary_removal_is_blocked`. Each was replaced with a test
  of the approved outcome, and the surviving half of the old
  no-provider-call rule — that removal issues no **refund** — is
  pinned separately.
- **`LIVE_PLAN_STATUSES` moved to `models/purchase_plan.py`.** Three
  callers now ask which statuses Stripe may still charge; a drifting
  second copy would either keep charging a removed member or block a
  departure for a plan that had already ended.

#### Policy revision — 2 Jan 2027 · `14f1043`

The first implementation completed the removal whatever happened at
Stripe, recording `payment_action_required` on failure. On review that
was judged too wide: it treated every removal as a safety removal, and
for an ordinary tidy-up there is no urgency that outweighs leaving
somebody paying for access just taken from them.

- **Routine removal now waits.** 409 `payment_cancellation_outstanding`,
  naming how many plans were cancelled, failed and could not be
  checked, and that a retry is safe. The member stays.
- **Behavioural removal still proceeds**, because a creator acting on
  safety must be able to act and a provider outage is not a reason to
  keep somebody in a Collective. The outcome then names the
  outstanding action — `payment_plans_not_cancelled` and
  `payment_action_message` — rather than completing silently.
- **A completed safety removal is never reversed** to recover from a
  provider failure. Pinned by test; the tempting recovery would put
  somebody back in a Collective they were removed from.
- **The classification is reused, not invented.** `URGENT_REASONS`
  (deleted in `51852bf`) is reinstated with a docstring for what it
  now decides. `REASON_PAYMENT_ISSUES` is deliberately excluded: a
  payment dispute is the last situation in which to skip a payment
  safeguard. No new moderation category, no permission change.
- **Ordering, and its accepted consequence.** The sweep moved from
  `end_membership` to the route, because a function that writes
  without committing cannot both commit what Stripe accepted and
  raise a 409. Successful cancellations are committed *before* the
  removal is judged, so a refusal leaves those plans genuinely
  cancelled — locally and at Stripe in agreement. Rolling them back
  would leave the row lying about the provider. A retry picks up only
  what is left.
- **Uncertainty is treated as failure.** An unreadable or empty
  snapshot stops a routine removal exactly as a provider error does —
  "we could not check" and "we could not cancel" leave the member in
  the same position. When a behavioural removal proceeds anyway it
  becomes a durable flag on the membership row plus a named count in
  the response, not a log line. It is never counted as an unaffected
  Offerings-only purchase.
- **Status.** `closed`.
- **Commit references.** Identified in the Commerce Integrity Review,
  2 Jan 2027. Remediated `51852bf`, policy revised `14f1043`
  (2 Jan 2027).

---

## F2 — A blocked first invoice leaves the Stripe schedule collecting

- **Description.** If eligibility fails at the first invoice (e.g. the
  creator banned the member between starting the plan and the invoice
  clearing), the member gets no access, the transaction is marked
  `blocked`, and the Stripe schedule continues collecting every
  remaining instalment.
- **Intended business rule (approved 2 Jan 2027).** A blocked first
  invoice is **terminal** for that payment plan. Remaining instalments
  are cancelled automatically; the cancelled schedule is never revived
  even if eligibility is later restored. No automatic webhook-issued
  refund. Money already collected but undelivered requires prompt,
  visible administrator resolution — excluded from **every** payout
  and transfer mechanism, Stripe Connect included, not only manual
  batches. A failed cancellation attempt or a duplicate webhook must
  not leave the schedule collecting indefinitely without a durable
  recovery path. The member must be told their purchase failed. The
  original payment must be resolved before any fresh purchase is
  encouraged. Broader notification design is a separate workstream.
- **Actual behaviour.** Explicitly documented in code
  (`finite_plan_handlers.py:1234-1240`): *"the Stripe SubscriptionSchedule
  keeps collecting the remaining instalments — cancelling it is the
  payment-integrity work held for the next batch."* Contrast: a card
  **decline** on the first payment *does* cancel the schedule
  (`test_fip4a_first_payment.py:411`); only an *eligibility* block does
  not.
- **Partially verified already.** Money collected on a blocked
  invoice is excluded from the **manual payout batch** query
  (`payout_batch_orchestration.py:145-168`, condition
  `fulfilment_status IS DISTINCT FROM 'blocked'`). **Not yet verified**
  for the Stripe Connect transfer path — closure requires confirming
  `connect_payout_model.py` / `connect_transfers.py` carry the same
  exclusion, since the review only checked the manual-batch query.
- **Potential impact.** Financial (money collected, nothing
  delivered, no access) and administrative (no visible ageing signal
  today — the row is findable but nothing flags its age).
- **Production reachability.** Reachable wherever a finite payment
  plan is sold and a member's eligibility can change between purchase
  and first-invoice clearing (a ban, a removal). Not feature-flag
  gated.
- **Approved deferral.** Not deferred — scheduled for **Phase 1
  remediation**, alongside F1 (same provider-cancellation mechanism).
- **Release restrictions.** Any change to `finite_plan_handlers.py`'s
  eligibility-check branch is blocked pending this entry's closure,
  except the approved remediation itself.
- **Closure evidence required.**
  - Confirmation, by reading `connect_payout_model.py` and
    `connect_transfers.py` (or by test), that a `blocked` transaction
    is excluded from Connect transfers as well as manual batches.
  - A test that a blocked first invoice results in no collectable
    schedule, and that the block is terminal (eligibility being
    restored afterward does not revive it).
  - A test that a duplicate webhook delivery and a failed
    cancellation attempt both leave the row recoverable on retry,
    never silently abandoned.
  - An ageing signal (age of `blocked` rows) visible to an operator.
  - Confirmation the member is notified (policy only here; the
    notification mechanism itself is the separate workstream).
  - New reconciliation check (below) returns no *new* aged rows after
    the fix, on the same comparison window.
- **Defect-locking test replaced.** `test_neither_handler_calls_stripe
  _in_that_branch` pinned exactly the deferral this entry resolves. It
  was split rather than deleted (`750f81c`): the refund prohibition
  still holds for both handlers
  (`test_neither_handler_refunds_in_that_branch`), and the wider
  no-provider-call rule still holds for the single-payment half, which
  F2 does not change
  (`test_the_single_payment_branch_still_makes_no_provider_call`).

### Remediation, Phase 1 — 2 Jan 2027

**Closed mechanically; two evidence items remain open.** The money no
longer moves in either direction it should not: the member stops being
charged, and the creator is not paid.

| Closure evidence required | State |
|---|---|
| Connect transfers exclude `blocked` | **Done** — `715cd54` |
| Blocked first invoice leaves no collectable schedule | **Done** — `750f81c` |
| The block is terminal; restored eligibility does not revive it | **Done** — `750f81c` |
| Duplicate webhook and failed cancellation stay recoverable | **Done** — `750f81c` |
| Ageing signal visible to an operator | **Open** — see below |
| Member is notified | **Open, blocking** — no event exists |

- **What shipped.**
  - `715cd54` — the Connect gap the review could not confirm was real:
    `execute_transfer` re-reads fulfilment under the row lock and skips
    a `blocked` row, and the sweeper's claim predicate excludes it.
    Both layers hold independently, because two callers reach
    `execute_transfer` without passing through the sweeper. Skipped,
    not failed — resolving the block makes the transfer sendable again
    with no clearing step. 11 tests.
  - `750f81c` — the blocked branch cancels the SubscriptionSchedule.
    The block is committed *first*, so the durable record that the
    money bought nothing survives a provider failure. Provider-first:
    if Stripe refuses, the plan stays in a live status because it **is**
    still live at Stripe, and the log plus reconciliation check 5 point
    an operator at the existing convergent admin cancel endpoint. Also
    makes a cancelled plan terminal on the invoice path — `cancelled`
    is absent from the later-instalment status tuple, so a late or
    duplicate invoice previously fell through to the first-invoice path
    and ended at `plan.status = active`, reviving a terminal plan. 13
    tests.
- **Deliberately not done: an automatic refund.** Refunds stay a human
  act throughout this architecture and a webhook is the last place to
  acquire that power. The money is safe where it sits: a blocked row
  reaches neither payout route, so it stays with Fresh Collective
  awaiting an operator rather than reaching the creator.
- **Reachability is narrower than the review assumed.** The branch
  requires a purchase that genuinely *depends* on membership to
  deliver — membership sold as the product, or an Option unlocking an
  `included_with_offer` Pathway. A Series pass, a one-time Pathway, an
  Offering and a standalone ticket all deliver regardless, so
  `membership_undeliverable_reason` returns `None` for them. An early
  draft of the test used a Series pass and therefore asserted nothing;
  it was caught because the cancellation assertion failed.
- **Open — ageing signal.** Narrower than the review recorded, and
  partly already present: `PaymentTransactionOut` does expose
  `created_at` and `purchase_plan_id`, and the admin transaction list
  filters on `fulfilment_status=blocked`, so aged blocked rows are
  reachable today. What is missing is a read of the **plan's** status —
  there is no admin `GET` for a purchase plan — so an operator cannot
  tell a successful F2 cancellation from a failed one. This is a
  convenience gap rather than a recovery gap: the admin cancel endpoint
  is explicitly idempotent and convergent, so "always cancel" is a safe
  default in both cases.
- **Open and blocking full closure — the member is told nothing.** The
  approved rule requires it, and no suitable event exists. The nearest,
  `collective.membership.purchase_undeliverable`, states *"we're
  returning your payment in full"* and *"a refund is on its way to the
  card you paid with"* — false here, since F2 deliberately issues no
  refund. `purchase.first_payment_failed` is the opposite error: it
  says nothing was charged. Emitting either would be a false statement
  about money. A new event is required; see Outstanding dependencies.
### Remediation completed — 2 Jan 2027 · `9352a5c`, `59b78d6`

The three items left open above are closed.

- **The member is told.** A new narrowly scoped transactional event,
  `purchase.collected_not_delivered`. Neither neighbour could be
  reused and both would have lied — `purchase.first_payment_failed`
  states nothing was charged, `collective.membership.purchase
  _undeliverable` states a refund is on its way. The new message
  states only what is true: payment collected, purchase not completed,
  no access granted, **no refund issued**, a person is reviewing it,
  and don't buy it again meanwhile. It names the amount.
  - *"No further payments will be taken"* appears only on a
    **confirmed** provider cancellation. On a cancellation failure the
    sentence is omitted rather than softened — the schedule really is
    still live and the promise would be found false at the next
    instalment.
  - It discloses no moderation reason. The reason code never enters
    the payload, so a later template change cannot leak it either.
  - Deduped on the plan, because a failed cancellation leaves the plan
    live and a redelivered first invoice re-enters the branch. One
    undeliverable purchase, one message.
  - Registered in the delivery-classification audit as locked and
    system-authored; the transactional count moved 31 → 32.
- **A late invoice is recorded, not discarded.** The terminal guard
  still grants nothing, but the payment is now written like any other
  instalment and marked `blocked` — which keeps it out of both payout
  routes and puts it in the admin blocked filter. Idempotent on the
  invoice id. Previously it existed only in an ERROR log, which is a
  payment nobody reconciles.
- **The two blocked outcomes are distinguishable.**
  `PaymentTransactionOut` gained `purchase_plan_status`,
  `further_collection_possible` and `refunded_amount_cents`. An
  operator can now tell a confirmed cancellation from a failed one —
  that is, whether Stripe is still collecting — without reading a log.
  `None` rather than `False` where there is no plan.
- **Resolving a block cannot leak money.** Verified by test for both
  routes: eligibility is read from `fulfilment_status` at the moment
  of payout, so there is no "cleared" flag an operator can set by
  mistake. Marking a row `applied` is what makes it payable, and that
  means the purchase was actually delivered.

#### Assurance completed — 2 Jan 2027 · `84b3820`

- **The coverage gap is closed.** The earlier limitation — that the
  notification could be asserted at the wiring and template levels but
  not once through the handler — is resolved by
  `tests/test_blocked_fulfilment_integration.py`, which runs the real
  handler against really-committed rows on the suite's migrated
  engine and asserts through a second connection. It covers all five
  stages (payment received, fulfilment blocked, durable transaction,
  real communications event, duplicate webhook), the provider-failure
  variant, and the email reaching the provider with the right words
  and the right recipient. No production transaction boundary was
  changed to achieve it.
  - Teardown deletes by id, each statement in its own transaction, and
    is **verified** rather than assumed — leftover committed rows in
    `fc_test` surface as unrelated failures elsewhere. Confirmed by
    repeated runs with no row growth.
  - Finding: the suite's Resend tripwire fired on the first run. The
    notification does not merely get emitted, it reaches a provider
    call. Stubbed per the `test_booking_concurrency.py` precedent.
- **A late instalment is no longer silent.** Dedupe by plan was right
  for replays and wrong for a second collection — the member would be
  told about the first charge and then charged again in silence. The
  late-invoice path keys on the **invoice**, so each distinct sum of
  money earns a message while a redelivery of the same invoice stays
  quiet. Both behaviours are pinned by integration test.
- **The administrator surface presents it.** `purchase_plan_status`,
  `further_collection_possible` and `refunded_amount_cents` are
  rendered on the blocked row in World Management → Transactions:
  *"Still collecting — cancellation outstanding"* in the attention
  hue, *"Cancellation recorded"* otherwise, plus any refund.
  - Worded as **recorded**, never as confirmed by Stripe. What is
    known is what Fresh Collective wrote down; a recorded cancellation
    was accepted at the time, not re-verified now. Claiming live
    provider knowledge would invite an operator to skip checking.
    Asserted positively *and* by the absence of the forbidden
    phrasings.
  - Every unresolved blocked or late payment stays listed until
    resolved: the filter is a live query over current state, with no
    ageing-out and no acknowledgement that hides a row.
- **`applied` cannot be set without delivery.** Verified structurally:
  every write of `applied` sits in a function that actually applies an
  intent, and no request model accepts the field. A first version of
  this check banned the field outright in admin/creator modules and
  caught the manual Grant Access flow, which writes it on the line
  after `apply_intent` genuinely created the entitlements — the field
  working as intended, not a hole.
- **Status.** `closed`.
- **Commit references.** Identified in the Commerce Integrity Review,
  2 Jan 2027. Remediated `715cd54`, `750f81c`, `9352a5c`, `59b78d6`,
  `84b3820` (2 Jan 2027).

---

## F3 — Refunding a bundle does not release its Gathering seat

- **Description.** A fully refunded Payment Option bundle that
  includes a standalone Gathering leaves the booking `confirmed` and
  the seat occupied.
- **Intended business rule.** A fully refunded purchase of any kind
  that included a bookable seat should release that seat. (Partial
  refunds deliberately do not — see F7.)
- **Actual behaviour.** `gathering_refund_reconciliation.py` filters
  on `transaction_type == 'gathering_ticket_purchase'`. A bundle
  purchase records `member_payment_option_purchase`, a different
  type, so it is never considered.
- **Correction recorded during review.** The `render.yaml` note for
  `STANDALONE_GATHERING_PAYMENT_OPTIONS_ENABLED` warns that *"the
  lifecycle branches for a failed later instalment and for partial
  refunds of a bundle are not implemented."* On inspection this is
  half stale: the **failed-later-instalment** branch **is**
  implemented (`_release_future_plan_bookings` anchors on
  `EventBooking.purchase_plan_id`, added by migration 184 "for exactly
  this") but is **untested in either direction** — the booking-release
  test suite exercises only `access_pass_id`-linked bookings. The
  **partial-refund** branch is a deliberately pinned no-op
  (`test_standalone_gathering_payment_options.py:1500`,
  `skipped_reason == "not_fully_refunded"`) — that is F7, not a
  defect.
- **Potential impact.** Access/entitlement inconsistency. No money is
  wrong; a refunded seat cannot be resold.
- **Production reachability.** Reachable now that
  `STANDALONE_GATHERING_PAYMENT_OPTIONS_ENABLED` is enabled. Was not
  reachable before — this is the worked example for Gate B.
- **Approved deferral.** Not deferred — scheduled for **Phase 2**.
- **Release restrictions.** None beyond the general gate; no test
  currently locks this defect in.
- **Closure evidence required.**
  - A test that fully refunding a bundle containing a Gathering
    releases the seat to capacity.
  - A test (currently absent) that a **failed later instalment** on a
    bundle releases its Gathering bookings, exercising the
    `purchase_plan_id` anchor directly rather than only the
    `access_pass_id` path.
  - Reconciliation check 3 (refunded bundles, future events only)
    returns zero after the fix, on rows created after the fix ships.

### Mechanism already works; coverage gap closed — 2 Jan 2027 · `72b4d99`

**The defect described above does not exist — the release mechanism was already in place and correct.** Recorded as a
correction rather than quietly closed, because the register is the
thing later work trusts.

The type filter this entry cites belongs to
`reconcile_fully_refunded_ticket`. The sibling function immediately
below it, `reconcile_fully_refunded_option`, handles exactly the
bundle case, is wired into `charge.refunded` beside its sibling, and
has been since `6a62d8d` (8 Nov 2026) — nearly two months before the
review. `TestFullyRefundedPaymentOption` already covered future seats,
past Gatherings, partial refunds, redelivery, member cancellation and
unrelated purchases. Confirmed behaviourally: a full refund driven
through the real handler releases the seat.

**The coverage gap this entry identified was real**, and is closed:

| Closure evidence required | State |
|---|---|
| Full bundle refund releases the seat | **Done** — now through the real webhook, not the reconciler alone |
| Failed later instalment releases bookings via the `purchase_plan_id` anchor | **Done** — the genuinely absent test |
| Reconciliation check 3 returns zero on post-fix rows | **Pending deployment** (no fix was needed) |

- The webhook wiring — the very thing believed missing — was never
  exercised: every existing test called the reconciler directly.
- `_release_future_plan_bookings` finds bookings two ways and only
  `access_pass_id` was tested. A standalone-Gathering booking has no
  pass at all, so a bundle's seat surviving a plan cancellation would
  not have been noticed.
- Capacity actually returning was unasserted. With capacity 1 the
  second buyer is refused before the refund and admitted after it.
- Added besides: cumulative partial refunds reaching the full amount
  (released on the delivery that completes it, not before), several
  future Gatherings in one bundle, a past one beside them keeping its
  booking, and a real two-connection concurrency test — a capacity-1
  Gathering never ends with two occupants, whichever order the refund
  and the purchase land in.
- **Instalment boundary, established as asked.** Fully refunding one
  instalment releases nothing: the booking belongs to the plan, the
  other instalments say nothing about it, and the member may still be
  coming.
- **F7 unchanged.** Partial refunds preserve access and seats, and
  that is asserted as a rule here rather than worked around.
- **Status.** `closed — existing mechanism confirmed working;
  coverage gap closed`.
- **Commit references.** Implementation predates both this register
  and the Commerce Integrity Review: `6a62d8d` (8 Nov 2026). The
  review's description of it was inaccurate; coverage for the real
  gap it also found (the webhook path and the `purchase_plan_id`
  anchor, both untested) added `72b4d99` (2 Jan 2027).

---

## F4 — Gathering ticket platform fee floors where every other path rounds

- **Description.** `gathering_tickets.py:558` computes
  `gross * fee_bps // 10_000` (floor). Pathway checkout
  (`checkout/routes.py:1441`), instalments
  (`finite_plan_handlers.py:1134`, `finite_plan_lifecycle.py:348`) and
  membership (`collective_membership_lifecycle.py:170`) all use
  `round()`. Six implementations of one rule, two rounding behaviours.
- **Intended business rule.** `docs/stripe-implementation-plan.md:827-829`
  (6 June 2026, predates the code): mandates `round()` and states
  *"Never use `floor()`."*
- **Actual behaviour.** Introduced in `e97c4ee` (22 July 2026).
  Floor yields a platform fee up to 1 cent lower than round, on
  **48%** of prices between A$1 and A$200 at both 8% and 4% — always
  1 cent, always in the creator's favour, the member's gross
  unaffected.
- **Why it survived testing.** Every gathering ticket price in the
  test suite is a multiple of 25 cents, which divides exactly at 800
  bps and 400 bps — floor and round agree by construction. Exactly one
  assertion in the suite (`test_stage5a4b_webhook_commit.py:161`,
  599¢ → 48¢) uses a price that would distinguish them, and it is on
  the membership path, which already rounds.
- **Potential impact.** Financial, minor — Fresh Collective
  under-collects its own commission. No member is overcharged.
- **Production reachability. Currently NONE**, verified: at 0 bps
  (Founding Creator, the only plan presently selling), `floor` and
  `round` are numerically identical for any gross amount — there is
  nothing to round. Becomes reachable the first time a creator on
  **Creator (800 bps)** or **Pro (400 bps)** sells a standalone
  Gathering ticket.
- **Approved deferral.** Not deferred — scheduled for **Phase 2**,
  deliberately last within that phase given zero current exposure.
- **Release restrictions.** None currently reachable; becomes
  `reachable` the day a non-Founding-Creator plan sells a ticket —
  re-check this entry's status at that point.
- **Closure evidence required.**
  - One canonical `platform_fee_cents(gross, bps)` function, called
    from all six current sites.
  - A parametrised test at a price that does **not** divide evenly at
    the configured rates (e.g. A$19.99, not a multiple of 25 cents),
    asserting all purchase paths agree.
  - Reconciliation check 1, run once before the fix ships (to record
    any historical under-collection at the rates that were actually
    live) and once after (expecting `under_collected_cents = 0` for
    all transactions from the fix onward).

### Remediation, Phase 2 — 2 Jan 2027 · `7fd7755`

**Closed.** No longer deferred: brought forward into Phase 2 and
fixed, so the auto-reopen condition above is moot.

| Closure evidence required | State |
|---|---|
| One canonical `platform_fee_cents(gross, bps)`, called from every site | **Done** — seven sites, not six |
| A parametrised test at a price that does not divide evenly | **Done** — A$19.99 at 0/4/8% |
| Check 1 before and after | **Before: outstanding** (see below) |

- **Seven sites, not six.** The review counted six; the model
  docstring restated the formula as a seventh, and restated it again
  in the first draft of this fix until a test caught it — which is the
  eighth copy arriving exactly as predicted. The docstring now names
  the function.
- **The convention is the existing one, made explicit**: `gross × bps
  / 10000`, rounded **half to even**, in integer cents. That is what
  `round()` does and what every correct site used, so every historical
  row already records it. Switching to half-up would have made the
  canonical function disagree with the ledger at every tie. Verified
  against the old float expression across the full range — zero
  divergence — so this is a de-duplication, not a repricing.
- **Exact integer arithmetic** rather than `round(g * b / 10000)`: the
  float form rounds an approximation of a decimal fraction. The two
  agree everywhere Fresh Collective can charge; agreeing by arithmetic
  beats agreeing by luck.
- **Unchanged:** the rate still comes from the purchase snapshot, the
  gross is still whatever the caller says is commissionable (discounts
  already applied), platform-owned and Founding Creator still arrive as
  0 bps and need no special case, and Fresh Collective still absorbs
  processing costs with `net_creator = gross - fee`.
- **Instalment allocation untouched and now pinned as independent.**
  `allocate_instalments` splits the agreed total floor-plus-remainder;
  the fee applies per invoice. A test records the consequence that
  looks like a defect and is not: A$130 over three gives per-instalment
  fees summing to 1041 against 1040 on the total, because each invoice
  rounds on its own. The member's total is unchanged.
- **Check 1 rewritten** (see Reconciliation checks). It compared
  against PostgreSQL's `round()` — half away from zero — while the
  application rounds half to even, so the two disagreed at exactly the
  amounts a rounding check is for. It now computes half-to-even in
  SQL, verified to match the Python across every rate, and covers all
  member payment types rather than tickets alone.
- **Outstanding.** The "before" run of check 1, recording historical
  under-collection at the rates that were live, has **not** been done
  — it needs production database access. Historical under-collected
  commission is explicitly **not** to be recovered, so this is a
  record-keeping step, not a billing one.
- **Status.** `closed` (was `deferred (accepted)`; brought forward and
  fixed in Phase 2).
- **Commit references.** Defect introduced `e97c4ee` (22 Jul 2026);
  identified in the Commerce Integrity Review, 2 Jan 2027; remediated
  `7fd7755` (2 Jan 2027).

---

## F5 — Manual/complimentary grants are filed as test-mode regardless of environment

- **Description.** `_space_payment_options_routes.py:1694` hardcodes
  `stripe_mode="test"` on every manual/complimentary grant
  transaction.
- **Intended business rule.** `docs/deferred-record-offline-payment.md:54-58`
  names this exact defect for a sibling feature and says it *"must not
  repeat."*
- **Actual behaviour.** It repeated. `PaymentTransaction.stripe_mode`
  is a filter in six admin routes (`admin/routes.py:915,1110,1158,
  3147,3547,3691`) and in `reporting/eligibility.py:149`. In a
  live-mode platform, every grant made this way is invisible to live
  reporting, admin payment views and payout eligibility — the row
  exists specifically as "a $0 audit anchor" and is filed where the
  audit cannot see it.
- **Potential impact.** Administrative/reporting only. Gross is A$0,
  fee is 0, payout is `not_applicable` — no money is wrong.
- **Production reachability.** Reachable on every manual grant made
  while the platform runs in live mode. Not feature-flag gated.
- **Approved deferral.** Not deferred — scheduled for **Phase 3**,
  sequenced **after F9** (see below).
- **Release restrictions.** None beyond the general gate.
- **Closure evidence required.**
  - The one-line fix: `stripe_mode=settings.stripe_mode`.
  - A test (new, via F9's fixture) asserting a grant's `stripe_mode`
    matches the environment.
  - Reconciliation check 2 returns no *new* `test`-mode $0 rows after
    the fix ships; existing mislabelled rows are a separate,
    explicitly-approved backfill decision, not part of this fix.

### Remediation, Phase 3 — 2 Jan 2027 · `b04a4fe`

**Closed.** `stripe_mode=settings.stripe_mode` — the derivation every
other transaction-creating site in the codebase already uses.
Confirmed by test: access, allowances and the A$0 invariant hold
identically under a simulated live key; editing grant metadata and an
unrelated later grant never rewrite an already-recorded row's mode.

- **Historical records are untouched by construction.** The fix
  changes what NEW rows are stamped with; nothing in this change
  reads or rewrites a row already on disk. Identifying which
  historical rows are affected is a **read-only** question —
  `WHERE payment_provider = 'manual' AND stripe_mode = 'test'`
  — and any correction to them is an explicitly separate decision not
  authorised by this entry. Not inferred that a zero-amount historical
  row belongs in live mode merely because it is zero: a genuinely
  test-mode grant (made during a rehearsal, a demo, a support
  investigation) is zero for the same reason a live one is, and the
  amount alone cannot tell the two apart.
- **Status.** `closed`.
- **Commit references.** Identified in the Commerce Integrity Review,
  2 Jan 2027. Remediated `b04a4fe` (2 Jan 2027).

---

## F6 — A configurable deposit is never collected

- **Description.** `PaymentOptionSchedule.upfront_amount_cents` is
  accepted by the creator API and stored; nothing ever charges it.
- **Intended business rule.** A field a creator can set should either
  be honoured or rejected; it should not silently do nothing.
- **Actual behaviour, and why severity is downgraded.** The creator UI
  exposes no field for it (only direct API callers or legacy rows can
  set it), and the purchase preview already warns in plain language:
  *"upfront amount set, but it is not collected… Remove the upfront…"*
  (`lib/purchasePreview.ts:148-156`). The arrangement resolver reports
  it honestly as `unsupported_upfront_amount_cents` rather than
  echoing it back as fact.
- **Potential impact.** Misleading control only; no member is
  mischarged, because they are charged exactly what the schedule's
  instalments say.
- **Production reachability.** Low — requires a direct API call or a
  legacy row; not reachable through any current UI.
- **Approved deferral.** `deferred (accepted)` — approved 2 Jan 2027,
  lowest priority, scheduled for **Phase 3** after F9 → F5.
- **Release restrictions.** None.
- **Closure evidence required.** The creator API refuses a non-zero
  `upfront_amount_cents` with a 422 naming the reason, so the value
  cannot enter the system at all; a count of existing non-zero rows
  recorded (expected zero or a small handful) before the refusal
  ships.

### Remediation, Phase 3 — 2 Jan 2027 · `89948c0`

**Closed.** No longer deferred: brought forward into Phase 3 and
fixed.

`services.schedule_validation.reject_unsupported_upfront_amount`,
called from all six creation/update call sites across the three
creator surfaces (legacy Pathway route, generic Commerce schedule
route, Gathering-Series wrapper), independent of schedule type and
of publish status. `None` and `0` are accepted; any other value is
refused with 422.

- **A design mistake caught by its own test, not by inspection.** The
  first draft validated the schedule's *merged* post-update value
  unconditionally — matching the pattern the existing
  recurring-installments checks use for `status`. For THIS field that
  was wrong: it refused every unrelated edit (a rename, a note
  correction) to a row that already carried a legacy non-zero figure,
  directly against the approved outcome that legacy configurations
  may be corrected "without requiring unrelated changes" — and its
  necessary mirror, that an unrelated change must not be blocked by a
  value nobody touched. Fixed to validate only when the request
  itself sets the field.
- **Existing active agreements are not silently altered.** The check
  runs on the incoming payload before anything is persisted, never
  rewrites a stored value on its own, and a refused update leaves the
  whole row — not only the one field — exactly as it was. Confirmed
  by test.
- **The outstanding count has not been run.** "A count of existing
  non-zero rows... before the refusal ships" needs production
  database access. Read-only and unexecuted — see F5's closure for
  the identical dependency and the identical caution about inferring
  an environment from an amount.
- **Status.** `closed` (was `deferred (accepted)`; brought forward and
  fixed in Phase 3).
- **Commit references.** Identified in the Commerce Integrity Review,
  2 Jan 2027. Remediated `89948c0` (2 Jan 2027).

---

## F7 — Partial refunds never change booking or access state

- **Description.** A partially refunded Gathering ticket keeps the
  booking, the seat, and the access.
- **Assessment.** **Intentional business rule, not a defect.**
  Documented at `gathering_refund_reconciliation.py:24-30`: *"the
  member is still coming, and the creator has made a goodwill
  adjustment, not a cancellation."* Explicitly tested and pinned —
  `test_standalone_gathering_payment_options.py:1500`.
- **Action.** None. Recorded here only so a future review does not
  re-discover this as a defect. Worth stating explicitly in the World
  Builders Payments guide so creators understand a partial refund is a
  money-only act.
- **Status.** `closed` (by design — never open).
- **Commit references.** N/A — pre-existing, deliberate design.

---

## F8 — The bundle checkout webhook never reconciles the amount Stripe actually collected

- **Description.** `_handle_checkout_completed`
  (`webhooks/routes.py:736`) reads `metadata`, `payment_status` and
  `payment_intent` from the webhook payload and never reads
  `amount_total`. Every downstream figure (fee, earnings, transfer,
  reporting) is computed from the amount decided at session-create,
  never checked against what Stripe reports collecting.
- **Intended business rule.** Invariant 1: members are charged the
  correct amount, and the system should know it, not assume it.
- **Actual behaviour, by contrast.** The **gathering ticket** path
  does check — `webhooks/routes.py:579,610-612` raises
  `FulfilmentTerminal` when "the amount disagrees." The Payment Option
  path has no equivalent guard.
- **Why missed.** The test certifying this path end-to-end
  (`test_checkout_unified.py:783-791`) constructs the webhook payload
  with **no `amount_total` key at all**, so it cannot distinguish
  "verified" from "never looked."
- **Potential impact.** Financial — any drift between the session-create
  amount and the amount Stripe actually collects (a dashboard coupon,
  automatic tax, currency settlement) is silently absorbed into every
  downstream figure with no record that it happened.
  `processing_fee_reconciliation.py` is explicitly scoped to the
  processing fee only and cannot catch this.
- **Production reachability.** Reachable on every Payment Option
  (bundle) purchase. Not feature-flag gated.
- **Approved deferral.** Not deferred — scheduled for **Phase 2**,
  first in that phase (it mis-records money on every bundle purchase
  going forward, unlike F3 and F4 which are narrower).
- **Release restrictions.** None beyond the general gate; no test
  currently locks this in.
- **Closure evidence required.**
  - The Payment Option webhook applies the same `amount_total` guard
    the gathering path already uses.
  - `test_checkout_unified.py`'s end-to-end test updated to include
    `amount_total` and to assert a mismatch is refused.
  - Forms part of the Phase 4 end-to-end chain test design.

### Remediation, Phase 2 — 2 Jan 2027 · `2883cc6`, corrected `676b834`

**Closed.** Both checkout paths verify what Stripe actually collected,
from one shared function, and the row reports the money received.

| Closure evidence required | State |
|---|---|
| Payment Option path applies the same guard as the ticket path | **Done** |
| `test_checkout_unified.py` sends `amount_total` and a mismatch is refused | **Done** |
| Feeds the Phase 4 end-to-end chain design | Carried forward |

- **The comparison is shared, not copied.** Both paths call
  `payment_amount_verification.verify_collected_amount`; the ticket
  path's behaviour is unchanged and only its arithmetic moved.
- **Compared against the purchase snapshot**, already net of discount,
  never the creator's current catalogue price — re-deriving the
  expected figure would turn a creator's mid-checkout edit into a
  mismatch. Pinned by test.
- **Three outcomes, not two.** Match fulfils. A **missing** amount is
  not a mismatch: the record commits and the handler then raises, so
  the evidence survives and Stripe redelivers. Zero is a figure, not a
  missing value — conflating them is how a malformed payload comes to
  look like a free purchase.
- **Eleven test files were delivering webhook payloads with no
  `amount_total` at all**, including the end-to-end test this entry
  named. That is exactly why it "could not distinguish verified from
  never looked": the handler did not read the field and the tests did
  not send it.

#### Correction — 2 Jan 2027 · `676b834`

#### Deployment safeguards — 2 Jan 2027 · `7e5ae06`

Three gaps found during pre-deployment review of the correction above,
each fixed with a one-predicate or one-field change rather than a
redesign.

- **Refund ceiling on an unverified amount.** While
  `amount_unverifiable`, `gross_amount_cents` still holds the agreed
  (unconfirmed) figure, and `status` is already `succeeded` — nothing
  stopped a refund against it. Fixed in both places that decide
  refundability, which had drifted apart: `refund_eligibility` (the
  display flag) and `creator_refund_payment` (the endpoint's own
  inline copy, which does the actual enforcing). A confirmed
  `amount_mismatch` is deliberately still refundable — by then the row
  holds the collected figure, so refunding against it is accurate.
- **Currency distortion in platform-wide totals.** Every aggregate
  that read a blocked row as settled money now excludes it:
  `/payments/summary`, the platform overview, `/revenue/summary`, and
  revenue-by-creator. Correct independent of currency — the only way a
  confirmed non-AUD figure reaches `gross_amount_cents` is through the
  mismatch branch, and that branch is always blocked — so no currency
  grouping was needed. Each surface now also reports a
  `blocked_transactions_excluded` count, mirroring the existing
  `pending_payout` precedent which already excluded these rows.
- **Administrator resolution**, confirmed rather than re-argued: Grant
  Access cannot write `applied` without a genuine `apply_intent` call
  (F2's structural guard), the collected and agreed figures are both
  preserved, no redelivery can re-fulfil a recorded mismatch, and
  refund/payout eligibility read the same fields a resolution would
  change.
- 19 new tests, including driving the real `creator_refund_payment`
  endpoint directly rather than only its eligibility function.


The first implementation kept `gross_amount_cents` as the **agreed**
figure and put the collected one in `notes`. That was wrong, in the
half that matters.

Every surface reading that column reports *money received*: admin
revenue totals (five `sum()` queries filtering on `status ==
succeeded` and nothing else, so a blocked row is counted), Creator
Studio "Payments received", gross transaction volume, the member's own
notification — and the refundable ceiling in `refund_routes`, which is
`gross_amount_cents - refunded_amount_cents`. On an expected A$100
against a collected A$90 that ceiling permitted refunding ten dollars
Fresh Collective never received.

| Question | Amount used |
|---|---|
| World Management → Transactions | **collected** |
| Creator Studio → Payments received | **collected** |
| Gross transaction volume | **collected** |
| Financial reconciliation (check 1) | **collected** |
| Refund amounts and limits | **collected** |
| Member transactional communications | **collected** |
| Administrator resolution | **both** — collected on the row, agreed in the reason and in notes |

- **A confirmed mismatch writes the collected amount**, with the
  currency following it (a row must not state an amount in a currency
  it does not name) and the fee and creator earnings recomputed from
  it through F4's canonical function — left alone they would describe
  a payment that did not happen, and they are the figures that would
  be used if the purchase were later delivered.
- **The agreement is preserved as data**:
  `amount_mismatch:expected=1999AUD`, with a parser beside the
  builder, matching the existing `membership_ineligible:<detail>`
  pattern. `notes` carries the full sentence. History — never the
  amount of a payment.
- **Resolution is no longer "correct the snapshot and replay".** That
  description was in the Phase 2 report and a test asserted it; it
  silently overwrites historical evidence to make a mismatched payment
  look correct. The correction above also makes it *automatic* — with
  the collected figure on the row, the next delivery compares that
  amount against itself and fulfils, completing a purchase at a price
  nobody agreed to. So a confirmed mismatch is now **refused outright
  by the webhook**, however many redeliveries arrive. Resolution is
  deliberately outside it: refund in Stripe, or deliver through the
  existing Grant Access flow, which writes `applied` only after really
  creating the entitlements.
- **The two states stay distinct.** `amount_unverifiable` is not
  caught by that guard — a redelivery is exactly what resolves it —
  and leaves the amounts untouched, because inventing a figure is
  worse than carrying the agreed one through a retry.
- **Currency mismatch and reporting.** The row records the currency
  received, so it is accurate and falls outside AUD payout queries by
  construction; it is blocked besides. **Known limitation,
  pre-existing and not introduced here:** the admin revenue sums do
  not group by currency, so a non-AUD row would be added into an AUD
  total. Near-unreachable — a Checkout Session's currency is fixed at
  creation — and fixing multi-currency aggregation is outside this
  phase.
- **Payout protection**, confirmed by test for *both* states:
  ineligible for entitlement fulfilment, manual payout batches,
  Connect transfers, and the transfer sweeper's own claim query.
- **Retries** create no duplicate transaction — the handler looks its
  row up and never creates one — and verification is asserted to run
  *before* `apply_intent`, since a check afterwards verifies the price
  of something already delivered.
- **Administrator visibility**, in the existing Transactions interface
  and with no separate system: a mismatch reads *"Collected amount
  differs from the agreed AUD 19.99"* in the attention hue, with a
  tooltip stating a redelivery will not fix it; an unverifiable amount
  reads *"Amount not yet verified — awaiting a complete Stripe
  delivery"* and is explicitly not a decision. Both reachable through
  the existing Blocked filter.
- **Not done, and a migration:** a dedicated column for the agreed
  amount would be a cleaner long-term home than a reason suffix.
  Reported rather than built.
- **Status.** `closed`.
- **Commit references.** Identified in the Commerce Integrity Review,
  2 Jan 2027. Remediated `2883cc6`, corrected `676b834` (2 Jan 2027).

---

## F9 — The manual-grant endpoint has zero backend tests

- **Description.** `POST /api/creator/spaces/{slug}/commerce/manual-grant`
  and its siblings (`edit_manual_grant_metadata`,
  `cancel_manual_grant`) have no backend tests at all — confirmed by
  grep across the entire test suite for the route, its handlers and
  its request/response schemas.
- **Intended business rule.** Invariant 7: every creator-facing
  payment mechanism should have test coverage proportionate to being
  a production, money-adjacent endpoint.
- **Actual behaviour.** The endpoint is live — Creator Studio's Access
  page calls it directly — with no test exercising it. This is *why*
  F5 exists: the `stripe_mode="test"` literal sits two lines below
  `payout_status=not_applicable` in a constructor no test has ever
  run.
- **Potential impact.** Coverage gap, not a financial defect in
  itself — but it is the reason F5 went unnoticed and the reason any
  future change to this endpoint ships unverified.
- **Production reachability.** N/A — this is a test-coverage finding.
- **Approved deferral.** Not deferred — scheduled for **Phase 3**,
  immediately **before** F5, since its fixture is the vehicle that
  proves F5's fix.
- **Release restrictions.** Any change to the manual-grant route
  should not ship without at least the baseline test below.
- **Closure evidence required.** Route-level tests covering: a
  successful grant and its ledger row shape (including
  `assert txn.stripe_mode == settings.stripe_mode`, closing F5 in the
  same pass); duplicate-grant refusal; archived-Option refusal; the
  edit and cancel siblings.

### Remediation, Phase 3 — 2 Jan 2027 · `b04a4fe`

**Closed.** 40 route-level tests against real database rows, covering
every bullet this entry named plus the items added to the Phase 3
brief: cross-Collective isolation, historical attendance/booking
integrity on cancellation, failed-operation/safe-retry behaviour, and
explicit proof that complimentary grants cannot reach Stripe, cannot
create a payout obligation, and are excluded from both the creator's
own Payments received list and the admin per-creator revenue query.

One finding recorded rather than silently fixed: a **draft** Payment
Option is currently grantable through this endpoint — the route
refuses only `archived` explicitly, with no additional check for
`draft`. Pinned as the documented existing behaviour; introducing a
new restriction here was outside this phase's scope (coverage for the
existing mechanism, not a new product decision) and is left for a
future pass if a creator-facing need for it emerges.

- **Status.** `closed`.
- **Commit references.** Identified in the Commerce Integrity Review,
  2 Jan 2027. Remediated `b04a4fe` (2 Jan 2027).

---

## Phase 1 closure status — 2 Jan 2027

Four distinct things, kept apart on purpose. The first three are
established; the fourth is not, and no amount of the first three
substitutes for it.

| | F1 | F2 |
|---|---|---|
| **Implemented** | yes — `51852bf`, `14f1043` | yes — `715cd54`, `750f81c`, `9352a5c`, `59b78d6`, `84b3820` |
| **Behaviourally verified** | yes — 38 tests | yes — 29 unit + 9 committed-DB integration + 24 admin |
| **Deployed** | pushed `5de0889` → `main` and `release/stage5a-a`, 2 Jan 2027 00:51:56 UTC | same commit |
| **Production verification** | **pending** — see below | **pending** — see below |

- **Regression.** Full backend suite identical to the `40990a9`
  baseline (10 failures, same names, same clock mechanism). Frontend
  5508 tests, build clean, lint unchanged at the documented 91/47.
- **No migration. No configuration change.** `git diff 40990a9..HEAD`
  touches neither `backend/alembic/` nor `render.yaml` nor
  `app/core/config.py`.
- **No FC-API-12 work reintroduced.** `pool_telemetry.py` and its test
  are absent from the tree, and the diff against `dc0e33f` for
  `app/db.py`, `app/core/`, `comms/providers/resend.py` and the
  frontend proxy is empty.
- **Deployment evidence so far is availability, not behaviour.** Both
  services answered every probe identically before and after the push
  (`/`, `/spaces/embody`, `/api/spaces/embody`,
  `/api/spaces/embody/gathering-series`, and 401 on the two
  authenticated routes). That establishes no regression. It does
  **not** establish that the new code is running: every Phase 1
  change sits behind authentication, so there is no unauthenticated
  observable, and a changed bundle would prove only that some rebuild
  happened.
- **Production verification outstanding** — the authenticated checks
  listed for the operator, and confirmation of the running commit in
  the Render Dashboard. Until those are done, no production financial
  outcome here is verified.

---

## Phase 3 verification — the EMBODY refund action

2 Jan 2027, investigated rather than fixed, no code change authorised
or made.

A creator reported every historical EMBODY transaction missing its
Refund action in Creator Studio → Payments received, raised alongside
the question of whether Phase 2's `amount_unverifiable` guard was
responsible.

**Ruled out by code inspection.** That guard fires only inside the
mismatch branch of `_handle_checkout_completed`, which an
already-`applied` transaction can never re-enter — the idempotency
check above it returns immediately. A historical, long-fulfilled
purchase was never touched by it and cannot be touched by it now.
`git diff` across every Phase 2 commit confirms `_payout_gate_action`
and the `payout_status`/`payout_model` logic it reads were never
modified — the only change to `creator_refund_payment` in this phase
is the new, narrowly-scoped `amount_unverifiable` early-return, pinned
separately in `test_collected_amount_verification.py` as
`TestTheGuardDoesNotSuppressOrdinaryRefunds`.

**Most likely cause, pre-existing and unrelated to any Phase 1/2/3
work:** `payout_settled` (`refund_eligibility` refuses outright for a
non-admin viewer once `payout_status == paid`) or `payout_not_
applicable` — both existing, unchanged refusal reasons, both already
surfaced to the creator via the `refund_blocked_reason` tooltip on the
"Refund unavailable" label next to the row. Series completion is not
a direct code dependency anywhere in the gate; the correlation is
timing — a finished term's revenue has usually already been through a
manual payout batch by the time the term ends.

**Closure:** no code change. Checkable without database access by
hovering the tooltip on an affected EMBODY row.

---

## Testing improvements

Not commerce risks. Recorded here because they were found while
closing one and would otherwise be forgotten.

### T1 — `test_quiet_hours_do_not_defer_a_password_reset` is clock-edge flaky

- **What happens.** The test sets a quiet-hours window of 00:00–23:59
  and asserts an optional notification is deferred inside it. That
  window excludes one minute of the day, so a run that reaches this
  test between 23:59 and 00:00 UTC fails. Observed once during Phase 1
  and not reproducible a few minutes later; the full suite was
  re-run at 00:29 UTC and matched the `40990a9` baseline exactly.
- **Why it is not a Phase 1 regression.** Nothing in Phase 1 touches
  quiet hours, delivery pacing, or this test. The mechanism is the
  test's own window arithmetic and the wall clock at the moment the
  file is reached — which varies with suite ordering and duration.
- **Suggested fix.** Freeze the clock for the test, or use a window
  that cannot exclude the current instant. Not done here: the release
  instruction was not to fix unrelated tests, and the failure mode is
  a false red rather than a missed defect.
- **Status.** `open, deferred`.

---

## P4-1 — One-time membership substituted the agreed amount when Stripe reported none

**Material. Found in Phase 4. Remediated in Phase 4 — see below.**

- **Description.** `webhooks/collective_membership_handlers.py:348-349`
  builds the activation call as
  `amount_cents=int(obj.get("amount_total") or row.amount_cents)` and
  `currency=(obj.get("currency") or row.currency or "AUD").upper()`.
  When Stripe reports no `amount_total`, the **agreed** figure is
  substituted and then handed to `record_membership_payment`, which
  verifies by comparing it to `subscription.amount_cents` — the same
  number. The comparison passes vacuously and the ledger records an
  unconfirmed amount as though the provider had confirmed it.
- **Intended business rule.** The one F8 was given verbatim: *"Do not
  silently substitute either the current catalog price or an
  unverified expected amount for the actual amount paid."* F8 gave
  that situation its own reason code (`amount_unverifiable`) and a
  retry, rather than tolerating it.
- **Actual behaviour, by contrast.** The guard itself is sound — a
  genuinely different figure raises `AmountMismatch`, asserted in
  `test_phase4_commerce_assurance.py`. And the **recurring** invoice
  route is unaffected: it reads
  `obj.get("amount_paid") or obj.get("total") or 0`, so a missing
  amount becomes `0`, fails the comparison, and raises. Only the
  one-time route substitutes the agreement.
- **Potential impact.** Administrative/evidential rather than
  financial in the ordinary case: Stripe charges what its Price says,
  so the member is not mischarged, and the recorded figure equals the
  agreement. What is lost is the *verification* — the ledger cannot
  distinguish "Stripe confirmed A$25.00" from "Stripe told us nothing
  and we wrote A$25.00". If a Price were edited underneath the
  agreement, or the wrong agreement resolved, this is the check that
  would have caught it.
- **Production reachability.** Requires a `checkout.session.completed`
  for a `paid_one_time` Collective membership with `amount_total`
  absent or zero. Same precondition as F8's `amount_unverifiable`
  case, which was judged worth handling. `PAID_COLLECTIVE_MEMBERSHIP
  _ENABLED` is on, so the path is live; a genuinely missing
  `amount_total` on a completed Session is uncommon.
- **Proposed proportionate remedy** (not implemented — needs
  approval). Mirror what the recurring route already does and what F8
  established: pass the provider figure through without substituting,
  and let the existing `AmountMismatch` guard fire. Where F8's
  richer treatment is wanted, the `amount_unverifiable` distinction
  and its retry already exist and could be reused rather than
  rebuilt. Either way it is a small change to two expressions plus
  tests; no migration, no new mechanism.
- **Defect-documenting tests to replace during remediation.**
  `tests/test_phase4_commerce_assurance.py` —
  `TestP4_1_OneTimeMembershipSubstitutesTheExpectedAmount`, whose
  three tests are named `..._see_P4_1` precisely so they are not read
  as requirements.

### Remediation — 2 Jan 2027 · `04bf537`

**Closed.** The substitution is removed; the provider's own figures are
passed through and classified by F8's shared
`verify_collected_amount`, so "zero is a figure, missing is not" is
decided once for all three payment surfaces.

| Approved outcome | State |
|---|---|
| A matching amount proceeds normally | **Done** |
| A mismatched amount continues to be refused | **Done** — `AmountMismatch`, unchanged |
| A missing amount remains unverified | **Done** — `UnverifiedPaymentAmount` |
| Explicit zero distinguished from missing | **Done** — zero is a mismatch, not unverified |
| No membership, entitlement, record or payout on an unverified payment | **Done** |
| A subsequent valid delivery recovers | **Done** |
| Duplicate deliveries idempotent | **Done** — unchanged, keyed on Session id |
| No automatic refund or further charge | **Done** |

- **The guard was never weak**, which is why the fix is two
  expressions. A genuinely different figure always raised; the
  substitution meant the guard was never shown a different figure.
- **`UnverifiedPaymentAmount` is deliberately not an
  `AmountMismatch`.** A mismatch says two known figures disagree and
  needs a person; this is the absence of one of them and needs a
  redelivery. It is a named exception, not an accidental `int(None)`
  TypeError, and recovery is the existing `_commits` rollback-and-
  re-raise rather than anything new.
- **A missing currency beside a real amount stays a mismatch.** Money
  demonstrably arrived and we cannot confirm which money, so the blank
  must not be filled in from the agreement — precisely what the old
  fallback did.
- **Recurring route untouched**, and confirmed so rather than assumed:
  its `or 0` fallback never substituted the agreement, so it never had
  this defect. No direct dependency required expanding the change.
- **Defence in depth:** `record_membership_payment` also refuses a
  `None` amount with the same named error, so a future caller cannot
  reintroduce the substitution by relying on a default.
- **26 behavioural tests** against really-committed rows — required,
  not preferred: the safeguard under test *is* a rollback, which the
  savepoint fixture cannot observe honestly. **Mutation-verified**:
  restoring the substitution breaks six of them.
- **Defect-documenting tests replaced** in the same commit, per the
  checklist rule.

#### Operational discovery — how an unresolved payment is found

Asked at closure, and the right question: the remediation deliberately
writes **no transaction** when the amount cannot be verified, so
nothing that keys on a settled transaction can find it. Confirmed
below that it is nonetheless not invisible, through mechanisms that
already existed.

**Primary: the membership recovery sweep.**
`services/collective_membership_recovery.py`, running inside
`reconcile_collective_memberships` — cron `fc-collective-membership-
reconciler`, `*/15 * * * *` (`render.yaml:934`). It keys on the
**pending agreement**, not on a transaction, which is exactly the right
anchor for this failure mode: its candidate query is every
`CollectiveMembership` in `pending` older than a 10-minute settling
window. The P4-1 unverified case leaves precisely that.

It then reads the authoritative object from Stripe —
`PaymentIntent.status == 'succeeded'` for a one-off, using
`amount_received`/`amount` — which is the very figure the webhook
could not see. So the amount *is* verified on recovery, from Stripe's
own object rather than from the agreement. Recovery proceeds only when
all six identities agree: agreement id, customer, Collective, amount,
currency and mode. A mismatch on any of them is reported and left
alone. The module is read-only at Stripe and records locally through
the same fulfilment functions a webhook uses, which is what makes it
safe on a timer.

This mechanism exists because of the 19 November incident — a card
debited A$5.99 against an agreement that stayed `pending`. P4-1's
failure mode is the same shape, which is why the net was already
underneath it.

**Secondary: Mother World attention lines.** Once a transaction does
exist, `collective_membership_watch.paid_but_unfulfilled` surfaces a
`pending` agreement carrying a succeeded membership payment, rendered
on the admin overview via `membership_money_outstanding`
(`admin/routes.py:1784`). Derived on read, so an item disappears when
the problem is fixed and no flag needs clearing. The reconciler also
reports `recovery_needs_attention`, which is the counter an alert
should key on.

**Tertiary: Stripe's own delivery log.** A handler that raises answers
non-2xx, so the event shows as a failed delivery in the Stripe
Dashboard with its retry history — independent of any Fresh Collective
state.

**Limitations, stated plainly:**

- **No `webhook_events` row.** The one-time branch is dispatched
  directly (`webhooks/routes.py:145`) rather than through
  `process_webhook_event`, so a persistently failing delivery leaves no
  local idempotency-ledger row with a `failed` outcome. The other
  branches in the same dispatcher do use it. Not a gap in *discovery* —
  the recovery sweep and the Stripe log both cover it — but it does
  mean the local ledger is not the place to look.
- **A 10-minute floor before the sweep sees it.** By design: the
  window exists so a normal in-flight checkout is not treated as
  stuck.
- **`paid_but_unfulfilled` cannot see it before recovery runs**, since
  no transaction exists yet. The recovery sweep is the mechanism for
  that interval, not the watch.

No new recovery system was built, and none is proposed. Recorded here
so the reasoning is not re-derived.

- **Status.** `closed`.
- **Commit references.** Identified in Phase 4, 2 Jan 2027
  (`d5ee5b0`); remediated `04bf537` (2 Jan 2027); operational discovery
  documented `3a39a92`+ (2 Jan 2027).

---

## Resolved in Phase 4 — carried-forward assurance questions

All four closed by execution rather than inspection; see
`tests/test_phase4_commerce_assurance.py`.

- **Non-AUD resolution (4a).** The fulfilment exclusion survives all
  three resolution paths — redelivery (refused), full refund (does not
  clear the block, verified), and manual delivery (separate A$0 row).
  The set of files that can mark a transaction delivered is pinned
  with the reason each is safe.
- **Draft Payment Option grantability (4b).** Authorised creators only;
  **not purchasable by anyone**, because member checkout refuses
  anything not `published`. Behaviour preserved per approval.
- **Legacy upfront configurations (4c).** Nine schedule construction
  sites; three payload-driven and guarded, six internal builders that
  never write the field. No remaining route can introduce an
  unsupported obligation.
- **Membership removal coverage (4d).** Four paths. Creator removal
  cancels; voluntary departure refuses; admin `revoke_purchase` 409s
  on a plan-anchored transaction (intentional policy, not an
  omission); the auto-role sweep is scoped away from purchased
  memberships. No material risk of continuing collection for
  withdrawn access was identified.

---

## Carried forward to Phase 4

- ~~**Confirm that resolving a non-AUD blocked transaction cannot
  cause its amount to be combined incorrectly with AUD financial
  aggregates.**~~ **Resolved in Phase 4** — see above. Retained here
  for the reasoning trail.
  Context: Phase 2's currency-distortion safeguard (F8) excludes a
  `blocked` row from every revenue aggregate outright, which is why
  no currency-grouping logic exists today. The open question for
  Phase 4 is the *other* side of that — once an administrator
  resolves a non-AUD mismatch (by delivering the purchase or
  otherwise un-blocking it), does it re-enter an AUD-only aggregate
  correctly, or does resolution itself need a currency check the
  exclusion never required.

---

## Operational reconciliation checklist

For whoever holds production database access. Every query in
§Reconciliation checks below is **read-only**; none modifies a record
and none initiates financial recovery. Run them from the Render shell
against `fc-db`.

### Run now — no further commerce activity needed

| Check | What it answers | Expected | Investigate if |
|---|---|---|---|
| **5** — commercial eligibility | Which Collectives can take paid checkout | Every selling Collective shows `eligible` | Any actively-selling Collective shows `BLOCKED 409` or `BLOCKED 403` |
| **2** — grant environment (F5) | Manual grants filed in the wrong mode | `post-remediation` rows are `live` on a live platform | A `post-remediation` + `test` row appears (the fix is not in effect). `historical (pre-F5)` + `test` is the known population — **do not correct it** |
| **4** — removal/live-plan candidates (F1) | Plans still live for removed members | Zero rows | Any row — check that plan in Stripe by hand before acting |
| **F2** — collected, never delivered | Money taken with nothing delivered | Zero rows | Any row; read `fulfilment_blocked_reason` first, the four reasons need different responses |

Substitute `:f5_deployed_at` with the UTC time `93498aa` went Live —
not the commit time.

### Run after a comparison window

These need post-deployment commerce activity before they mean
anything. There is no need to manufacture transactions or wait
indefinitely; run them when activity has naturally occurred.

| Check | Timing | Expected | Investigate if |
|---|---|---|---|
| **1** — fee rounding (F4) | After the first paid Gathering ticket sells on a non-zero-fee plan | `disagreeing_rows = 0` for everything created after `7fd7755` deployed | Any disagreement on a post-fix row, or on a transaction type other than `gathering_ticket_purchase`. A negative `difference_cents` on **old** ticket rows is the known historical floor under-collection — **not to be recovered** |
| **3** — refunded bundles holding a seat (F3) | After the first full refund of a bundle containing a future Gathering | Zero rows when filtered to post-`bca7f30` | Any post-remediation row |

Run Check 3 both unfiltered and filtered: unfiltered establishes any
pre-existing backlog, filtered establishes whether anything new has
appeared. A count that mixes the two cannot tell a regression from
history.

### Suggested cadence

- **Once, now** — the four immediate checks, to establish the opening
  position.
- **After the next commerce release** — Checks 5 and F2, which are the
  two most sensitive to a regression.
- **Monthly, or after any commerce feature-flag flip** — all six.
  Gate B in the checklist already requires the relevant checks before
  and after a flip; this is the standing version of the same habit.

### Exceptions that need a person, not a retry

- `fulfilment_blocked_reason = 'amount_mismatch:expected=…'` — Stripe
  collected something other than what was agreed. A redelivery is
  **refused by design**; resolve by refunding in Stripe or delivering
  deliberately through Grant Access.
- `membership_ineligible:*` — somebody must choose between readmitting
  the buyer and cancelling their plan.
- `plan_cancelled_late_invoice` — purely a money question; the plan
  has ended.
- `amount_unverifiable` — **not** one of these. It resolves itself on
  the next complete delivery; only investigate if it persists.

### Where this is maintained

- **Queries and expected results** — `docs/deferred-commerce-risks.md`
  §Reconciliation checks (this file).
- **Release gates** — `docs/commerce-integrity-checklist.md`.
- **Binding reference** — `CLAUDE.md`, *Safety → Payments and
  entitlements*.

---

## Programme closure — Commerce Integrity remediation

Closed 2 January 2027. Opened from the Commerce Integrity Review after
enabling every commerce feature flag surfaced nine findings a green
test suite had not caught. One further finding (P4-1) was added and
closed during final assurance.

### The four states, kept apart

These are different claims and the distinction is load-bearing. A
green suite is not a deployment; a deployment is not a production
financial verification.

| | Meaning | Status |
|---|---|---|
| **Implemented** | The code change exists locally | F1–F9, P4-1: complete |
| **Behaviourally verified** | Executed tests assert the stored financial and access outcome | F1–F9, P4-1: complete |
| **Deployed** | Running in production | **All of F1–F9 and P4-1**, at `958c548` (pushed 2 Jan 2027 05:57 UTC) |
| **Production financially verified** | Reconciliation run against production data | **Outstanding for all** — see the operational checklist |

### Final status

| | Finding | Outcome |
|---|---|---|
| F1 | Creator removal did not stop a live plan | Closed — `51852bf`, policy revised `14f1043` |
| F2 | Blocked first invoice left the schedule collecting | Closed — `715cd54`, `750f81c`, `9352a5c`, `59b78d6`, `84b3820` |
| F3 | Refunded bundle "did not" release its seat | Closed — **finding was inaccurate**; mechanism worked since `6a62d8d` (8 Nov 2026). Coverage added `72b4d99` |
| F4 | Platform fee floored on one path of seven | Closed — `7fd7755` |
| F5 | Manual grants filed as test-mode regardless | Closed — `b04a4fe` |
| F6 | Unsupported upfront payment accepted | Closed — `89948c0` |
| F7 | Partial refunds preserve access | Closed by design — never open, deliberately unchanged |
| F8 | Collected amount never verified on the bundle path | Closed — `2883cc6`, corrected `676b834`, safeguards `7e5ae06` |
| F9 | Manual-grant endpoint had zero tests | Closed — `b04a4fe` |
| P4-1 | One-time membership substituted the agreed amount | Closed — `04bf537`, deployed in `958c548` |

Two of the ten were not what the review described. F3's mechanism was
already correct and deployed; P4-1 was found only because Phase 4
traced the paths rather than re-reading them. Both are recorded as
what actually happened.

### Accepted deferrals, retained

- **T1** — `test_quiet_hours_do_not_defer_a_password_reset` is
  clock-edge flaky (its own 00:00–23:59 window excludes one minute of
  the day). A false red, not a missed defect. Deliberately unfixed.
- **Multi-currency revenue aggregation** — the admin revenue sums do
  not group by currency. Pre-existing, not introduced by this
  programme, and protected today because the only way a non-AUD figure
  reaches `gross_amount_cents` is F8's mismatch branch, which is always
  `blocked` and therefore excluded from every aggregate (verified in
  Phase 4 across all three resolution paths). Genuine grouping is a
  reporting change outside scope.
- **Draft Payment Option grantability** — confirmed intentional and
  safe: authorised creators only, never purchasable by the public.
- **A dedicated column for F8's agreed amount** — the reason-suffix
  encoding works; a column would be cleaner. Needs a migration.
- **Historical records** — no backfill, repricing or retrospective
  correction anywhere in Phases 0–4, by instruction.

### Formal closure

**The Commerce Integrity remediation programme is closed as an
engineering workstream, 2 January 2027.** Final release `958c548`, on
`main` and `release/stage5a-a`.

Nothing remains to implement. What remains is operational:

- **Production financial verification has not been done for any
  finding**, and is the one state the programme could not reach
  itself — it needs production database access and, for two checks, a
  window of real commerce activity. That is not a defect in the
  remediation; it is the boundary between engineering and operations,
  and it is stated here rather than quietly dropped.
- **Reconciliation is now a release and monitoring responsibility**,
  not an open development task. §Operational reconciliation checklist
  above names what to run, when, what to expect, and which exceptions
  need a person.
- **`docs/commerce-integrity-checklist.md` stays open.** It is the
  standing release gate for any change touching payments,
  memberships, entitlements, refunds or payouts, and outlives the
  programme that produced it.

### Outstanding operational checks, with timing

| Check | When | Blocking? |
|---|---|---|
| 5 — commercial eligibility | Now | No |
| 2 — grant environment (F5) | Now | No |
| 4 — removal/live-plan (F1) | Now | No |
| F2 — collected, never delivered | Now | No |
| 1 — fee rounding (F4) | After a ticket sells on a non-zero-fee plan | No |
| 3 — refunded bundles (F3) | After a full bundle refund with a future Gathering | No |

None is a launch blocker. The four "now" checks establish the opening
position and are worth running once; the two windowed checks confirm
no regression once the relevant activity has naturally occurred.

---

## Reconciliation checks

Read-only. Every query returns counts, aggregates, or row identifiers
only — no personal data (no names, no emails, no per-member amounts
beyond what is needed to locate the row). Run by hand at each
commerce-relevant release; proportionate to one selling creator. All
six validated against the local schema for syntax and shape; **local
results are never evidence about production.**

### Check 5 — commercially eligible Creator Plan (run first; F1/F2 precondition)

Checks eligibility, not merely the presence of a subscription row —
both `community` (forbids paid offers by code, not by database value)
and a missing/lapsed subscription are surfaced.

```sql
SELECT s.slug AS collective,
       COALESCE(cp.slug, '(none)')                    AS plan_slug,
       COALESCE(cs.status::text, '(no subscription)') AS sub_status,
       CASE
         WHEN cs.id IS NULL         THEN 'BLOCKED 409 - no active subscription'
         WHEN cp.slug = 'community' THEN 'BLOCKED 403 - plan forbids paid offers'
         ELSE 'eligible'
       END AS paid_checkout
  FROM spaces s
  LEFT JOIN creator_subscriptions cs
         ON cs.user_id = s.creator_id
        AND cs.status IN ('active','trialing','past_due')
  LEFT JOIN creator_plans cp ON cp.id = cs.creator_plan_id
 WHERE s.creator_id IS NOT NULL
 ORDER BY 4, 1;
```

### Check 1 — fee rounding, exact since F4

**Read-only, and diagnostic only.** Historical under-collected
commission is explicitly not recovered; this check exists to confirm
the divergence stopped, not to produce a bill.

Revised 2 Jan 2027. The earlier version compared against PostgreSQL's
`round()`, which rounds **half away from zero**, while the application
rounds **half to even** — so the two disagreed at exactly the amounts a
rounding check is for. It compensated by counting whether a tie was
even reachable (`rounding_ties_present = 0` meant the comparison was
exact), which was honest but left the check unable to say anything
precise the day a tie-prone rate was introduced.

It now computes half-to-even in SQL directly, so the comparison is
exact at every rate. The tie count is kept as a diagnostic: it says
how much of the data the old form could have judged.

```sql
WITH t AS (
  SELECT id,
         transaction_type,
         currency,
         fulfilment_status,
         gross_amount_cents        AS g,
         platform_fee_basis_points AS b,
         platform_fee_cents        AS f
    FROM payment_transactions
   WHERE status IN ('succeeded','partially_refunded')
     AND platform_fee_basis_points IS NOT NULL
), e AS (
  SELECT t.*,
         -- gross x bps / 10000, rounded half to EVEN, in integer cents.
         -- Mirrors services/platform_fee.platform_fee_cents exactly.
         ((g*b) / 10000)
           + CASE
               WHEN ((g*b) % 10000) * 2 > 10000 THEN 1
               WHEN ((g*b) % 10000) * 2 < 10000 THEN 0
               ELSE ((g*b) / 10000) % 2          -- 1 when odd, 0 when even
             END AS expected_fee
    FROM t
)
SELECT transaction_type,
       currency,
       count(*)                                          AS txns,
       count(*) FILTER (WHERE fulfilment_status = 'blocked')
                                                         AS blocked_rows,
       count(*) FILTER (WHERE (g*b) % 10000 = 5000)      AS rounding_ties,
       count(*) FILTER (WHERE f <> expected_fee)         AS disagreeing_rows,
       COALESCE(sum(f), 0)                               AS fee_charged,
       COALESCE(sum(expected_fee), 0)                    AS fee_expected,
       COALESCE(sum(expected_fee), 0) - COALESCE(sum(f), 0)
                                                         AS difference_cents
  FROM e
 GROUP BY transaction_type, currency
 ORDER BY transaction_type, currency;
```

**Grouped by currency since Phase 4.** The fee arithmetic itself is
currency-agnostic — `gross × bps / 10000` holds in any currency — so
`disagreeing_rows` was always correct per row. The *sum* columns were
not: since F8, a confirmed amount mismatch can write a non-AUD row
(it records the amount actually collected, in the currency actually
collected), and summing that into an AUD `fee_charged` would add two
currencies as one number. Grouping fixes it without any conversion.

`blocked_rows` is reported alongside for the same reason: those rows
are excluded from every revenue aggregate in the application, so a
reconciliation that silently included them would not match what World
Management shows.

**How to read it.** `disagreeing_rows` should be zero for every row
created after F4 ships. A non-zero count against
`gathering_ticket_purchase` with a **negative** `difference_cents` is
the historical floor-division under-collection and is expected on old
rows — a cent per ticket whose exact fee landed above `.5`. Any
disagreement on a row created *after* the fix, or on any other
transaction type, is a new defect.

Now covers every member payment type rather than tickets alone. That
was the right scope when only the ticket path was suspect; with all
seven call sites collapsed into one function, the check's job is to
confirm they agree.

### Check 2 — manual grants filed in the wrong mode (F5)

**Revised Phase 4.** The original form selected on
`gross_amount_cents = 0 AND payout_status = 'not_applicable'`, which
is a *proxy* for "manual grant" and catches more than it should — a
free (A$0) purchase through the ordinary checkout path matches both
conditions exactly. It also had no way to tell a pre-F5 historical row
from a post-F5 regression, which is the one distinction F5's closure
actually needs.

It now selects on `payment_provider = 'manual'`, which is the real
discriminator (set by the grant route itself and asserted in
`test_manual_grant_access.py`), and splits on the deployment boundary.

Replace `:f5_deployed_at` with the UTC timestamp at which `93498aa`
went Live in Render — not the commit time. F5 shipped in `b04a4fe`
within that release.

```sql
SELECT stripe_mode,
       CASE WHEN created_at < :f5_deployed_at
            THEN 'historical (pre-F5)'
            ELSE 'post-remediation'
       END                                    AS era,
       count(*)                               AS n,
       min(created_at)                        AS earliest,
       max(created_at)                        AS latest
  FROM payment_transactions
 WHERE payment_provider = 'manual'
 GROUP BY stripe_mode, era
 ORDER BY era, stripe_mode;
```

**How to read it.**

* `post-remediation` + `stripe_mode = 'live'` on a live platform is the
  expected result, and is what closes F5.
* `post-remediation` + `stripe_mode = 'test'` on a live platform is a
  regression — the fix is not in effect.
* `historical (pre-F5)` + `stripe_mode = 'test'` is the known
  population, expected and **not** to be corrected. A row there is not
  evidence it belongs in live mode: a grant genuinely made during a
  rehearsal or a support investigation is test-mode for the same
  reason a live one is live-mode, and the A$0 amount cannot tell them
  apart. Any correction needs separate approval and independent
  evidence of the original environment, per F5's closure.

### Check 3 — fully refunded bundles still holding a seat (F3)

Restricted to **full** refunds only — `refunded_amount_cents >=
gross_amount_cents` — and future events only, so a partially refunded
booking (F7, intentional) never appears here.

```sql
SELECT count(DISTINCT b.id) AS stuck_seats
  FROM payment_transactions t
  JOIN event_bookings b ON b.payment_transaction_id = t.id
  JOIN events e ON e.id = b.event_id
 WHERE t.transaction_type = 'member_payment_option_purchase'
   AND t.status = 'refunded'
   AND t.refunded_amount_cents >= t.gross_amount_cents
   AND b.status = 'confirmed'
   AND e.starts_at > now();
```

**Historical vs regression.** Add
`AND t.created_at >= :phase2_deployed_at` (the UTC time `bca7f30` went
Live) to restrict this to post-remediation rows, which is what F3's
closure evidence asks for. Without it the count mixes any pre-existing
stuck seat into the same number, and a genuine regression would be
indistinguishable from history. Run it both ways: unfiltered
establishes the backlog, filtered establishes whether anything new has
appeared.

### Check 4 — removal/live-plan candidates (F1)

Returns **candidates to investigate**, not a count of confirmed harm —
a local plan status does not by itself prove Stripe is still charging
(the schedule may have completed or been cancelled directly in the
Dashboard). Carries the fields needed to check Stripe by hand.

```sql
SELECT p.id AS plan_id, p.status AS local_plan_status,
       (p.provider_subscription_schedule_id IS NOT NULL) AS has_provider_schedule,
       p.installments_paid, p.installments_expected,
       m.status AS membership_status
  FROM purchase_plans p
  JOIN space_memberships m
    ON m.user_id = p.member_user_id AND m.space_id = p.space_id
 WHERE p.status IN ('pending_setup','active','payment_problem','suspended')
   AND m.status = 'removed'
 ORDER BY p.created_at;
```

### Check F2 — money collected, access never delivered

New check, added for F2. Every row is money taken with nothing
delivered; `created_at` is the ageing signal and `plan_status` shows
whether the schedule is still live.

**Revised Phase 4** to carry the two fields the row's meaning now
depends on, and to stop hiding refund-resolved rows.

```sql
SELECT t.id,
       t.transaction_type,
       t.currency,
       t.gross_amount_cents,
       t.refunded_amount_cents,
       t.status                      AS payment_status,
       t.fulfilment_blocked_reason,
       t.created_at,
       p.id                          AS plan_id,
       p.status                      AS plan_status
  FROM payment_transactions t
  LEFT JOIN purchase_plans p ON p.id = t.purchase_plan_id
 WHERE t.fulfilment_status = 'blocked'
   AND t.status IN ('succeeded','partially_refunded','refunded')
 ORDER BY t.created_at;
```

**What changed and why.**

* **`fulfilment_blocked_reason`** — since F8 there are reasons that
  need opposite responses. `amount_mismatch:expected=…` needs a
  person; `amount_unverifiable` resolves itself on the next
  redelivery; `membership_ineligible:*` needs a readmission or
  cancellation decision; `plan_cancelled_late_invoice` is purely a
  money question. Without this column every one of them looks the
  same.
* **`currency`** — a confirmed amount mismatch records the currency
  actually collected, so a row here is not guaranteed to be AUD, and
  `gross_amount_cents` must not be read as though it were.
* **`refunded_amount_cents` and `status = 'refunded'`** — a refund
  does **not** clear `fulfilment_status` (verified in
  `test_phase4_commerce_assurance.py`). That is correct for the
  aggregates, which must keep excluding the row, but it meant this
  check silently omitted every row an administrator had already
  resolved by refunding. They now appear, and the refunded amount
  says so.
* **`currency`, again, as a caution:** do not `sum()` the gross column
  across rows from this check without grouping by currency.
