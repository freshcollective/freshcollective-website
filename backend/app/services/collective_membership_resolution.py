"""Returning money for a membership Fresh Collective cannot deliver.

Stage 5A.4f. One narrowly defined situation, and nothing else:

    a **new** membership purchase succeeded, a Community Care freeze or
    closure stands between the buyer and admission, and the membership
    therefore cannot be delivered.

Then the purchaser gets their money back and the billing stops. That is
an approved policy for this case alone — it is **not** a change to
ordinary departure refunds, to a creator's refund discretion, or to
anything an established member experiences.

What this is not for
--------------------
* A removal, a ban or an admin revocation. Those also withhold a
  membership, and they are somebody's deliberate decision about a
  person rather than FC being unable to deliver. They are reported, not
  refunded.
* **Anything uncertain.** ``BLOCKED_UNCERTAIN`` — a payment whose own
  instant could not be read — never reaches here. Refunding on a guess
  moves real money on the strength of something we said we did not
  know.
* An established member. The guard upstream returns early for anybody
  who already holds a place, so a renewal cannot arrive here at all.

Two outcomes, tracked apart
---------------------------
**Stopping the billing** and **returning the money** are separate
facts with separate failure modes, and conflating them is how somebody
ends up refunded and still being charged. So:

* billing is stopped **first**, because every minute it runs is another
  charge for access nobody has;
* a cancellation that fails does **not** block the refund — the money
  is owed either way, and holding it hostage to a Stripe outage would
  punish the buyer for our problem;
* each is retried independently on the next reconciler pass, and each
  has its own record: the agreement's own status for the cancellation,
  a ``RefundOperation`` row for the refund.

No new state and no migration. ``RefundOperation`` already models a
refund's whole life — ``in_flight → accepted → webhook_confirmed`` with
``refused`` and ``failed`` beside it — and its
``requested_by_user_id`` is nullable, which is what makes a
system-initiated refund representable as itself rather than as somebody
pretending to have asked for it.

A locally pending agreement stops nothing
------------------------------------------
Worth stating because it is the mistake this module exists to avoid:
leaving an agreement ``pending`` in our database has no effect whatever
on Stripe. If a subscription was created, Stripe will keep charging it
until something cancels it there. The local status is a record, not a
brake.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.payment import PaymentTransaction
from app.models.refund_operation import (
    ACTIVE_REFUND_STATUSES,
    RefundOperation,
    RefundOperationTerminalStatus,
    StripeIdentifierKind,
)

logger = logging.getLogger(__name__)

#: Why the money is going back. A new value on an existing free-text
#: column — ``refund_operations.reason`` is ``String(40)`` with no
#: database constraint — so this needs no migration.
#:
#: Named for the situation rather than borrowed from
#: ``member_request``: nobody asked, and a ledger that says a member
#: requested this would be a false record of who decided.
REASON_UNDELIVERABLE = "undeliverable_membership"

#: The only two reasons that authorise moving money here.
from app.services.collective_membership_restrictions import (  # noqa: E402
    BLOCKED_CLOSED, BLOCKED_FROZEN,
)

REFUNDABLE_BLOCKS = frozenset({BLOCKED_FROZEN, BLOCKED_CLOSED})


@dataclass
class ResolutionOutcome:
    """What happened, per outcome, so each can be retried on its own."""

    billing_stopped: bool = False
    billing_error: str | None = None
    refund_started: bool = False
    refund_already_handled: bool = False
    refund_error: str | None = None
    refund_operation_id: str | None = None

    @property
    def unresolved(self) -> bool:
        return bool(self.billing_error) or bool(self.refund_error)


def _payment_for_invoice(
    db: Session, *, invoice_id: str,
) -> PaymentTransaction | None:
    """The recorded payment this refund would return.

    Looked up by ``provider_invoice_id``, which is the ledger's natural
    key — unique by a partial index, and the same value on every pass
    because the recovery re-reads it from Stripe each run. The
    alternatives are both worse: the ledger carries no agreement
    foreign key, so matching on payer and Collective would guess
    between a first payment and a renewal, and threading the
    transaction object down from the caller breaks on the second pass
    because a replayed record returns ``None``.

    Certainty lives here. No row means no money we know of, and this
    module refuses to act on anything less.
    """
    if not invoice_id:
        return None
    return (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.provider_invoice_id == invoice_id)
        .first()
    )


def _refund_already_handled(
    db: Session, *, txn: PaymentTransaction,
) -> bool:
    """Is a refund for this payment already live or done?

    ``ACTIVE_REFUND_STATUSES`` is the same set the creator-facing
    endpoint uses to refuse a second refund, and ``webhook_confirmed``
    is one that has completed. Checking both is what makes this safe to
    call every fifteen minutes.
    """
    statuses = set(ACTIVE_REFUND_STATUSES) | {
        RefundOperationTerminalStatus.webhook_confirmed.value,
    }
    return (
        db.query(RefundOperation.id)
        .filter(
            RefundOperation.payment_transaction_id == txn.id,
            RefundOperation.terminal_status.in_(sorted(statuses)),
        )
        .first()
    ) is not None


def stop_billing(
    db: Session, *, agreement: CollectiveMembership, now: datetime,
) -> tuple[bool, str | None]:
    """Cancel at Stripe so the customer stops being charged.

    ``cancel_subscription_now`` is the authorised mechanism and is
    already provider-first and idempotent: it cancels at Stripe before
    touching local state, treats an already-absent subscription as
    success, and a second call preserves the original audit.

    Returns ``(stopped, error)``. An error is returned rather than
    raised because the refund must proceed regardless.
    """
    from app.services import collective_membership_lifecycle as lifecycle

    if not agreement.stripe_subscription_id:
        # A one-off payment has nothing recurring to stop. Nothing to
        # do, and saying "stopped" would claim an action never taken.
        return True, None

    if agreement.status == CollectiveMembershipStatus.cancelled.value:
        return True, None

    try:
        lifecycle.cancel_subscription_now(
            db,
            subscription=agreement,
            reason="community_care_undeliverable",
            now=now,
        )
    except Exception as exc:
        logger.error(
            "membership resolution: COULD NOT STOP BILLING sub=%s user=%s "
            "space=%s — %s. The customer may still be charged; retried "
            "next run.",
            agreement.id, agreement.user_id, agreement.space_id, exc,
        )
        return False, f"{type(exc).__name__}: {exc}"[:500]
    return True, None


def refund_in_full(
    db: Session, *, agreement: CollectiveMembership,
    txn: PaymentTransaction, now: datetime,
) -> tuple[str | None, str | None, bool]:
    """Return the whole payment. ``(operation_id, error, already)``.

    The mechanics are the creator endpoint's, deliberately: insert the
    ``RefundOperation`` as ``in_flight`` and **commit**, so the Stripe
    call happens with no row lock held; then a conditional UPDATE
    guarded on ``terminal_status = 'in_flight'``, so a webhook that
    confirms the refund while we are still talking to Stripe is never
    regressed.

    ``requested_by_user_id`` is NULL and the reason is
    :data:`REASON_UNDELIVERABLE`: together those are the audit trail
    saying the system did this, and why.
    """
    import stripe

    from app.services import stripe_refund_orchestration as _stripe_refund

    if _refund_already_handled(db, txn=txn):
        return None, None, True

    if txn.provider_charge_id:
        kind = StripeIdentifierKind.charge.value
        value = txn.provider_charge_id
    elif txn.provider_payment_intent_id:
        kind = StripeIdentifierKind.payment_intent.value
        value = txn.provider_payment_intent_id
    else:
        # Nothing to refund against. Reported, never guessed at.
        logger.error(
            "membership resolution: NO STRIPE IDENTIFIER on txn=%s for "
            "sub=%s — cannot refund automatically, needs a person",
            txn.id, agreement.id,
        )
        return None, "no stripe identifier on the payment", False

    amount = int(txn.gross_amount_cents or 0)
    if amount <= 0:
        return None, "payment has no refundable amount", False

    op_id = f"refop_{uuid.uuid4().hex[:24]}"
    db.add(RefundOperation(
        id=op_id,
        payment_transaction_id=txn.id,
        # Nobody asked. The system decided, because FC cannot deliver.
        requested_by_user_id=None,
        requested_at=now,
        reason=REASON_UNDELIVERABLE,
        note=(
            "Automatic: Community Care restriction prevented admission, "
            "so the membership could not be delivered."
        ),
        requested_amount_cents=amount,
        expected_cumulative_refunded_amount_cents=(
            int(txn.refunded_amount_cents or 0) + amount
        ),
        stripe_identifier_kind=kind,
        stripe_identifier_value=value,
        stripe_refund_id=None,
        terminal_status=RefundOperationTerminalStatus.in_flight.value,
        created_at=now,
        updated_at=now,
    ))
    db.commit()

    stripe_refund_id: str | None = None
    error: str | None = None
    final = RefundOperationTerminalStatus.in_flight.value
    try:
        refund = _stripe_refund.create_refund(
            refund_operation_id=op_id,
            payment_transaction_id=txn.id,
            initiator_user_id=None,
            identifier_kind=kind,
            identifier_value=value,
            amount_cents=amount,
            reason=REASON_UNDELIVERABLE,
        )
        stripe_refund_id = getattr(refund, "id", None)
        final = RefundOperationTerminalStatus.accepted.value
    except stripe.InvalidRequestError as exc:
        error = str(exc)[:2000]
        final = RefundOperationTerminalStatus.refused.value
    except Exception as exc:
        error = str(exc)[:2000]
        final = RefundOperationTerminalStatus.failed.value

    sets = ["terminal_status = :to_status", "updated_at = NOW()"]
    params: dict = {
        "op_id": op_id,
        "from_status": RefundOperationTerminalStatus.in_flight.value,
        "to_status": final,
    }
    if stripe_refund_id is not None:
        sets.append("stripe_refund_id = :rid")
        params["rid"] = stripe_refund_id
    if error is not None:
        sets.append("api_error_message = :err")
        params["err"] = error
    db.execute(
        text(
            f"UPDATE refund_operations SET {', '.join(sets)} "
            f"WHERE id = :op_id AND terminal_status = :from_status"
        ),
        params,
    )
    db.commit()

    if error is not None:
        logger.error(
            "membership resolution: REFUND %s for sub=%s user=%s op=%s — "
            "%s. Money is still with us; retried or escalated.",
            final, agreement.id, agreement.user_id, op_id, error,
        )
    else:
        logger.warning(
            "membership resolution: refund accepted by Stripe for sub=%s "
            "user=%s op=%s refund=%s — confirmation arrives by webhook",
            agreement.id, agreement.user_id, op_id, stripe_refund_id,
        )
    return op_id, error, False


def resolve_undeliverable_membership(
    db: Session, *, agreement: CollectiveMembership, blocked_reason: str,
    invoice_id: str, now: datetime,
) -> ResolutionOutcome | None:
    """Stop the billing and return the money, in that order.

    ``None`` when this is not the situation the policy covers — which
    is most of the time, and is deliberately the quiet path.

    Order matters and the ordering is one-directional: billing first
    because it is still running, refund second and **unconditionally**,
    because a cancellation that failed is our problem and the buyer's
    money is owed either way.
    """
    if blocked_reason not in REFUNDABLE_BLOCKS:
        # A removal, a ban, an admin revocation, or a payment whose
        # instant we could not establish. Reported upstream; no money
        # moves on any of them.
        return None

    txn = _payment_for_invoice(db, invoice_id=invoice_id)
    if txn is None:
        # No recorded payment means no certainty, and no certainty
        # means no refund. The caller still reports the agreement.
        logger.error(
            "membership resolution: sub=%s is blocked but carries no "
            "recorded payment — nothing refunded, needs a person",
            agreement.id,
        )
        return None

    outcome = ResolutionOutcome()
    outcome.billing_stopped, outcome.billing_error = stop_billing(
        db, agreement=agreement, now=now,
    )

    op_id, refund_error, already = refund_in_full(
        db, agreement=agreement, txn=txn, now=now,
    )
    outcome.refund_operation_id = op_id
    outcome.refund_error = refund_error
    outcome.refund_already_handled = already
    outcome.refund_started = op_id is not None and refund_error is None

    # Tell them, and only once the refund is genuinely under way. A
    # message sent beside a *failed* refund would say money was coming
    # back when it was not — so this is inside the success branch, and
    # a retried attempt sends its own message because the member was
    # never told about the one that failed.
    if outcome.refund_started:
        from app.services import collective_membership_emit as _emit

        _emit.emit_purchase_undeliverable(
            db, sub=agreement,
            refund_amount_cents=int(txn.gross_amount_cents or 0),
            refund_operation_id=op_id or "",
        )
        # Commit before routing, and that order is not cosmetic.
        # ``route_pending`` hands the event to a routing layer that
        # opens its **own** session and looks the row up by id, so an
        # event that is merely flushed is invisible to it — it logs
        # "event … vanished before routing" and delivers nothing.
        #
        # Found in the sandbox, not in the tests: the suite's session
        # is SAVEPOINT-wrapped, so a flushed event is visible to it and
        # the fault cannot appear. The same mistake cost Stage 5A its
        # first real purchase notification.
        db.commit()
        _emit.route_pending(db)

    logger.warning(
        "membership resolution: undeliverable membership sub=%s user=%s "
        "space=%s reason=%s → billing_stopped=%s refund_started=%s "
        "already=%s",
        agreement.id, agreement.user_id, agreement.space_id,
        blocked_reason, outcome.billing_stopped, outcome.refund_started,
        already,
    )
    return outcome
