"""Membership money nobody has resolved, derived on read.

Stage 5A.4f, §3. Three things an operator has to be able to find, and
none of them may rely on a log line or a counter that scrolls past:

1. **A refund that has not completed.** A ``RefundOperation`` sitting in
   ``in_flight``, ``failed`` or ``refused`` is money FC said it would
   return and has not.
2. **Billing that has not stopped.** An agreement whose admission was
   refused and which still carries a live Stripe subscription — the
   customer is still being charged for something they cannot have. A
   locally pending agreement stops nothing at Stripe, which is exactly
   why this has to be asked of the subscription id rather than the
   status.
3. **A payment with no membership behind it.** A ``pending`` agreement
   with a recorded payment. Whatever the reason — a lost webhook, a
   refusal, a mismatch — somebody paid and did not get in.

**Derived, never stored.** Every row here is computed from facts that
change when the problem is fixed, so an item disappears the moment it
is resolved and no one has to remember to clear a flag. That is the
same stance ``connect_recovery_watch`` takes, and the reason neither
needs a reconciliation of its own.

Why this rather than a new admin section
-----------------------------------------
The Mother World overview already carries exactly this kind of
attention line — Connect recovery, Connect routing — assembled from
derived lists and rendered by ``adminAttention``. An operator looking
for stuck money should find it where they already look for stuck money.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.payment import (
    PaymentFulfilmentStatus, PaymentTransaction, PaymentTransactionStatus,
    PaymentTransactionType,
)
from app.models.refund_operation import (
    RefundOperation, RefundOperationTerminalStatus,
)

logger = logging.getLogger(__name__)

#: A refund that has not finished. ``accepted`` is deliberately absent:
#: Stripe has it and the webhook will confirm it, so it is in progress
#: rather than stuck. ``in_flight`` means we never heard back at all.
UNRESOLVED_REFUND_STATUSES: frozenset[str] = frozenset({
    RefundOperationTerminalStatus.in_flight.value,
    RefundOperationTerminalStatus.failed.value,
    RefundOperationTerminalStatus.refused.value,
})


#: The two transaction types membership money can arrive as. A
#: Pathway, Offering or ticket purchase in the same Collective is
#: somebody else's money and must never be read as a membership fee.
MEMBERSHIP_TRANSACTION_TYPES: tuple[PaymentTransactionType, ...] = (
    PaymentTransactionType.member_collective_subscription,
    PaymentTransactionType.member_collective_purchase,
)


def _payment_belongs_to_agreement():
    """The join condition tying a payment to *that* agreement.

    This is the whole correction behind the false "paid, and not a
    member" alert. The previous join matched on ``payer_user_id`` and
    ``space_id``, which is not a link at all: it pairs a pending
    agreement with **every** payment that person ever made in that
    Collective. An abandoned checkout therefore reported whichever
    historical amount the join happened to return — on 26 December, a
    A$7.99 purchase from eleven days earlier that had been fulfilled
    correctly.

    Each arrangement has exactly one provider identifier that is
    genuinely its own, and both are written by the same transaction
    that writes the payment:

    * **recurring** — ``PaymentTransaction.provider_subscription_id``
      is the Stripe subscription the invoice belongs to, and
      ``activate_from_first_invoice`` stamps the same value onto
      ``CollectiveMembership.stripe_subscription_id`` before it
      returns. One subscription, one agreement.
    * **one-off** — there is no subscription, so the ledger is keyed on
      the Checkout Session instead:
      ``activate_from_one_time_payment`` passes the Session id as the
      invoice id, and the agreement has carried that same Session id
      since checkout opened. A superseded agreement is closed and a new
      row created, so a Session never addresses two of them.

    Both sides are required to be non-NULL. Without that, two
    agreements with no Stripe objects yet would join to each other's
    payments through ``NULL = NULL`` — which Postgres does not match,
    but which is too load-bearing to leave implicit.

    Deliberately NOT matched on: amount, currency, user, Collective or
    any time window. Every one of those can coincide honestly, and a
    coincidence is what produced the false alert.
    """
    return or_(
        and_(
            CollectiveMembership.stripe_subscription_id.isnot(None),
            PaymentTransaction.provider_subscription_id.isnot(None),
            PaymentTransaction.provider_subscription_id
            == CollectiveMembership.stripe_subscription_id,
        ),
        and_(
            CollectiveMembership.stripe_checkout_session_id.isnot(None),
            PaymentTransaction.provider_invoice_id.isnot(None),
            PaymentTransaction.provider_invoice_id
            == CollectiveMembership.stripe_checkout_session_id,
        ),
    )


@dataclass(frozen=True)
class MembershipMoneyItem:
    """One thing that needs a person, named well enough to act on."""

    kind: str                 # 'refund' | 'billing' | 'unfulfilled'
    agreement_id: str | None
    user_id: str | None
    space_id: str | None
    amount_cents: int
    currency: str
    detail: str
    #: The payment this item is about, when it is about one. Carried so
    #: two queries that find the same money report it once — see
    #: :func:`outstanding_membership_money`. ``None`` for a refund item,
    #: whose identity is the refund operation rather than the payment.
    payment_transaction_id: str | None = None


def unresolved_refunds(db: Session) -> list[MembershipMoneyItem]:
    """Refunds FC promised and has not completed."""
    rows = (
        db.query(RefundOperation, PaymentTransaction)
        .join(
            PaymentTransaction,
            PaymentTransaction.id == RefundOperation.payment_transaction_id,
        )
        .filter(
            RefundOperation.terminal_status.in_(
                sorted(UNRESOLVED_REFUND_STATUSES)
            ),
        )
        .order_by(RefundOperation.requested_at.asc())
        .all()
    )
    return [
        MembershipMoneyItem(
            kind="refund",
            agreement_id=None,
            user_id=txn.payer_user_id,
            space_id=txn.space_id,
            amount_cents=int(op.requested_amount_cents or 0),
            currency=txn.currency or "",
            detail=f"refund {op.terminal_status} since {op.requested_at:%-d %b}",
        )
        for op, txn in rows
    ]


def billing_not_stopped(db: Session) -> list[MembershipMoneyItem]:
    """Agreements still billable at Stripe that should not be.

    A ``pending`` agreement carrying a ``stripe_subscription_id`` and a
    recorded payment: the subscription exists, so Stripe keeps charging
    it, and the membership was never granted. Either fulfilment is
    still catching up — in which case this clears itself within a
    reconciler cycle — or a cancellation failed and nobody noticed.
    """
    rows = (
        db.query(CollectiveMembership, PaymentTransaction)
        .join(
            PaymentTransaction,
            PaymentTransaction.provider_subscription_id
            == CollectiveMembership.stripe_subscription_id,
        )
        .filter(
            CollectiveMembership.status
            == CollectiveMembershipStatus.pending.value,
            CollectiveMembership.stripe_subscription_id.isnot(None),
        )
        .order_by(CollectiveMembership.created_at.asc())
        .all()
    )
    return [
        MembershipMoneyItem(
            kind="billing",
            agreement_id=agreement.id,
            user_id=agreement.user_id,
            space_id=agreement.space_id,
            amount_cents=int(agreement.amount_cents or 0),
            currency=agreement.currency or "",
            detail="still billable at Stripe with no membership granted",
        )
        for agreement, _txn in rows
    ]


def paid_but_unfulfilled(db: Session) -> list[MembershipMoneyItem]:
    """Somebody paid for *this* agreement and did not get in.

    The broadest of the three and the one that catches what the other
    two miss: a payment that succeeded against an agreement that never
    became a membership, whatever the cause — a lost webhook, a
    Community Care refusal, a fulfilment that rolled back.

    Three conditions, and each exists to exclude a different kind of
    false alarm:

    * the payment must belong to **this** agreement — see
      :func:`_payment_belongs_to_agreement`, which is where the
      26 December false positive was actually fixed;
    * the payment must have **succeeded**. An abandoned checkout can
      leave a ``pending`` or ``failed`` transaction behind, and
      reporting one as "paid" is the same lie by a different route.
      Nothing is owed to somebody whose card was never charged;
    * the payment must be **membership** money. Redundant given the id
      join — no Pathway purchase carries a membership's subscription or
      Session id — and kept anyway, because it states the boundary this
      query is about rather than leaving it to be inferred from two
      provider columns.

    Amount and currency come from the payment, which is now genuinely
    this agreement's payment, so the figure an operator reads is the
    figure that was taken.
    """
    rows = (
        db.query(CollectiveMembership, PaymentTransaction)
        .join(PaymentTransaction, _payment_belongs_to_agreement())
        .filter(
            CollectiveMembership.status
            == CollectiveMembershipStatus.pending.value,
            PaymentTransaction.status == PaymentTransactionStatus.succeeded,
            PaymentTransaction.transaction_type.in_(
                MEMBERSHIP_TRANSACTION_TYPES
            ),
        )
        .order_by(CollectiveMembership.created_at.asc())
        .all()
    )
    seen: set[str] = set()
    items: list[MembershipMoneyItem] = []
    for agreement, txn in rows:
        if agreement.id in seen:
            continue
        seen.add(agreement.id)
        items.append(MembershipMoneyItem(
            kind="unfulfilled",
            agreement_id=agreement.id,
            user_id=agreement.user_id,
            space_id=agreement.space_id,
            amount_cents=int(txn.gross_amount_cents or 0),
            currency=txn.currency or "",
            detail="paid, and not a member",
            payment_transaction_id=txn.id,
        ))
    return items


def unfulfilled_payments(db: Session) -> list[MembershipMoneyItem]:
    """Payments the ledger itself says were never fulfilled.

    ``fulfilment_status = 'blocked'`` means Stripe collected and FC did
    not deliver. Asked of the **payment** rather than the agreement,
    which is the point: the other queries here all start from a
    ``pending`` agreement, and the case that needed this does not have
    one — a payment arriving against a *superseded or cancelled*
    agreement is recorded blocked and the agreement stays ended, so
    nothing pending exists to find it by.

    Without this it would sit unresolved indefinitely: the recovery
    sweep considers only ``pending`` agreements, no refund is issued
    automatically for it, and the ERROR that announced it has long
    scrolled away.
    """
    rows = (
        db.query(PaymentTransaction)
        .filter(
            PaymentTransaction.fulfilment_status
            == PaymentFulfilmentStatus.blocked,
            PaymentTransaction.transaction_type.in_([
                PaymentTransactionType.member_collective_subscription,
                PaymentTransactionType.member_collective_purchase,
            ]),
        )
        .order_by(PaymentTransaction.created_at.asc())
        .all()
    )
    return [
        MembershipMoneyItem(
            kind="unfulfilled",
            agreement_id=None,
            user_id=txn.payer_user_id,
            space_id=txn.space_id,
            amount_cents=int(txn.gross_amount_cents or 0),
            currency=txn.currency or "",
            detail="collected but never fulfilled",
            payment_transaction_id=txn.id,
        )
        for txn in rows
    ]


def outstanding_membership_money(db: Session) -> list[MembershipMoneyItem]:
    """Everything a person has to resolve, most specific first.

    Ordered so the most actionable reads first: a refund that failed is
    a concrete thing to retry, billing still running is urgent, and
    "paid and not a member" is the general case behind both.
    """
    items = (
        unresolved_refunds(db)
        + billing_not_stopped(db)
        + unfulfilled_payments(db)
        + paid_but_unfulfilled(db)
    )
    # One line per agreement or payment, not one per query that found
    # it: a pending agreement with a blocked payment matches two of
    # these, and saying it twice would read as two problems.
    #
    # The payment's own id is the key wherever there is one. The
    # previous tuple could not do this job: ``unfulfilled_payments``
    # reports ``agreement_id=None`` and ``paid_but_unfulfilled``
    # reports the agreement, so one payment matching both produced two
    # keys and two lines — the duplicate this comment already promised
    # not to produce. Items without a payment (a refund, and a billing
    # item whose identity is the agreement) keep the tuple.
    # Where two queries do find one payment, the row naming the
    # agreement is the one kept — it is the same problem described
    # more usefully — without disturbing the order above.
    at: dict[tuple, int] = {}
    deduped: list[MembershipMoneyItem] = []
    for item in items:
        key = (
            (item.kind, item.payment_transaction_id)
            if item.payment_transaction_id
            else (item.kind, item.agreement_id, item.user_id, item.space_id)
        )
        if key in at:
            held = deduped[at[key]]
            if held.agreement_id is None and item.agreement_id is not None:
                deduped[at[key]] = item
            continue
        at[key] = len(deduped)
        deduped.append(item)
    items = deduped
    if items:
        logger.info(
            "membership money watch: %s item(s) outstanding", len(items),
        )
    return items
