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

from sqlalchemy.orm import Session

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.payment import (
    PaymentFulfilmentStatus, PaymentTransaction, PaymentTransactionType,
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
    """Somebody paid and did not get in.

    The broadest of the three and the one that catches what the other
    two miss: a recorded payment against an agreement that never became
    a membership, whatever the cause.
    """
    rows = (
        db.query(CollectiveMembership, PaymentTransaction)
        .join(
            PaymentTransaction,
            (PaymentTransaction.payer_user_id == CollectiveMembership.user_id)
            & (PaymentTransaction.space_id == CollectiveMembership.space_id),
        )
        .filter(
            CollectiveMembership.status
            == CollectiveMembershipStatus.pending.value,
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
    seen: set[tuple] = set()
    deduped: list[MembershipMoneyItem] = []
    for item in items:
        key = (item.kind, item.agreement_id, item.user_id, item.space_id)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    items = deduped
    if items:
        logger.info(
            "membership money watch: %s item(s) outstanding", len(items),
        )
    return items
