# Commerce Integrity Checklist

> Release requirement for any change touching payments, memberships,
> entitlements, refunds or payouts. Created 2 January 2027 from the
> Commerce Integrity Review, after enabling every commerce feature
> flag in production surfaced nine findings that a green test suite
> had not caught — three of them actively pinned as the expected
> behaviour by an existing test.
>
> Companion document: `docs/deferred-commerce-risks.md` — the register
> of accepted risks this checklist exists to prevent from recurring.
>
> **The remediation programme closed on 2 January 2027.** F1–F9 and
> P4-1 are all resolved; see the register's §Programme closure for
> final outcomes and §Operational reconciliation checklist for the
> ongoing responsibility that replaced it. This checklist is not
> closed — it is the standing release gate, and outlives the
> programme that produced it.

## Why this exists

A passing test suite is evidence the code does what its tests say. It
is not evidence that the business invariants hold. The review found
five of seven end-to-end business invariants violated, unverified, or
true only by construction — with every surrounding test green. The
causes were structural, not isolated mistakes:

1. **A deferral recorded only as a code comment is invisible to every
   process that follows it** — to the suite, to the release review,
   to the next person. F1, F2, F3 and F5 were all documented in code
   and missed anyway.
2. **Some tests pinned the deferral as the expected behaviour.**
   `test_removal_never_calls_stripe` and
   `test_neither_handler_calls_stripe_in_that_branch` assert that
   Stripe is *not* called — which was true and deliberate when
   written, and now actively blocks the fix, because fixing the
   defect fails these tests.
3. **Tests follow callers, not invariants**, so two code paths can
   individually pass while jointly violating the rule that spans them
   (F1: the member-departure path guards a live plan; the
   creator-removal path does not).
4. **One business rule, several implementations**, with nothing that
   compares them (F4: platform fee computed six different ways,
   two different roundings).
5. **A feature flag flip is a release with no commit and no diff.**
   F3 became reachable the moment `STANDALONE_GATHERING_PAYMENT_OPTIONS_ENABLED`
   was turned on, despite `render.yaml`'s own activation checklist
   naming the exact gap.
6. **Test data that cannot detect the bug it is meant to catch.**
   Every gathering-ticket price in the suite was a multiple of 25
   cents, which divides exactly at the configured fee rates — so a
   floor-vs-round divergence was mathematically invisible no matter
   how many tests ran.

## The seven business invariants

Every commerce change should be checked against these. Naming which
invariant a change bears on takes ten seconds and is the single
highest-leverage step in this checklist.

1. **Members are charged the correct amount.**
2. **Members receive the access they have paid for.**
3. **Failed eligibility or fulfilment cannot result in unintended
   ongoing charges.**
4. **Creator earnings are calculated accurately.**
5. **Transfers and payouts reconcile with recorded earnings.**
6. **Refunds and cancellations produce the intended financial and
   access outcomes.**
7. **Every creator-facing payment configuration has a corresponding
   working payment mechanism.**

If a change bears on none of these, say so explicitly in the PR
description. That is a valid answer.

## Gate A — every commerce change

Work through this before merging. Each item traces to a specific
finding from the review, noted in parentheses.

1. **Name the invariant(s) this change bears on.** If the answer is
   "none", state that and move on.
2. **Is the governing arithmetic or rule implemented more than once?**
   If the change touches fee, proration, or refund arithmetic, confirm
   there is exactly one function computing it, and that every call
   site uses it. (F4 — six implementations, two rounding rules,
   invisible because test amounts divided exactly.)
3. **Does the test assert a stored outcome, or a mock being called?**
   A test that a provider function was invoked proves wiring, not
   correctness. Prefer a real webhook/handler execution over
   `inspect.getsource` string assertions wherever a fixture already
   exists for the chain in question. (Invariant 3's weakest coverage
   was `getsource` assertions on handler text, explicitly because "a
   Session fixture this suite does not have" — which already existed
   elsewhere in the suite and was simply not reused.)
4. **Does any creator-facing control gain a field or a setting?** If
   so, point to the code that actually reads and acts on it. A field
   that is stored and never consulted is a misleading control. (F6 —
   `upfront_amount_cents` is configurable and never collected; it was
   downgraded only because the preview UI independently warns the
   creator.)
5. **Choose test data that can fail.** At least one amount in any
   money-path test should not divide evenly against the fee rate in
   use (use something like A$19.99, not A$25.00). A rounding rule
   cannot be pinned by a test that never exercises the remainder.
6. **If something is deferred, it goes in the register, never only in
   a comment.** See `docs/deferred-commerce-risks.md` and the template
   below. A code comment documents intent to a future reader of that
   file; the register is read before every commerce release.
7. **Never let a test assert that the system fails to do something we
   intend to fix later, under a name that reads as a requirement.** A
   test pinning a deferral must say so in its name and docstring —
   e.g. `test_schedule_cancellation_deferred_see_F1`, not
   `test_removal_never_calls_stripe`. When the deferral is resolved,
   that test is **replaced** with an outcome-based test as part of the
   approved remediation that fixes it — never simply deleted to turn
   the build green, and never left behind once the behaviour it pins
   has changed.

## Gate B — feature flag activation is a release decision

A flag flip has no commit, no diff, and can expose materially more
behaviour than a month of ordinary merges. Before enabling any
commerce-relevant flag in production:

1. **Read the flag's own `render.yaml` comment in full** and work
   through any activation checklist it names.
2. **Re-verify that checklist against current code before trusting
   it.** It can go stale in either direction. F3's checklist warned
   that "the lifecycle branches for a failed later instalment and for
   partial refunds of a bundle are not implemented" — the first half
   had since been built (migration 184 added exactly the column this
   needed), the second had not. Blind trust would have both
   overstated and understated the real risk.
3. **Ask what newly becomes reachable**, and check the register for
   any entry whose "Production reachability" changes as a result.
4. **Run the relevant reconciliation checks before and after the
   flip.** See `docs/deferred-commerce-risks.md` §Reconciliation
   checks.
5. **For a guard flag, verify its precondition independently before
   flipping it**, not after. `CREATOR_PLAN_GUARD_ENABLED` required
   every selling creator to hold an active `CreatorSubscription`
   row — one query, not run before the flag went live.
6. **Record the flip** — date, who approved it, and which register
   entries it was checked against — in the same place releases are
   normally recorded.

## Release restrictions

- **A register entry marked `reachable` blocks a commerce release**
  touching the same area, until it is remediated or explicitly
  re-accepted with a new date and a named approver. It does not block
  unrelated commerce work.
- **A register entry marked `deferred (accepted)` does not block a
  release** — that is what "accepted" means — but the release must not
  *widen* its reachability (e.g. enabling a flag that newly exposes
  it) without re-running Gate B.
- **A baseline is updated only when the intended business rule has
  genuinely changed**, and the commit message must say which rule
  changed and why. "Updated test to match implementation" describes
  exactly the move that locked F4 in — a test changed to agree with
  behaviour that was itself never changed.
- **Replacing a defect-locking test is part of the remediation
  commit that fixes the defect**, not a separate cleanup commit. The
  diff should show the rule changing, not a guard disappearing on its
  own.

## Adversarial cases worth testing explicitly

Drawn from findings in the review, not invented speculatively:

- The amount collected by the provider differs from the amount
  decided at session-create (F8).
- Eligibility changes between purchase and fulfilment (F2).
- The member is removed, or departs, mid-plan (F1) — including the
  case where they hold **more than one** live plan in the same
  Collective.
- A provider call fails partway through a multi-step operation, after
  some local state has already changed.
- A webhook is delivered twice, out of order, or after a partial
  crash.
- A refund is full versus partial, and the two must produce
  deliberately different access outcomes (F3, F7).
- A creator-facing control accepts a value the billing code does not
  act on (F6).

## Existing tests that already model this well

Point new tests at these rather than inventing a new idiom:

- `test_stage0_unsupported_grant_safety.py` — one rule, two readers
  that cannot disagree, checked across every bundle shape × schedule
  type. The model for invariant 7.
- `test_pay_in_full_snapshot.py:249` — grants mutated mid-flight
  between session-create and webhook; asserts the entitlement lands on
  the state that was actually snapshotted. The model for adversarial
  chain testing.
- `test_connect_reversals.py` / `test_refund_sync.py` — rounding-aware,
  concurrency-aware money tests with exact stored-figure assertions.
  The strongest coverage in the suite (invariant 6).
- The Stage 1B.2B equivalence tests — compare two implementations'
  full payloads rather than field-by-field. Exactly the shape invariant
  4 needs across the six fee implementations.

## What the programme actually found

Added at closure, because two of the ten findings were not what the
review said they were, and a reader of this checklist should know that
the review's own output needed checking too.

- **F3 did not exist.** The defect described — a refunded bundle
  leaving its seat occupied — was a misreading: the type filter cited
  belonged to the single-ticket reconciler, while the sibling function
  handling bundles had been wired in since 8 November 2026. The
  *coverage* gap it also identified was real.
- **P4-1 was found only by tracing.** The one-time membership path
  substituted the agreed amount when Stripe reported none, so its
  verification compared a figure against itself. Nothing in the
  original review caught it, and no test failed. It surfaced in Phase 4
  because the instruction was to execute the paths rather than read
  them.
- **Three findings were pinned by passing tests** asserting the
  defective behaviour as a requirement. That is the failure mode Gate
  A item 7 exists for.
- **Two reviews of my own work were wrong in the same direction.** F8's
  first implementation kept the agreed amount on the row — which would
  have let a refund exceed what was collected — and F6's first
  validation refused every unrelated edit to a legacy row. Both were
  caught by tests written against the *approved outcome* rather than
  against the implementation.

The common thread: a plausible reading of code is not evidence about
code. Prefer an executed path, and prefer test data that can fail.

## Where this lives

- This checklist: `docs/commerce-integrity-checklist.md` (stable;
  changes rarely).
- The risk register: `docs/deferred-commerce-risks.md` (changes with
  every deferral and every remediation).
- A short binding reference lives in `CLAUDE.md` under *Safety →
  Payments and entitlements*.
