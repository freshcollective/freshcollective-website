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
        # ``startswith``, not equality: the reason carries the agreed
        # figure as a suffix. Matching exactly classified every
        # suffixed row as needing no decision — which is the opposite
        # of true, and was caught by a helper round-trip rather than
        # by a test of the classifier.
        or stored.startswith(MISMATCHED_AMOUNT)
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
#: The amount actually collected becomes the transaction's
#: ``gross_amount_cents``, because every surface that reads that column
#: is reporting money received — revenue totals, creator earnings, the
#: member's notification, and the refundable ceiling. The **agreed**
#: figure is preserved in this reason's suffix (see
#: :func:`amount_mismatch`) and in full in ``notes``: history, not the
#: amount of a payment.
MISMATCHED_AMOUNT = "amount_mismatch"


def amount_mismatch(*, expected_cents: int, expected_currency: str) -> str:
    """``amount_mismatch:expected=10000AUD``.

    The agreement, kept as data rather than only as prose, so an
    administrator — and any later query — can see what the member
    signed up for beside what arrived, without parsing a note.

    Deliberately not the *collected* figure: that is on the row, as
    ``gross_amount_cents``. Recording it twice invites the two to
    disagree.
    """
    return f"{MISMATCHED_AMOUNT}:expected={expected_cents}{(expected_currency or '').upper()}"


def expected_amount_from_reason(stored: str | None) -> tuple[int, str] | None:
    """Inverse of :func:`amount_mismatch`, or ``None``.

    Tolerates the bare ``amount_mismatch`` written before the suffix
    existed — those rows genuinely carry no agreed figure, and
    inventing one would be worse than admitting it.
    """
    if not stored or not stored.startswith(f"{MISMATCHED_AMOUNT}:expected="):
        return None
    raw = stored.split("=", 1)[1]
    digits = "".join(c for c in raw if c.isdigit())
    currency = "".join(c for c in raw if c.isalpha()).upper()
    if not digits:
        return None
    return int(digits), currency

#: F8, the other half — Stripe's payload carried no amount, so the
#: purchase could not be checked at all.
#:
#: ``TEMPORARY_`` on purpose. Nothing is known to be wrong; we simply
#: cannot tell yet, and a redelivery with a complete payload fulfils
#: normally. Collapsing this into ``MISMATCHED_AMOUNT`` would refuse
#: good purchases over a malformed delivery, and collapsing it into
#: success would grant access on no evidence.
TEMPORARY_AMOUNT_UNVERIFIABLE = "amount_unverifiable"


def is_amount_mismatch(stored: str | None) -> bool:
    """Whether this row is blocked on a **confirmed** amount mismatch.

    Separate from :func:`is_temporary` and asked as its own question
    because it gates something neither of the other two do: the
    checkout webhook refuses to fulfil such a row at all, however many
    times Stripe redelivers it.

    That refusal is necessary rather than cautious. The mismatch
    branch rewrites ``gross_amount_cents`` to the amount actually
    collected — right for every figure that reads it — which means a
    later delivery would compare the collected amount against itself
    and find them equal. Without this, the purchase would complete at
    a price nobody agreed to.
    """
    return bool(stored) and stored.startswith(MISMATCHED_AMOUNT)
