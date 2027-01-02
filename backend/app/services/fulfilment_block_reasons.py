"""Why a fulfilment was blocked, in words an administrator can act on.

Nine code paths set ``fulfilment_status='blocked'`` and every one of
them now records which of these it was. They divide into two classes
that call for opposite responses, which is the entire reason the column
exists:

``TEMPORARY_*``
    The payment arrangement is fine; the data is not. Fix the cause and
    let Stripe re-deliver — the handlers are idempotent, so the purchase
    fulfils on the retry. **Do not cancel the plan**; that would destroy
    a valid arrangement over a repairable fault.

``INELIGIBLE_*``
    The buyer is no longer eligible for the membership the purchase
    depends on. No replay will fix it. Somebody has to choose between
    readmitting them and cancelling the plan — and that choice is a
    person's, which is why nothing here acts on these values.

Kept as plain strings rather than an enum: they are written to a
``String(200)`` for a human to read, and a new blocking path should be
able to describe itself without a migration. The constants exist so the
nine sites agree on wording, not to constrain the column.
"""

#: The grants snapshot on the transaction will not deserialise.
TEMPORARY_SNAPSHOT_UNREADABLE = "snapshot_unreadable"
#: The plan has no grants snapshot at all (should not happen for
#: FIP2-created plans).
TEMPORARY_SNAPSHOT_MISSING = "snapshot_missing"
#: The intent resolver reported a fatal error — typically a row the
#: Payment Option points at no longer exists.
TEMPORARY_RESOLVER_ERROR = "resolver_error"
#: Pre-write validation failed: something the intent references is
#: missing, so the whole bundle was refused rather than half-applied.
TEMPORARY_VALIDATION_FAILED = "validation_failed"
#: The applier ran and did not report success.
TEMPORARY_APPLY_FAILED = "apply_failed"

#: The buyer cannot be given the membership this purchase depends on —
#: a creator removal with rejoining blocked, an admin revocation, or a
#: removal of unrecorded provenance. Carries the specific reason from
#: ``checkout_orchestration.membership_undeliverable_reason``.
INELIGIBLE_MEMBERSHIP = "membership_ineligible"


def ineligible(reason: str) -> str:
    """``membership_ineligible:rejoin_blocked`` and friends.

    The suffix is what ``membership_undeliverable_reason`` returned, so
    an administrator can tell a lifted-by-the-creator block from an
    admin revocation without opening another page.
    """
    return f"{INELIGIBLE_MEMBERSHIP}:{reason}"


def is_temporary(stored: str | None) -> bool:
    """Whether a replay could plausibly fix this.

    ``None`` (a historical row, reason not recorded) is NOT reported as
    temporary — we do not know, and claiming a replay will fix it would
    be the same guess this column exists to avoid.
    """
    if not stored:
        return False
    return stored.startswith("snapshot_") or stored in (
        TEMPORARY_RESOLVER_ERROR,
        TEMPORARY_VALIDATION_FAILED,
        TEMPORARY_APPLY_FAILED,
        # F8. A payload that carried no amount tells us nothing is
        # known to be wrong — only that we could not check — so a
        # redelivery with a complete payload fulfils normally. Its
        # sibling ``MISMATCHED_AMOUNT`` is deliberately absent: two
        # figures that genuinely differ will differ again on every
        # retry, and calling that temporary would send an operator
        # away from the one case that needs them.
        TEMPORARY_AMOUNT_UNVERIFIABLE,
    )


def needs_a_decision(stored: str | None) -> bool:
    """Whether a person has to resolve this. A replay will not help.

    Two shapes qualify, for different reasons:

    ``INELIGIBLE_MEMBERSHIP``
        somebody must choose between readmitting the buyer and
        cancelling their plan.

    ``MISMATCHED_AMOUNT`` (F8)
        Stripe collected something other than what was agreed. The
        figures will disagree identically on every redelivery, so
        somebody must decide whether to honour the purchase at the
        amount collected, refund it, or correct the record.

    ``TERMINAL_PLAN_CANCELLED`` is not here, and that is deliberate:
    nothing about *access* is in question — the plan ended — so what
    remains is purely a money question handled outside this split.
    """
    if not stored:
        return False
    return (
        stored.startswith(INELIGIBLE_MEMBERSHIP)
        or stored == MISMATCHED_AMOUNT
    )


__all__ = [
    "INELIGIBLE_MEMBERSHIP",
    "TEMPORARY_APPLY_FAILED",
    "TEMPORARY_RESOLVER_ERROR",
    "TEMPORARY_SNAPSHOT_MISSING",
    "TEMPORARY_SNAPSHOT_UNREADABLE",
    "TEMPORARY_VALIDATION_FAILED",
    "ineligible",
    "is_temporary",
    "needs_a_decision",
]


#: A paid invoice arrived for a plan that had already been cancelled —
#: a late or out-of-order delivery, or Stripe collecting once more
#: before a cancellation took effect. Money was taken and the plan is
#: terminal, so nothing is granted for it.
#:
#: Neither ``TEMPORARY_`` nor ``INELIGIBLE_``, and deliberately so: a
#: replay will not fix it (the plan is still cancelled) and readmitting
#: the buyer will not either (the arrangement has ended). It is purely
#: a money question — refund it, or deliver something for it by hand —
#: which is why the value names the situation and prescribes nothing.
TERMINAL_PLAN_CANCELLED = "plan_cancelled_late_invoice"


#: F8 — Stripe collected, but not what this purchase expected. The
#: amount, the currency, or both disagree with the snapshot written
#: when the Session was created.
#:
#: Terminal in the sense that matters: no redelivery reconciles two
#: figures that genuinely differ. Somebody has to decide whether to
#: honour the purchase at the amount collected, refund it, or correct
#: it. The money is real either way, so the transaction is kept — the
#: blocked state is about the *access*, never about pretending the
#: payment did not happen.
#:
#: ``notes`` carries both figures; see
#: ``services.payment_amount_verification.AmountCheck.describe``.
MISMATCHED_AMOUNT = "amount_mismatch"

#: F8, the other half — Stripe's payload carried no amount, so the
#: purchase could not be checked at all.
#:
#: ``TEMPORARY_`` on purpose. Nothing is known to be wrong; we simply
#: cannot tell yet, and a redelivery with a complete payload fulfils
#: normally. Collapsing this into ``MISMATCHED_AMOUNT`` would refuse
#: good purchases over a malformed delivery, and collapsing it into
#: success would grant access on no evidence.
TEMPORARY_AMOUNT_UNVERIFIABLE = "amount_unverifiable"
