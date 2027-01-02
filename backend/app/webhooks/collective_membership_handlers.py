"""Stripe events for a paid Collective membership.

Routed by metadata
------------------
Every Stripe object this system creates carries
``metadata.purchase_type='collective_membership'``, and
``owns_event`` is the gate the dispatcher asks before any other handler
sees the event. Creator subscriptions (``creator_subscription``) and
finite instalment plans (``finite_plan_setup``) are untouched: the
dispatcher tries each system's gate in turn and only one can claim an
event.

What each event does
--------------------
``checkout.session.completed``
    A card was captured. **Grants nothing** — it records the Stripe
    subscription id against the agreement so the invoice that follows
    can be found, and that is all. Stripe tells us separately whether
    the card could actually be charged.

``invoice.payment_succeeded``
    The authoritative one. Verified, matched against the agreement's own
    frozen terms, recorded in the ledger, and only then does membership
    appear.

Why the feature flag is not consulted here
------------------------------------------
Deliberate, and required: an agreement that exists must stay serviceable
whatever the flag says. A flag switched off after a subscription was
created must never leave its payments unrecorded — that would be money
taken and nothing written down. The flag gates *opening* a subscription,
which is the checkout route's business, not servicing one.
"""

from __future__ import annotations

import functools
import logging
from datetime import datetime
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.services.collective_membership_billing import (
    METADATA_PURCHASE_TYPE,
)
from app.services import collective_membership_access as access
from app.services import collective_membership_lifecycle as lifecycle
from app.services import payment_amount_verification as _amount_verification
from app.services.collective_membership_lifecycle import (
    AmountMismatch, activate_from_first_invoice,
)

logger = logging.getLogger(__name__)


def _subscription_details(obj: dict[str, Any]) -> dict[str, Any]:
    """An invoice's subscription details, across Stripe API versions.

    On ``2026-05-27.dahlia`` — the version this account serves — an
    invoice carries them at ``parent.subscription_details``, with the
    subscription id *inside* it and no top-level ``subscription`` field
    at all. Older versions put a flat ``subscription`` on the invoice
    and the metadata under ``subscription_details``.

    Both shapes are read because the first was found only by driving a
    real test-mode invoice through this handler: against the flat shape
    alone, ``owns_event`` would have missed every renewal and the
    agreement would never have recorded its Stripe subscription id.
    """
    parent = obj.get("parent") or {}
    nested = parent.get("subscription_details")
    if isinstance(nested, dict):
        return nested
    legacy = obj.get("subscription_details")
    return legacy if isinstance(legacy, dict) else {}


def _subscription_id_from(obj: dict[str, Any]) -> str | None:
    """The Stripe subscription id an invoice belongs to, either shape."""
    flat = obj.get("subscription")
    if isinstance(flat, str) and flat:
        return flat
    nested = _subscription_details(obj).get("subscription")
    return nested if isinstance(nested, str) and nested else None


def owns_event(obj: dict[str, Any]) -> bool:
    """Does this Stripe object belong to Collective membership billing?

    Checks the object's own metadata and, for an invoice, the
    subscription metadata Stripe copies onto it. An object with absent
    or foreign metadata is not ours and this returns False — the same
    discipline as ``stripe_creator_billing.is_creator_subscription``.
    """
    meta = obj.get("metadata") or {}
    if meta.get("purchase_type") == METADATA_PURCHASE_TYPE:
        return True
    sub_meta = _subscription_details(obj).get("metadata") or {}
    return sub_meta.get("purchase_type") == METADATA_PURCHASE_TYPE


def _find_by_metadata(
    db: Session, obj: dict[str, Any],
) -> CollectiveMembership | None:
    """The agreement this event is about.

    Three ways in, most specific first. The id in metadata is what we
    put there; the Stripe subscription id is what later events carry;
    the Session id covers the window before a subscription exists.
    """
    meta = obj.get("metadata") or {}
    sub_meta = _subscription_details(obj).get("metadata") or {}

    row_id = meta.get("collective_membership_id") or sub_meta.get(
        "collective_membership_id"
    )
    if row_id:
        row = (
            db.query(CollectiveMembership)
            .filter(CollectiveMembership.id == row_id)
            .first()
        )
        if row is not None:
            return row

    sub_id = _subscription_id_from(obj) or obj.get("id")
    if isinstance(sub_id, str) and sub_id.startswith("sub_"):
        row = (
            db.query(CollectiveMembership)
            .filter(CollectiveMembership.stripe_subscription_id == sub_id)
            .first()
        )
        if row is not None:
            return row

    session_id = obj.get("id")
    if isinstance(session_id, str) and session_id.startswith("cs_"):
        return (
            db.query(CollectiveMembership)
            .filter(
                CollectiveMembership.stripe_checkout_session_id == session_id
            )
            .first()
        )
    return None


def owns_payment_method_event(obj: dict[str, Any]) -> bool:
    """Is this the setup Session for a membership card change?

    A different discriminator from :func:`owns_event` on purpose. Both
    arrive as ``checkout.session.completed``, and conflating them would
    let a card-change Session be read as a subscription purchase —
    which grants membership.
    """
    from app.services.collective_membership_payment_method import (
        METADATA_PURCHASE_TYPE as PM_TYPE,
    )

    meta = obj.get("metadata") or {}
    return meta.get("purchase_type") == PM_TYPE


def _commits(fn: Callable[..., bool]) -> Callable[..., bool]:
    """Make a handler own its transaction.

    Why this exists
    ---------------
    Every service below is written to *not* commit —
    ``activate_from_first_invoice`` says so in its own docstring: "the
    webhook owns the transaction, so the money and the membership land
    together or not at all." That contract was correct and nothing
    fulfilled it. ``stripe_webhook`` never committed on this path and
    ``get_db`` only closes, so a verified payment was built in the
    session, flushed, and discarded when the request ended — while
    Stripe received 200 and never retried.

    That is how A$5.99 was collected on 19 November against an
    agreement that stayed ``pending``. The sibling systems never had
    the fault because they commit inside their own handlers
    (``finite_plan_handlers`` in nineteen places,
    ``creator_billing_handlers`` in five); this module had none.

    Rolling back and re-raising, rather than swallowing
    ---------------------------------------------------
    A handler that fails must leave nothing behind and must *not*
    answer 200. Re-raising reaches FastAPI as a 500, which is what
    makes Stripe retry — and every path here is replay-safe by design
    (the ledger is keyed on the invoice, an ``active`` agreement
    short-circuits, and messages dedupe on the agreement). Silently
    acknowledging a failure is the one outcome that loses money, which
    is precisely what happened.
    """
    @functools.wraps(fn)
    def _wrapped(*args: Any, **kwargs: Any) -> bool:
        db: Session | None = kwargs.get("db")
        if db is None:
            for candidate in args:
                if isinstance(candidate, Session):
                    db = candidate
                    break
        if db is None:                       # pragma: no cover - misuse
            raise TypeError(
                f"{fn.__name__} takes a Session; _commits found none",
            )
        from app.services import collective_membership_emit as _emit
        try:
            claimed = fn(*args, **kwargs)
        except Exception:
            db.rollback()
            _emit.discard_pending(db)
            logger.exception(
                "collective membership: %s failed — rolled back, "
                "returning an error so Stripe retries", fn.__name__,
            )
            raise
        db.commit()
        # Only now. Routing opens its own session and looks the event
        # up by id, so scheduling it before this line would hand the
        # delivery layer a row no other session can see — written,
        # committed nowhere, never sent. Strictly after the commit is
        # the only order that works.
        _emit.route_pending(db)
        return claimed
    return _wrapped


@_commits
def handle_payment_method_setup_completed(
    obj: dict[str, Any], db: Session, *, event_id: str,
) -> None:
    """The member finished Stripe's card form — attach it, whatever
    they did next.

    The gap this closes: until now the card was attached when the
    member *returned* to Fresh Collective. Someone who completed the
    form and closed the tab never returned, so the card they had just
    entered was never attached to anything, and they had every reason
    to think it was.

    This and the return page call the same service, which is
    idempotent by Session — so whichever arrives first attaches the
    card and the other recognises it as done. Neither is the
    authority over the other; the service is.

    A Session that resolves to no agreement, or to one that has since
    ended, is logged and dropped. A webhook is not a place to raise
    about a race that has already resolved itself.
    """
    from app.services import collective_membership_payment_method as _pm

    row = _find_by_metadata(db, obj)
    if row is None:
        logger.info(
            "collective membership: payment-method session %s names no "
            "agreement — ignored", obj.get("id"),
        )
        return

    try:
        outcome = _pm.apply_session(
            db, subscription=row, session=obj, now=datetime.utcnow(),
        )
    except _pm.PaymentMethodUnavailable as exc:
        # Ownership did not check out. Loud, because the only ways to
        # get here are a Session we did not mint and a bug.
        logger.error(
            "collective membership: refusing payment-method webhook "
            "session=%s sub=%s — %s", obj.get("id"), row.id, exc,
        )
        return

    logger.info(
        "collective membership: payment-method webhook event=%s sub=%s "
        "outcome=%s", event_id, row.id, outcome,
    )


def owns_one_time_event(obj: dict[str, Any]) -> bool:
    """Is this the Session for a one-off joining fee?

    Its own discriminator, because a one-off fee and the first invoice
    of a subscription arrive as the same event type and mean different
    things — one is the whole payment, the other is the first of many.
    """
    from app.services.collective_membership_billing import (
        METADATA_ONE_TIME_TYPE,
    )

    meta = obj.get("metadata") or {}
    return meta.get("purchase_type") == METADATA_ONE_TIME_TYPE


@_commits
def handle_one_time_completed(
    obj: dict[str, Any], db: Session, *, event_id: str,
    event_created: int | None = None,
) -> None:
    """A one-off joining fee was paid — record it and admit them.

    Unlike the subscription path, this event *is* the payment: there
    is no invoice following it, so a Session Stripe reports as paid is
    the evidence. ``payment_status`` is checked rather than assumed —
    a completed Session with an unpaid status is a member who reached
    the end of the form without the charge succeeding, and admitting
    them would be granting membership for nothing.

    Replay-safe: the ledger is keyed on the Session id, so a duplicate
    delivery records no second payment and grants no second
    membership.

    ``event_created`` is when Stripe says the payment completed, and
    it is threaded through for one reason: the Community Care guard
    compares the **payment's own instant** against a restriction, and
    without it a one-off purchase during a freeze was judged
    "uncertain" — withheld *and* excluded from the automatic refund,
    which is the worst of both. The Session's own ``created`` is the
    wrong field: it is when the page was opened, up to 24 hours
    earlier.
    """
    from app.services import collective_membership_lifecycle as _lifecycle

    row = _find_by_metadata(db, obj)
    if row is None:
        logger.info(
            "collective membership: one-time session %s names no agreement "
            "— ignored", obj.get("id"),
        )
        return

    payment_status = obj.get("payment_status")
    if payment_status != "paid":
        logger.info(
            "collective membership: one-time session %s is %s, not paid — "
            "nothing granted", obj.get("id"), payment_status,
        )
        return

    session_id = obj.get("id")

    # P4-1 — the provider's figures, never the agreement's.
    #
    # This read was ``int(obj.get("amount_total") or row.amount_cents)``
    # with a matching fallback for the currency. When Stripe reported
    # no amount, the *agreed* figure was substituted and then handed to
    # ``record_membership_payment``, which verifies by comparing it to
    # ``subscription.amount_cents`` — the same number. The guard passed
    # vacuously and an unconfirmed amount was recorded as though the
    # provider had confirmed it.
    #
    # Classified by the function F8 already uses for both checkout
    # paths, so "zero is a figure, missing is not" is decided in one
    # place rather than re-derived here. The three verdicts map onto
    # three existing behaviours and introduce no new mechanism:
    #
    #   MATCH       → activate, on the provider's own figures.
    #   MISMATCH    → pass the provider's figures through; the
    #                 lifecycle's ``AmountMismatch`` guard refuses them,
    #                 exactly as it does for the recurring route.
    #   UNAVAILABLE → ``UnverifiedPaymentAmount``, which ``_commits``
    #                 turns into a rollback and a non-2xx so Stripe
    #                 redelivers. Nothing is granted and no ledger row
    #                 is written in the meantime.
    _raw_amount = obj.get("amount_total")
    _check = _amount_verification.verify_collected_amount(
        expected_cents=row.amount_cents,
        expected_currency=row.currency or "AUD",
        actual_cents=None if _raw_amount is None else int(_raw_amount),
        actual_currency=obj.get("currency"),
    )
    if _check.verdict is _amount_verification.AmountVerdict.UNAVAILABLE:
        logger.error(
            "collective membership: one-time session %s reported no "
            "amount_total, so the payment could not be verified against "
            "agreement %s (%s %s). Granting nothing and returning an "
            "error so Stripe redelivers.",
            session_id, row.id, row.currency, row.amount_cents,
        )
        raise _lifecycle.UnverifiedPaymentAmount(
            f"one-time session {session_id} reported no amount_total; "
            f"agreement {row.id} expects {row.currency} "
            f"{row.amount_cents}"
        )

    outcome = _lifecycle.activate_from_one_time_payment(
        db,
        paid_at=_ts(event_created),
        subscription=row,
        session_id=str(session_id),
        amount_cents=_check.actual_cents,
        # Empty rather than the agreement's, when Stripe named none
        # beside a real amount: that is a mismatch the guard must see,
        # not a blank to fill in.
        currency=(_check.actual_currency or ""),
        charge_id=None,
        payment_intent_id=(
            obj.get("payment_intent")
            if isinstance(obj.get("payment_intent"), str) else None
        ),
        now=datetime.utcnow(),
    )
    logger.info(
        "collective membership: one-time payment event=%s sub=%s "
        "applied=%s membership=%s",
        event_id, row.id, outcome.applied, outcome.membership,
    )


@_commits
def handle_checkout_completed(
    obj: dict[str, Any], db: Session, *, event_id: str,
) -> bool:
    """Link the Stripe subscription onto the agreement. Grants nothing.

    Returns True when this system claimed the event.
    """
    row = _find_by_metadata(db, obj)
    if row is None:
        logger.warning(
            "collective membership: checkout.session.completed %s names no "
            "known agreement (event=%s)", obj.get("id"), event_id,
        )
        return True

    sub_id = _subscription_id_from(obj) or obj.get("subscription")
    if isinstance(sub_id, str) and sub_id and not row.stripe_subscription_id:
        row.stripe_subscription_id = sub_id
    customer = obj.get("customer")
    if isinstance(customer, str) and customer and not row.stripe_customer_id:
        row.stripe_customer_id = customer
    row.updated_at = datetime.utcnow()
    db.flush()
    logger.info(
        "collective membership: card captured sub=%s stripe_sub=%s "
        "(no access granted — awaiting invoice.payment_succeeded)",
        row.id, sub_id,
    )
    return True


def _ts(value: Any) -> datetime | None:
    return datetime.utcfromtimestamp(value) if isinstance(value, int) else None


@_commits
def handle_invoice_payment_succeeded(
    obj: dict[str, Any], db: Session, *, event_id: str,
) -> bool:
    """The authoritative activation. Returns True when claimed."""
    row = _find_by_metadata(db, obj)
    if row is None:
        logger.warning(
            "collective membership: invoice %s names no known agreement "
            "(event=%s)", obj.get("id"), event_id,
        )
        return True

    if row.status in (
        CollectiveMembershipStatus.cancelled.value,
        CollectiveMembershipStatus.failed.value,
    ):
        # A superseded or operator-cancelled agreement must not come
        # back to life because a late invoice arrived for it. It also
        # must not vanish: money moved, and an ERROR in the log is not
        # a record of it — it scrolls past and nobody can query it.
        #
        # Stage 5A.4f: the payment is written to the ledger with
        # ``fulfilment_status = blocked``, which is the state that
        # exists for exactly this — "Stripe collected and FC could not
        # fulfil". The agreement is **not** touched: it stays ended,
        # which is the whole point of refusing to activate.
        #
        # Recording it has a consequence worth stating: the creator's
        # earnings will include money that may well be refunded. That
        # is true of every payment until it is refunded, and the
        # alternative — a payment nobody can find — is worse.
        from app.models.payment import (
            PaymentFulfilmentStatus as _FulfilmentStatus,
        )
        from app.services.collective_membership_lifecycle import (
            record_membership_payment as _record,
        )

        logger.error(
            "collective membership: invoice %s arrived for %s agreement "
            "sub=%s — not activating; recording the payment as "
            "unfulfilled so it can be found and resolved",
            obj.get("id"), row.status, row.id,
        )
        try:
            _lines = (obj.get("lines") or {}).get("data") or []
            _period = (_lines[0].get("period") or {}) if _lines else {}
            _record(
                db,
                subscription=row,
                invoice_id=obj.get("id") or "",
                invoice_amount_cents=int(
                    obj.get("amount_paid") or obj.get("total") or 0
                ),
                invoice_currency=(obj.get("currency") or "").upper(),
                stripe_subscription_id=_subscription_id_from(obj),
                charge_id=obj.get("charge"),
                payment_intent_id=obj.get("payment_intent"),
                period_start=_ts(_period.get("start")),
                period_end=_ts(_period.get("end")),
                now=datetime.utcnow(),
                fulfilment_status=_FulfilmentStatus.blocked,
            )
        except Exception:
            # Including ``AmountMismatch``. A figure that does not match
            # the agreement must not enter the ledger, and the ERROR
            # above has already named the invoice.
            logger.exception(
                "collective membership: could not record the orphaned "
                "payment for invoice %s — it remains visible only in "
                "this log", obj.get("id"),
            )
        return True

    lines = (obj.get("lines") or {}).get("data") or []
    period = (lines[0].get("period") or {}) if lines else {}

    try:
        outcome = activate_from_first_invoice(
            db,
            subscription=row,
            invoice_id=obj.get("id") or "",
            invoice_amount_cents=int(
                obj.get("amount_paid") or obj.get("total") or 0
            ),
            invoice_currency=(obj.get("currency") or "").upper(),
            stripe_subscription_id=_subscription_id_from(obj),
            charge_id=obj.get("charge"),
            payment_intent_id=obj.get("payment_intent"),
            period_start=_ts(period.get("start")),
            period_end=_ts(period.get("end")),
            now=datetime.utcnow(),
        )
    except AmountMismatch:
        # Refused rather than recorded. A wrong figure in the creator's
        # earnings is worse than an unprocessed event, and Stripe will
        # retry while we investigate.
        logger.exception(
            "collective membership: invoice %s does not match agreement "
            "sub=%s — refusing to record", obj.get("id"), row.id,
        )
        raise

    logger.info(
        "collective membership: invoice %s applied=%s membership=%s sub=%s",
        obj.get("id"), outcome.applied, outcome.membership, row.id,
    )
    return True


# ---------------------------------------------------------------------------
# Stage 5A.2 — the rest of the lifecycle
# ---------------------------------------------------------------------------


@_commits
def handle_invoice_payment_failed(
    obj: dict[str, Any], db: Session, *, event_id: str,
) -> bool:
    """A renewal failed. Start grace; leave access alone.

    Access continues through the window — a card expiring is not a
    reason to shut somebody out the same afternoon — and
    ``SpaceMembership`` is untouched here. The grace sweep ends it if
    nothing recovers.
    """
    row = _find_by_metadata(db, obj)
    if row is None:
        logger.warning(
            "collective membership: failed invoice %s names no known "
            "agreement (event=%s)", obj.get("id"), event_id,
        )
        return True

    lifecycle.begin_payment_problem(
        db, subscription=row, invoice_id=obj.get("id"),
        now=datetime.utcnow(),
    )
    return True


@_commits
def handle_subscription_updated(
    obj: dict[str, Any], db: Session, *, event_id: str,
) -> bool:
    """Keep local state in step with Stripe's own view.

    Stripe is authoritative about the period and about whether a
    cancellation is scheduled, so both are mirrored rather than
    inferred. Status is deliberately *not* mirrored wholesale: Fresh
    Collective's grace window is its own policy and is longer than
    Stripe's view of ``past_due``, so overwriting it from here would cut
    a member's grace short.
    """
    row = _find_by_metadata(db, obj)
    if row is None:
        return True

    now = datetime.utcnow()
    item = ((obj.get("items") or {}).get("data") or [{}])[0]
    start = _ts(obj.get("current_period_start")) or _ts(
        item.get("current_period_start")
    )
    end = _ts(obj.get("current_period_end")) or _ts(
        item.get("current_period_end")
    )
    if start:
        row.current_period_start = start
    if end:
        row.current_period_end = end

    at_period_end = bool(obj.get("cancel_at_period_end"))
    if at_period_end and row.status in (
        CollectiveMembershipStatus.active.value,
        CollectiveMembershipStatus.past_due.value,
    ):
        row.status = CollectiveMembershipStatus.cancel_scheduled.value
        row.cancelled_at = row.cancelled_at or now
        row.cancelled_reason = row.cancelled_reason or "cancelled_at_stripe"
        logger.info(
            "collective membership: Stripe reports cancel-at-period-end "
            "sub=%s access until %s", row.id, row.current_period_end,
        )
    elif (
        not at_period_end
        and row.status == CollectiveMembershipStatus.cancel_scheduled.value
    ):
        # Resumed at Stripe — mirror it rather than leaving a local
        # state that says the member is leaving when they are not.
        row.status = CollectiveMembershipStatus.active.value
        row.cancelled_at = None
        row.cancelled_reason = None
        logger.info(
            "collective membership: Stripe reports renewal resumed sub=%s",
            row.id,
        )
    row.cancel_at_period_end = at_period_end
    row.updated_at = now
    db.flush()
    return True


@_commits
def handle_subscription_deleted(
    obj: dict[str, Any], db: Session, *, event_id: str,
) -> bool:
    """Stripe has stopped billing for good. Pause the access it bought.

    The end of the road for every route — a period running out after a
    scheduled cancellation, Stripe giving up after its retries, or an
    operator cancelling. Access is paused, never removed, and only
    bookings that membership alone was holding are released.

    Reached whatever the feature flag says, by design: an agreement that
    exists must be serviced to the end.
    """
    row = _find_by_metadata(db, obj)
    if row is None:
        return True

    if row.status in (
        CollectiveMembershipStatus.ended.value,
        CollectiveMembershipStatus.cancelled.value,
    ):
        # Already closed locally — but still reconcile the membership,
        # in case a previous run ended the agreement and failed before
        # pausing.
        access.pause_membership_for_lapse(
            db, subscription=row, now=datetime.utcnow(),
        )
        return True

    now = datetime.utcnow()
    row.status = CollectiveMembershipStatus.ended.value
    row.ended_at = now
    row.cancel_at_period_end = False
    row.updated_at = now
    db.flush()

    outcome = access.pause_membership_for_lapse(
        db, subscription=row, now=now,
    )

    # Told here as well as in ``end_subscription``, because this is the
    # path that normally runs. Stripe's ``customer.subscription.deleted``
    # almost always beats the reconciler's sweep, which then finds the
    # agreement already ended and skips — so the member lost access
    # without being told. Whether somebody hears that their membership
    # ended should not depend on which of two paths got there first.
    #
    # Only on the transition: the early return above covers an agreement
    # already closed, so a replayed ``subscription.deleted`` never
    # reaches this line. The dedupe key — ``cmem_ended:<id>:<ended_at>``
    # — is the second guard, and it is what keeps this safe alongside
    # the reconciler emitting for the same agreement.
    from app.services import collective_membership_emit as _cm_emit

    _cm_emit.emit_membership_ended(db, sub=row)

    logger.info(
        "collective membership: ended sub=%s user=%s space=%s "
        "paused=%s bookings_released=%d%s",
        row.id, row.user_id, row.space_id, outcome.membership_paused,
        outcome.bookings_released,
        f" ({outcome.skipped_reason})" if outcome.skipped_reason else "",
    )
    return True
