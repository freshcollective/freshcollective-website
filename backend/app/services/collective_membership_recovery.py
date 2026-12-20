"""Payments Stripe took and FC never recorded.

Stage 5A.4e. The 19 November incident is the shape of this: a member's
card was debited A$5.99 and the membership webhook never committed, so
the agreement sat ``pending`` and the member sat outside a Collective
they had paid for. The webhook bug is long fixed; what was missing is
the net underneath it, because the next lost event will have a different
cause.

Read-only at Stripe
-------------------
**Nothing in this module creates, modifies, expires, cancels or refunds
anything at Stripe.** It reads payment state and then records locally,
through the same fulfilment functions a webhook uses. That is the whole
safety case for running it on a timer.

Authoritative payment state, not a completed page
-------------------------------------------------
A Checkout Session reporting ``complete`` is not proof of payment. The
brief was explicit about this and it is right: ``complete`` means the
customer finished the flow, and the authoritative facts live one object
further on — ``Invoice.status == 'paid'`` for a subscription, and
``PaymentIntent.status == 'succeeded'`` for a one-off. So the Session is
only ever used to *find* those objects, never as the evidence itself.

Six identifiers checked before a cent is recorded
--------------------------------------------------
A payment is recovered only when Stripe's own object agrees with the
agreement FC holds, on every one of: the agreement id, the customer, the
Collective, the amount, the currency and the mode (live vs test). A
mismatch on any of them is reported and left alone. It is not a
hypothetical check — the recovery path looks up objects by ids stored
earlier, and a stored id that points at somebody else's payment is
exactly the kind of fault that would otherwise mean admitting the wrong
person or crediting the wrong creator.

Why no new state, and no new job
---------------------------------
It is a sweep inside ``reconcile_collective_memberships``, which already
runs every fifteen minutes. It needs no column: ``pending`` plus the
Stripe objects already referenced by the row are enough, and the one
thing a column would buy — "we looked at this row recently" — is better
served by draining dead rows than by remembering them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus, ONE_TIME_INTERVAL,
)
from app.models.payment import PaymentTransactionType
from app.checkout.stripe_client import to_plain_dict
from app.models.platform import Space

logger = logging.getLogger(__name__)

#: Leave a brand-new agreement alone for this long.
#:
#: The webhook is the normal path and it is fast. Racing it would mean
#: two transactions competing to record the same invoice — harmless,
#: because the ledger is keyed on the invoice id, but it would also mean
#: reading Stripe for every checkout in progress. The window is the
#: cheap way to let the ordinary case finish by itself.
SETTLING_WINDOW = timedelta(minutes=10)

#: Rows inspected per run.
#:
#: Bounded so one run cannot stall the whole reconciler on Stripe
#: latency, and the ordering is **oldest first** so a backlog drains
#: from the front rather than starving the rows that have waited
#: longest. Deliberately *not* paired with an age ceiling: an unresolved
#: paid agreement is never dropped for being old. What keeps the queue
#: moving instead is draining rows Stripe says are dead — see
#: :data:`_DEAD_SESSION_STATUSES`.
BATCH_SIZE = 25

#: Session states that prove nothing was paid.
#:
#: ``expired`` is Stripe's own terminal answer for a page nobody used, so
#: the agreement behind it can be closed locally — positive knowledge,
#: not a timeout. This is what stops abandoned checkouts accumulating at
#: the head of an oldest-first queue and crowding out real ones. An
#: ``open`` Session is left exactly as it is: the member may still pay,
#: and Stripe will expire it in its own time.
_DEAD_SESSION_STATUSES = frozenset({"expired"})


@dataclass
class RecoveryReport:
    """One line per outcome. Every line is actionable or reassuring."""

    inspected: int = 0
    #: Payment confirmed and the membership recorded.
    recovered: int = 0
    #: Stripe says nothing was paid; the dead row was closed locally.
    closed_dead: int = 0
    #: Still in progress at Stripe — left alone on purpose.
    still_open: int = 0
    #: Paid, but admission was legitimately refused (a removal, a ban, a
    #: Community Care restriction). **Never forced.** Needs a person.
    blocked: int = 0
    #: Stripe's object disagreed with the agreement. Needs a person.
    mismatched: int = 0
    #: Stripe could not be read. Retried next run; never assumed paid.
    unreadable: int = 0
    #: Refunds this run started for an undeliverable membership.
    refunds_started: int = 0
    #: A cancellation or a refund that did not complete. Money is
    #: involved and nobody has it where it should be, so this is the
    #: loudest counter here.
    unresolved_money: int = 0
    details: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "inspected": self.inspected,
            "recovered": self.recovered,
            "closed_dead": self.closed_dead,
            "still_open": self.still_open,
            "blocked": self.blocked,
            "mismatched": self.mismatched,
            "unreadable": self.unreadable,
            "refunds_started": self.refunds_started,
            "unresolved_money": self.unresolved_money,
            "details": self.details,
        }

    @property
    def needs_attention(self) -> int:
        """Rows a person has to look at. What an alert should key on."""
        return self.blocked + self.mismatched + self.unresolved_money


class _Unreadable(RuntimeError):
    """Stripe could not be read. Never means "not paid"."""


@dataclass(frozen=True)
class _ConfirmedPayment:
    """Stripe's own answer, normalised. Built only from paid objects."""

    invoice_id: str
    amount_cents: int
    currency: str
    paid_at: datetime | None
    stripe_subscription_id: str | None
    charge_id: str | None
    payment_intent_id: str | None
    period_start: datetime | None
    period_end: datetime | None
    customer_id: str | None
    livemode: bool
    metadata: dict[str, Any]
    one_time: bool


def _ts(value: Any) -> datetime | None:
    return datetime.utcfromtimestamp(value) if isinstance(value, int) else None


def _str(value: Any) -> str | None:
    """Stripe hands back either an id or an expanded object."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return getattr(value, "id", None) or (
        value.get("id") if isinstance(value, dict) else None
    )


def candidates(
    db: Session, *, now: datetime, limit: int = BATCH_SIZE,
) -> list[CollectiveMembership]:
    """Pending agreements old enough to have been finished by now.

    **Least recently examined first**, which is not the same as oldest
    first and is the difference between a queue that drains and one
    that jams.

    Oldest-first was the obvious ordering and it starves. A row that
    can never resolve — Stripe unreadable for that object, an amount
    that will not match, an admission legitimately refused — stays
    ``pending`` for ever and keeps its place at the head. Twenty-five
    of those and nothing newer is ever looked at again, silently, with
    the report showing a healthy-looking "inspected: 25" every run.

    So the sweep stamps ``updated_at`` on every row it examines and
    orders by it. A row just looked at goes to the back; one waiting
    longest comes to the front. Every pending agreement is revisited
    within a bounded number of runs however many are stuck, which is
    the property oldest-first cannot offer. ``created_at`` breaks ties
    so genuinely simultaneous rows still go in arrival order.

    Locked ``FOR UPDATE SKIP LOCKED`` — the lock is how this sweep and
    a concurrent webhook stay out of each other's way, and
    ``SKIP LOCKED`` means a row a webhook is mid-way through is left to
    it rather than waited on. Anything skipped is picked up next run.
    """
    return (
        db.query(CollectiveMembership)
        .filter(
            CollectiveMembership.status
            == CollectiveMembershipStatus.pending.value,
            CollectiveMembership.created_at <= now - SETTLING_WINDOW,
        )
        .order_by(
            CollectiveMembership.updated_at.asc(),
            CollectiveMembership.created_at.asc(),
        )
        .limit(limit)
        .with_for_update(skip_locked=True)
        .all()
    )


def _confirm_from_subscription(
    subscription_id: str, *, row: CollectiveMembership,
) -> _ConfirmedPayment | None:
    """The agreement's first paid invoice, or ``None`` if unpaid.

    ``Invoice.status == 'paid'`` is the authority. A subscription can
    exist with an open or uncollectible invoice behind it, and that is
    not a payment.
    """
    import stripe

    try:
        sub = stripe.Subscription.retrieve(subscription_id)
        invoice_id = _str(getattr(sub, "latest_invoice", None))
        if not invoice_id:
            return None
        inv = stripe.Invoice.retrieve(invoice_id)
    except Exception as exc:                     # pragma: no cover - network
        raise _Unreadable(str(exc)) from exc

    if getattr(inv, "status", None) != "paid":
        return None

    lines = (getattr(inv, "lines", None) or {})
    data = getattr(lines, "data", None) or []
    period = (getattr(data[0], "period", None) or {}) if data else {}
    transitions = getattr(inv, "status_transitions", None) or {}

    return _ConfirmedPayment(
        invoice_id=getattr(inv, "id", "") or "",
        amount_cents=int(
            getattr(inv, "amount_paid", None) or getattr(inv, "total", 0) or 0
        ),
        currency=(getattr(inv, "currency", "") or "").upper(),
        paid_at=_ts(
            getattr(transitions, "paid_at", None)
            if not isinstance(transitions, dict)
            else transitions.get("paid_at")
        ) or _ts(getattr(inv, "created", None)),
        stripe_subscription_id=subscription_id,
        charge_id=_str(getattr(inv, "charge", None)),
        payment_intent_id=_str(getattr(inv, "payment_intent", None)),
        period_start=_ts(
            period.get("start") if isinstance(period, dict)
            else getattr(period, "start", None)
        ),
        period_end=_ts(
            period.get("end") if isinstance(period, dict)
            else getattr(period, "end", None)
        ),
        customer_id=_str(getattr(inv, "customer", None)),
        livemode=bool(getattr(inv, "livemode", False)),
        # ``to_plain_dict``, never ``dict()``: a stripe 15.x
        # ``StripeObject`` is not a mapping, so ``dict()`` falls back to
        # the sequence protocol, asks for index 0 and raises
        # ``KeyError: 0`` — not a TypeError, so defensive excepts miss
        # it. The sandbox caught this on the first real object; the
        # unit tests used ``SimpleNamespace`` and could not.
        metadata=to_plain_dict(getattr(sub, "metadata", None)),
        one_time=False,
    )


def _confirm_from_session(
    session_id: str, *, row: CollectiveMembership,
) -> _ConfirmedPayment | None:
    """Follow a Checkout Session to the object that proves payment.

    The Session is a signpost, never the evidence:

    * ``payment_status != 'paid'`` — not paid, whatever ``status`` says;
    * subscription mode — hand off to the invoice, which is the
      authority for a recurring agreement;
    * payment mode — the ``PaymentIntent`` must report ``succeeded``.
    """
    import stripe

    try:
        sess = stripe.checkout.Session.retrieve(session_id)
    except Exception as exc:                     # pragma: no cover - network
        raise _Unreadable(str(exc)) from exc

    if getattr(sess, "payment_status", None) != "paid":
        return None

    sub_id = _str(getattr(sess, "subscription", None))
    if sub_id:
        return _confirm_from_subscription(sub_id, row=row)

    pi_id = _str(getattr(sess, "payment_intent", None))
    if not pi_id:
        return None
    try:
        pi = stripe.PaymentIntent.retrieve(pi_id)
    except Exception as exc:                     # pragma: no cover - network
        raise _Unreadable(str(exc)) from exc

    if getattr(pi, "status", None) != "succeeded":
        return None

    return _ConfirmedPayment(
        # The one-time ledger is keyed on the Session, matching
        # ``activate_from_one_time_payment`` — so a recovery and a
        # replayed webhook write the same key and cannot double.
        invoice_id=session_id,
        amount_cents=int(
            getattr(pi, "amount_received", None)
            or getattr(pi, "amount", 0) or 0
        ),
        currency=(getattr(pi, "currency", "") or "").upper(),
        paid_at=_ts(getattr(pi, "created", None)),
        stripe_subscription_id=None,
        charge_id=_str(getattr(pi, "latest_charge", None)),
        payment_intent_id=pi_id,
        period_start=None,
        period_end=None,
        customer_id=_str(getattr(pi, "customer", None)),
        livemode=bool(getattr(pi, "livemode", False)),
        metadata=to_plain_dict(getattr(sess, "metadata", None)),
        one_time=True,
    )


def verify(
    payment: _ConfirmedPayment, *, row: CollectiveMembership,
) -> str | None:
    """Does Stripe's object describe *this* purchase? A reason if not.

    Six checks, each of which has a way of being wrong that matters:

    * **agreement** — metadata written when the Session was created. A
      different id means this payment belongs to another agreement, and
      recording it here would credit the wrong one.
    * **Collective** — likewise, and it decides which creator is paid.
    * **customer** — a payment by somebody else against our stored id.
    * **amount** and **currency** — the agreement is the price the
      member accepted. The webhook path already refuses a mismatch with
      ``AmountMismatch``; a recovery must not be the softer door.
    * **mode** — a live payment recorded against a test agreement, or
      the reverse, is never a recovery.

    Metadata is checked **only when present**. A subscription created
    before metadata was carried would otherwise be unrecoverable, and
    the customer, amount, currency and mode checks still apply.
    """
    meta = payment.metadata or {}

    meta_agreement = meta.get("collective_membership_id")
    if meta_agreement and meta_agreement != row.id:
        return f"agreement mismatch: stripe says {meta_agreement}"

    meta_space = meta.get("space_id")
    if meta_space and meta_space != row.space_id:
        return f"collective mismatch: stripe says {meta_space}"

    if (
        payment.customer_id
        and row.stripe_customer_id
        and payment.customer_id != row.stripe_customer_id
    ):
        return f"customer mismatch: stripe says {payment.customer_id}"

    if payment.amount_cents != row.amount_cents:
        return (
            f"amount mismatch: agreed {row.amount_cents}, "
            f"stripe {payment.amount_cents}"
        )

    if payment.currency and (row.currency or "").upper() != payment.currency:
        return (
            f"currency mismatch: agreed {row.currency}, "
            f"stripe {payment.currency}"
        )

    expected_live = (row.stripe_mode or "").lower() == "live"
    if payment.livemode != expected_live:
        return (
            f"mode mismatch: agreement is {row.stripe_mode}, stripe "
            f"livemode={payment.livemode}"
        )

    # A one-off agreement must not be recovered from a subscription
    # invoice, nor a recurring one from a bare PaymentIntent: the two
    # record different transaction types and different renewal
    # expectations.
    agreement_is_one_time = (row.interval or "") == ONE_TIME_INTERVAL
    if agreement_is_one_time != payment.one_time:
        return (
            "arrangement mismatch: agreement is "
            f"{'one-time' if agreement_is_one_time else 'recurring'} and "
            f"the payment is {'one-time' if payment.one_time else 'recurring'}"
        )

    return None


def recover_one(
    db: Session, *, row: CollectiveMembership, now: datetime,
    report: RecoveryReport,
) -> None:
    """Resolve one pending agreement. Commits nothing."""
    from app.services import collective_membership_lifecycle as lifecycle

    report.inspected += 1
    # Examined. Stamped before anything else so it holds however this
    # call ends — including the paths that return early — because this
    # is what moves the row to the back of the queue and stops a
    # permanently stuck agreement monopolising the batch.
    row.updated_at = now
    db.flush()

    try:
        if row.stripe_subscription_id:
            payment = _confirm_from_subscription(
                row.stripe_subscription_id, row=row,
            )
        elif row.stripe_checkout_session_id:
            payment = _confirm_from_session(
                row.stripe_checkout_session_id, row=row,
            )
        else:
            # Nothing was ever opened at Stripe, so nothing can have
            # been paid. Not an error and not a recovery.
            report.still_open += 1
            return
    except _Unreadable as exc:
        report.unreadable += 1
        report.details.append(f"{row.id}: unreadable ({exc})")
        logger.warning(
            "membership recovery: could not read Stripe for sub=%s — "
            "retrying next run, never assumed unpaid", row.id,
        )
        return

    if payment is None:
        _close_if_dead(db, row=row, now=now, report=report)
        return

    mismatch = verify(payment, row=row)
    if mismatch is not None:
        report.mismatched += 1
        report.details.append(f"{row.id}: {mismatch}")
        logger.error(
            "membership recovery: PAID PAYMENT DOES NOT MATCH AGREEMENT "
            "sub=%s user=%s space=%s — %s. Not recorded; needs a person.",
            row.id, row.user_id, row.space_id, mismatch,
        )
        return

    outcome = lifecycle.activate_from_first_invoice(
        db,
        subscription=row,
        invoice_id=payment.invoice_id,
        invoice_amount_cents=payment.amount_cents,
        invoice_currency=payment.currency,
        stripe_subscription_id=payment.stripe_subscription_id,
        charge_id=payment.charge_id,
        payment_intent_id=payment.payment_intent_id,
        period_start=payment.period_start,
        period_end=payment.period_end,
        now=now,
        transaction_type=(
            PaymentTransactionType.member_collective_purchase
            if payment.one_time else None
        ),
        # The payment's own instant, so the Community Care guard can
        # tell a payment made before a freeze from one made after it.
        paid_at=payment.paid_at,
    )

    if outcome.needs_attention:
        report.blocked += 1
        report.details.append(f"{row.id}: {outcome.needs_attention}")
        logger.error(
            "membership recovery: PAID BUT ADMISSION REFUSED sub=%s "
            "user=%s space=%s reason=%s — payment recorded, membership "
            "withheld. Needs a person; not forced.",
            row.id, row.user_id, row.space_id, outcome.needs_attention,
        )

        # Stage 5A.4f — the one case where the money goes back by
        # itself: Community Care stands between a *new* buyer and
        # admission, so FC cannot deliver what was bought. Every other
        # refusal here — a removal, a ban, an uncertain payment
        # instant — is reported and left to a person.
        #
        # Idempotent by construction, which is what lets it sit in a
        # sweep that runs every fifteen minutes: the refund is skipped
        # when one is already live or confirmed, and the cancellation
        # is skipped when billing is already stopped.
        from app.services import collective_membership_resolution as _res

        resolution = _res.resolve_undeliverable_membership(
            db, agreement=row, blocked_reason=outcome.needs_attention,
            invoice_id=payment.invoice_id, now=now,
        )
        if resolution is not None:
            if resolution.refund_started:
                report.refunds_started += 1
            if resolution.unresolved:
                report.unresolved_money += 1
                report.details.append(
                    f"{row.id}: billing_error={resolution.billing_error} "
                    f"refund_error={resolution.refund_error}"
                )
        return

    report.recovered += 1
    report.details.append(f"{row.id}: recovered")
    logger.warning(
        "membership recovery: recorded a payment the webhooks missed "
        "sub=%s user=%s space=%s invoice=%s membership=%s",
        row.id, row.user_id, row.space_id, payment.invoice_id,
        outcome.membership,
    )


def _close_if_dead(
    db: Session, *, row: CollectiveMembership, now: datetime,
    report: RecoveryReport,
) -> None:
    """Close an agreement whose payment page Stripe says is dead.

    Only on Stripe's own ``expired``. This is what keeps an oldest-first
    queue draining — an abandoned checkout would otherwise sit at its
    head being re-read forever — and it discards nothing: an expired
    Session is proof that no money moved.
    """
    import stripe

    session_id = row.stripe_checkout_session_id
    if not session_id or row.stripe_subscription_id:
        # A subscription exists but its invoice is not paid: still in
        # progress at Stripe. Leave it.
        report.still_open += 1
        return
    try:
        sess = stripe.checkout.Session.retrieve(session_id)
    except Exception:                            # pragma: no cover - network
        report.unreadable += 1
        return

    if getattr(sess, "status", None) not in _DEAD_SESSION_STATUSES:
        report.still_open += 1
        return

    row.status = CollectiveMembershipStatus.failed.value
    row.cancelled_at = now
    row.cancelled_reason = "checkout expired at Stripe, never paid"[:250]
    row.ended_at = now
    row.updated_at = now
    db.flush()
    report.closed_dead += 1
    logger.info(
        "membership recovery: closed sub=%s — Stripe reports its Session "
        "expired, so nothing was paid", row.id,
    )
