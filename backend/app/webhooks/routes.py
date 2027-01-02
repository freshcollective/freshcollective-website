"""
POST /api/webhooks/stripe — Stripe webhook receiver.

IMPORTANT: This endpoint must read the raw request body BEFORE any JSON
parsing, otherwise Stripe signature verification will fail.

Idempotency strategy:
  - Transaction rows are locked with SELECT FOR UPDATE before any update,
    preventing concurrent webhook deliveries from racing into duplicate processing.
  - Status checks after the lock ensure idempotent handling of re-delivered events.
  - A partial unique index on provider_checkout_session_id prevents duplicate rows.

Handled events:
  checkout.session.completed    → grant access, update PaymentTransaction
  checkout.session.expired      → mark PaymentTransaction cancelled,
                                  or release an abandoned finite-plan setup
  payment_intent.payment_failed → mark PaymentTransaction failed

TODO (Phase 2+):
  charge.refunded               → revoke entitlement, update payout_status
  charge.dispute.created        → hold payout
  invoice.payment_succeeded     → creator subscription billing (Phase 3)
  invoice.payment_failed        → creator subscription past_due (Phase 3)
"""

import json
import logging
from datetime import datetime

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.payment import (
    PaymentFulfilmentStatus,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentTransactionType,
    PayoutModel,
    PayoutStatus,
)
from app.services import checkout_orchestration as _co
from app.services import fulfilment_block_reasons as _fbr
from app.services import platform_fee as _platform_fee
from app.services import payment_amount_verification as _amount_verification
from app.services.webhook_idempotency import (
    SkipWebhookEvent,
    process_webhook_event,
)
from app.services import discount_reservations as _discount_reservations
from app.services import gathering_tickets as _gt_reasons
from app.models.payment_option import PaymentOption
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.services.purchase_fulfilment import (
    FulfilmentResolution,
    FulfilmentStatus,
    apply_intent,
    deserialise_intent,
    resolve_intent_for_option,
    validate_intent,
)
from app.services import business_events
from app.webhooks import collective_membership_handlers as _cmem_handlers

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


@router.post("/stripe")
async def stripe_webhook(
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """
    Receive and process Stripe webhook events.

    Stripe delivers events as signed POST requests. We must verify the
    signature using the raw body (before any parsing) and the webhook secret.
    """
    if not settings.stripe_enabled:
        raise HTTPException(status_code=503, detail="Stripe is not configured.")

    stripe.api_key = settings.stripe_secret_key

    # Read raw body — must happen before any JSON parsing
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature", "")

    try:
        event = stripe.Webhook.construct_event(
            payload=payload,
            sig_header=sig_header,
            secret=settings.stripe_webhook_secret,
        )
    except stripe.SignatureVerificationError:
        logger.warning("Stripe webhook signature verification failed.")
        raise HTTPException(status_code=400, detail="Invalid webhook signature.")
    except Exception as exc:
        logger.error("Stripe webhook parse error: %s", exc)
        raise HTTPException(status_code=400, detail="Webhook parse error.")

    event_type: str = event["type"]
    logger.info("Stripe webhook received: %s id=%s", event_type, event["id"])

    # Convert the Stripe SDK object to a plain dict so handlers can use .get()
    # (StripeObject does not expose a .get() method in newer stripe-python versions)
    event_object: dict = json.loads(str(event["data"]["object"]))

    # ``event`` is a Stripe SDK ``StripeObject`` (from
    # ``stripe.Webhook.construct_event``). StripeObject supports
    # dict-style subscript access (``event["type"]``) but does NOT
    # expose ``.get()``. Every field read below therefore uses ``[]``
    # — the same access pattern the outer dispatcher already uses
    # for ``event["type"]`` / ``event["id"]``. ``livemode`` is a
    # required top-level field on every Stripe event per the API
    # contract, so subscript access is safe without a default.
    event_livemode = bool(event["livemode"])

    if event_type == "checkout.session.completed":
        # Creator-subscription checkout links the Stripe Customer +
        # Subscription onto a placeholder ``CreatorSubscription`` row
        # with ``status='past_due'``. Activation to ``status='active'``
        # only happens on ``invoice.paid`` — see workstream amendment A.
        # Every other checkout kind (member finite-plan, standalone
        # gathering, pay-in-full pathway) continues to fall through to
        # the existing ``_handle_checkout_completed`` dispatcher.
        metadata = event_object.get("metadata") or {}
        # Stage 5A.1 — paid Collective membership claims its own events
        # by metadata, ahead of the other two systems. It grants nothing
        # here: a completed Session means a card was captured, and
        # Stripe says separately whether it could be charged.
        # A membership card change, which is also a
        # ``checkout.session.completed`` but must never be mistaken for
        # a purchase — one attaches a card, the other grants
        # membership. Asked first, and by its own discriminator.
        if _cmem_handlers.owns_payment_method_event(event_object):
            _cmem_handlers.handle_payment_method_setup_completed(
                event_object, db, event_id=event["id"],
            )
        elif _cmem_handlers.owns_one_time_event(event_object):
            # A one-off joining fee. This event IS the payment — no
            # invoice follows it — so unlike the subscription branch
            # below, it does grant membership when Stripe reports the
            # Session paid.
            _cmem_handlers.handle_one_time_completed(
                event_object, db, event_id=event["id"],
                # When Stripe says the payment happened. A one-off has
                # no invoice to carry ``status_transitions.paid_at``,
                # and the Session's own ``created`` is when the page
                # was *opened* — up to 24h earlier. The event's
                # timestamp is the completion instant, which is what
                # the Community Care guard has to compare against a
                # restriction. Subscript, not ``.get()``: ``event`` is
                # a StripeObject and ``created`` is a required
                # top-level field on every Stripe event.
                event_created=int(event["created"]),
            )
        elif _cmem_handlers.owns_event(event_object):
            _cmem_handlers.handle_checkout_completed(
                event_object, db, event_id=event["id"],
            )
        elif metadata.get("purchase_type") == "creator_subscription":
            from app.webhooks.creator_billing_handlers import (
                handle_checkout_completed_creator_subscription,
            )
            handle_checkout_completed_creator_subscription(
                event_object, db,
                event_id=event["id"],
                event_type=event_type,
            )
        else:
            _handle_checkout_completed(
                event_object, db,
                event_livemode=event_livemode,
                event_id=event["id"],
            )
    elif event_type == "checkout.session.async_payment_succeeded":
        # A delayed-notification payment has finally cleared. Fulfilment
        # already ran on ``checkout.session.completed``; the transfer was
        # deliberately withheld until now, because FC must not send its own
        # money before the customer's has arrived.
        process_webhook_event(
            db,
            provider="stripe",
            provider_event_id=event["id"],
            event_type=event_type,
            handler=lambda: _handle_async_payment_succeeded(event_object, db),
        )
    elif event_type == "checkout.session.async_payment_failed":
        _handle_async_payment_failed(event_object, db)
    elif event_type == "checkout.session.expired":
        _handle_checkout_expired(event_object, db)
    elif event_type == "payment_intent.payment_failed":
        _handle_payment_failed(event_object, db)
    elif event_type in ("invoice.paid", "invoice.payment_succeeded"):
        # Stage 5A.1 — paid Collective membership claims its own invoices
        # first, by metadata, and this is the authoritative membership
        # activation. Placed inside this branch rather than beside it
        # because this is the branch the event actually reaches: a
        # branch of its own for that event name would be unreachable
        # behind the tuple above, which is how the first attempt at this
        # silently never fired.
        #
        # Claimed here means the two systems in the else below never see
        # a membership invoice.
        if _cmem_handlers.owns_event(event_object):
            _cmem_handlers.handle_invoice_payment_succeeded(
                event_object, db, event_id=event["id"],
            )
        else:
            # Try creator-subscription routing FIRST. The creator-billing
            # handler retrieves the underlying Stripe Subscription and
            # gates on ``metadata.purchase_type == 'creator_subscription'``;
            # if the invoice belongs to a member finite-plan subscription
            # instead, it returns False and we fall through to the FIP2/3
            # handler. Isolation invariant per workstream amendment B.
            from app.webhooks.creator_billing_handlers import (
                handle_invoice_paid as _handle_creator_invoice_paid,
            )
            handled_creator = _handle_creator_invoice_paid(
                event_object, db,
                event_id=event["id"],
                event_type=event_type,
            )
            if not handled_creator:
                # FIP2 — first-invoice fulfilment for finite payment plans.
                # FIP3 — later-instalment recording, recovery from
                # payment_problem, completion transition; all inside the
                # same handler which dispatches on plan.status.
                from app.webhooks.finite_plan_handlers import (
                    handle_invoice_payment_succeeded,
                )
                handle_invoice_payment_succeeded(
                    event_object, db,
                    provider_event_id=event["id"],
                    event_livemode=event_livemode,
                )
    elif event_type == "invoice.payment_failed":
        # Stage 5A.2 — claimed first, by metadata. Starts Fresh
        # Collective's own grace window and deliberately leaves access
        # alone; the sweep ends it if nothing recovers.
        if _cmem_handlers.owns_event(event_object):
            _cmem_handlers.handle_invoice_payment_failed(
                event_object, db, event_id=event["id"],
            )
            return {"received": True}

        # Creator-subscription failure → 7-day grace. Falls through to
        # finite-plan handler if the invoice belongs to a member sub.
        from app.webhooks.creator_billing_handlers import (
            handle_invoice_payment_failed as _handle_creator_invoice_failed,
        )
        handled_creator = _handle_creator_invoice_failed(
            event_object, db,
            event_id=event["id"],
            event_type=event_type,
        )
        if not handled_creator:
            # FIP3 — later-instalment failure opens the 7-day grace
            # window. Payment_intent-level failures on the pay-in-full
            # path continue to be handled by the legacy
            # ``payment_intent.payment_failed`` branch above.
            from app.webhooks.finite_plan_handlers import (
                handle_invoice_payment_failed,
            )
            handle_invoice_payment_failed(
                event_object, db,
                provider_event_id=event["id"],
                event_livemode=event_livemode,
            )
    elif event_type == "customer.subscription.updated":
        # Stage 5A.2 — mirrors Stripe's period and cancel-at-period-end
        # onto the agreement. Status is not mirrored wholesale: the
        # grace window is Fresh Collective's own policy and is longer
        # than Stripe's ``past_due``.
        if _cmem_handlers.owns_event(event_object):
            _cmem_handlers.handle_subscription_updated(
                event_object, db, event_id=event["id"],
            )
            return {"received": True}

        # Creator-subscription only; member finite-plan subscriptions
        # do not currently subscribe to this event type. Metadata gate
        # ensures isolation regardless.
        from app.webhooks.creator_billing_handlers import (
            handle_subscription_updated as _handle_creator_sub_updated,
        )
        _handle_creator_sub_updated(
            event_object, db,
            event_id=event["id"],
            event_type=event_type,
        )
    elif event_type == "customer.subscription.deleted":
        # Stage 5A.2 — billing has stopped for good. Pauses the access
        # it bought and releases only the bookings membership alone was
        # holding. Reached whatever the feature flag says.
        if _cmem_handlers.owns_event(event_object):
            _cmem_handlers.handle_subscription_deleted(
                event_object, db, event_id=event["id"],
            )
            return {"received": True}

        # Try creator-subscription routing FIRST. If the deleted sub
        # belongs to a member finite-plan, fall through to FIP3.
        from app.webhooks.creator_billing_handlers import (
            handle_subscription_deleted as _handle_creator_sub_deleted,
        )
        handled_creator = _handle_creator_sub_deleted(
            event_object, db,
            event_id=event["id"],
            event_type=event_type,
        )
        if not handled_creator:
            # FIP3 — reconcile plan state with Stripe subscription end.
            # Distinguishes normal finite end (installments_paid ==
            # expected → completed) from abnormal end (paid < expected
            # → failed + suspend access, source-aware).
            from app.webhooks.finite_plan_handlers import (
                handle_subscription_deleted,
            )
            handle_subscription_deleted(
                event_object, db,
                provider_event_id=event["id"],
                event_livemode=event_livemode,
            )
    elif event_type == "subscription_schedule.completed":
        # FIP3 — belt-and-braces companion to subscription.deleted.
        from app.webhooks.finite_plan_handlers import (
            handle_schedule_completed,
        )
        handle_schedule_completed(
            event_object, db,
            provider_event_id=event["id"],
            event_livemode=event_livemode,
        )
    elif event_type == "charge.dispute.created":
        # FC is liable for the whole charge. If the creator's share has
        # already gone, take it back; if it has not, hold it rather than pay
        # a creator for money FC may be about to lose.
        from app.webhooks.connect_money_handlers import handle_dispute_created
        process_webhook_event(
            db,
            provider="stripe",
            provider_event_id=event["id"],
            event_type=event_type,
            handler=lambda: handle_dispute_created(event_object, db),
        )
    elif event_type == "charge.dispute.closed":
        # Handled so a dispute FC wins does not hold the creator's transfer
        # forever.
        from app.webhooks.connect_money_handlers import handle_dispute_closed
        process_webhook_event(
            db,
            provider="stripe",
            provider_event_id=event["id"],
            event_type=event_type,
            handler=lambda: handle_dispute_closed(event_object, db),
        )
    elif event_type == "transfer.reversed":
        # A reversal from the Dashboard, or by Stripe. Without this the row
        # would keep claiming ``sent`` after the money came back.
        from app.webhooks.connect_money_handlers import handle_transfer_reversed
        process_webhook_event(
            db,
            provider="stripe",
            provider_event_id=event["id"],
            event_type=event_type,
            handler=lambda: handle_transfer_reversed(event_object, db),
        )
    elif event_type == "charge.refunded":
        # Stripe refund sync — the sole MVP refund event. Stamps
        # PaymentTransaction.refunded_amount_cents / status /
        # last_refunded_at with monotonic guards. Deliberately does
        # NOT touch access — revoke remains a separate admin action
        # via the Payments received UI.
        from app.webhooks.refund_handlers import handle_charge_refunded
        handle_charge_refunded(
            event_object, db,
            provider_event_id=event["id"],
            event_created=event["created"],
            event_livemode=event_livemode,
        )
    else:
        logger.debug("Unhandled Stripe event type: %s", event_type)

    return {"received": True}


# ---------------------------------------------------------------------------
# PurchaseIntent-backed fulfilment (Stage 3+)
# ---------------------------------------------------------------------------

def _handle_purchase_intent_completed(
    session: dict, db: Session, metadata: dict,
) -> None:
    """
    checkout.session.completed for a Session created from a
    PurchaseIntent (metadata carries ``purchase_intent_id``).

    Responsibilities are deliberately narrow:

      1. Locate the intent by id (with row lock).
      2. Idempotency: skip if already ``consumed`` / ``refunded``,
         and skip mark-paid work if already ``paid``.
      3. On first delivery, transition ``pending → paid``, snapshot
         Stripe's subscription/customer IDs, and record the
         customer_details.email as ``claim_email``.
      4. If ``payer_user_id`` is set, immediately claim the intent
         for that user via the shared claim orchestrator. Otherwise
         leave the intent in ``paid`` for the frontend claim flow.

    All business logic lives in ``app.purchases.claim`` and
    ``app.creator.plan_activation``. This handler is a dispatcher.
    """
    from app.models.purchase_intent import (
        PurchaseIntent,
        PurchaseIntentKind,
        PurchaseIntentStatus,
    )
    from app.models.user import User
    from app.purchases.claim import ClaimError, claim_intent

    intent_id = metadata.get("purchase_intent_id", "")
    if not intent_id:
        logger.error(
            "purchase_intent webhook: missing purchase_intent_id in metadata "
            "session=%s", session.get("id"),
        )
        return

    intent = (
        db.query(PurchaseIntent)
        .filter(PurchaseIntent.id == intent_id)
        .with_for_update()
        .one_or_none()
    )
    if intent is None:
        # Same policy as the pathway path — event is already
        # dispatched by Stripe; log and return 200 so Stripe stops
        # retrying (retries won't help find a missing row).
        logger.error(
            "purchase_intent webhook: intent %s not found "
            "(session=%s)", intent_id, session.get("id"),
        )
        return

    # Idempotency: terminal states are safe no-ops.
    if intent.status in (
        PurchaseIntentStatus.consumed,
        PurchaseIntentStatus.refunded,
    ):
        logger.info(
            "purchase_intent webhook: intent %s already %s — skipping.",
            intent.id, intent.status.value,
        )
        return

    # Payment must actually have been made. Stripe's payment_status
    # on subscription-mode sessions is 'paid' on success and 'unpaid'
    # otherwise; refuse to progress if we somehow got the wrong event.
    payment_status = session.get("payment_status", "")
    if payment_status not in ("paid", "no_payment_required"):
        logger.warning(
            "purchase_intent webhook: payment_status=%s intent=%s "
            "session=%s — skipping.",
            payment_status, intent.id, session.get("id"),
        )
        return

    # First-time delivery: mark paid + snapshot provider IDs.
    if intent.status == PurchaseIntentStatus.pending:
        intent.status = PurchaseIntentStatus.paid
        intent.paid_at = datetime.utcnow()
        intent.provider_subscription_id = session.get("subscription")
        intent.provider_customer_id = session.get("customer")
        customer_details = session.get("customer_details") or {}
        email = (customer_details.get("email") or "").strip().lower()
        if email:
            intent.claim_email = email
        db.flush()

    # If the payer is a known Fresh Collective user, activate now.
    # Otherwise leave the intent in ``paid`` — the visitor's return
    # to /checkout/complete drives activation via the claim endpoint.
    if intent.payer_user_id:
        user = (
            db.query(User)
            .filter(User.id == intent.payer_user_id)
            .one_or_none()
        )
        if user is None:
            logger.error(
                "purchase_intent webhook: payer_user_id %s for intent "
                "%s no longer exists — leaving intent paid for claim.",
                intent.payer_user_id, intent.id,
            )
            # Persist the mark-paid so the frontend claim path can
            # still recover the purchase.
            db.commit()
            return
        try:
            claim_result = claim_intent(db, intent, user)
        except ClaimError as exc:
            # Deliberate: activation failure must NOT swallow the
            # paid status. Roll back this delivery's writes so Stripe
            # retries and the next delivery finds the intent in its
            # actual state (either still paid, if the mark-paid was
            # from a prior delivery, or still pending here).
            logger.exception(
                "purchase_intent webhook: auto-claim failed for intent "
                "%s user=%s: %s", intent.id, user.id, exc,
            )
            db.rollback()
            raise
    else:
        logger.info(
            "purchase_intent webhook: intent %s marked paid; awaiting "
            "visitor claim (no payer_user_id).", intent.id,
        )
        claim_result = None

    # Persist everything: the mark-paid transition and, when the payer
    # was known, the full activation (subscription + role + WB + audit
    # + consumption). Without this commit the SQLAlchemy session
    # rolls back on request end and none of the above survives.
    db.commit()

    # R2B: route creator.plan_activated (if the auto-claim produced
    # one) AFTER commit so ``_route_event_bg``'s fresh session sees
    # the committed event. No BackgroundTasks in the webhook path —
    # schedule sync; ``_route_event_bg`` runs inline before returning
    # to Stripe, which mirrors the R2A pattern for forgot-password.
    if claim_result is not None and claim_result.activation_event is not None:
        from app.comms.rollout import schedule_routing_if_needed
        schedule_routing_if_needed(
            None, claim_result.activation_event, "creator.plan_activated",
        )


# ---------------------------------------------------------------------------
# Standalone paid Gathering fulfilment (Stage 2B)
# ---------------------------------------------------------------------------

def _handle_gathering_ticket_completed(
    session: dict, db: Session, metadata: dict,
) -> None:
    """
    Convert a paid standalone-Gathering hold into a confirmed ticket.

    Called from `_handle_checkout_completed` when
    metadata.purchase_type == "standalone_gathering".

    All heavy lifting lives in `services.gathering_tickets.fulfil_ticket_purchase`,
    which is idempotent and holds the correct row locks. This wrapper only
    parses the Stripe payload, invokes the service, and commits.
    """
    from app.services.gathering_tickets import fulfil_ticket_purchase  # local import — avoid cycles

    session_id: str = session.get("id", "")
    payment_status: str = session.get("payment_status", "")
    if payment_status != "paid":
        logger.warning(
            "gathering ticket: payment_status=%s session=%s — skipping.",
            payment_status, session_id,
        )
        return

    txn_id = metadata.get("transaction_id", "")
    event_id = metadata.get("event_id", "")
    payer_user_id = metadata.get("payer_user_id", "")
    if not all([txn_id, event_id, payer_user_id]):
        logger.error(
            "gathering ticket: missing metadata session=%s meta=%s",
            session_id, metadata,
        )
        return

    amount_total = int(session.get("amount_total") or 0)
    currency = (session.get("currency") or "").upper()
    payment_intent_id = session.get("payment_intent") or None

    # Stripe Session doesn't expose the charge_id directly on the Session
    # object — it lives on the PaymentIntent. Leaving None here; a future
    # backfill or a PI-based webhook can populate it.
    try:
        outcome = fulfil_ticket_purchase(
            db,
            transaction_id=txn_id,
            event_id=event_id,
            payer_user_id=payer_user_id,
            stripe_amount_total=amount_total,
            stripe_currency=currency,
            stripe_payment_intent_id=payment_intent_id,
            stripe_charge_id=None,
        )
    except _gt_reasons.FulfilmentRetryable as exc:
        # May succeed next time — most often a read that raced the hold's
        # own commit. Re-raised so the endpoint returns non-2xx and Stripe
        # redelivers. This path used to be swallowed with a 200, which
        # meant a member could pay and silently receive nothing, forever,
        # with no retry and nothing surfaced.
        logger.error(
            "gathering ticket fulfilment failed (retryable): session=%s "
            "txn=%s err=%s — returning non-2xx so Stripe redelivers.",
            session_id, txn_id, exc,
        )
        db.rollback()
        raise
    except _gt_reasons.FulfilmentTerminal as exc:
        # Retrying cannot help: the amount disagrees, the transaction does
        # not exist, or the booking was already cancelled. Acknowledged
        # DELIBERATELY rather than by catching everything — recorded as
        # ``skipped`` through the shared webhook-event mechanism so it is
        # visible as "seen, did nothing" instead of counting as success.
        #
        # This is the population Q3 finds: a payment with no confirmed
        # booking. It needs a person, not another delivery.
        logger.error(
            "gathering ticket fulfilment refused (terminal): session=%s "
            "txn=%s err=%s — acknowledging; needs manual review.",
            session_id, txn_id, exc,
        )
        db.rollback()
        raise SkipWebhookEvent(
            f"gathering ticket fulfilment terminal for txn={txn_id}: {exc}"
        ) from exc

    db.commit()
    if outcome.already_fulfilled:
        logger.info(
            "gathering ticket: webhook re-delivery, no-op — txn=%s booking=%s",
            txn_id, outcome.booking.id if outcome.booking else None,
        )
    else:
        logger.info(
            "gathering ticket: fulfilled txn=%s booking=%s access_pass=%s",
            txn_id, outcome.booking.id, outcome.access_pass.id,
        )
        # Creator-facing news of the sale goes through the shared purchase
        # event, exactly as a Series, Pathway or Collective purchase does,
        # so a paid Gathering does not behave differently from every other
        # paid thing. The older in-app-only hook
        # (``trigger_event_booking_creator``) is deliberately NOT called
        # here any more: it would put a second notification in front of
        # the Creator for one purchase. That hook keeps the free and
        # creator-added booking paths, where there is no purchase to
        # announce.
        #
        # Only reached on the first fulfilment — webhook re-delivery
        # short-circuits above on ``already_fulfilled`` — and the emit's
        # dedupe key is a second guard. Email is a graceful no-op when
        # RESEND_API_KEY is unset.
        try:
            from app.comms.rollout import schedule_routing_if_needed
            from app.services.gathering_booking_emit import (
                emit_booking_confirmed,
            )
            from app.services.purchase_lifecycle_emit import (
                emit_purchase_received_creator,
            )
            from app.models.user import User as _User
            from app.models.platform import Event as _Event

            _buyer = db.query(_User).filter(_User.id == payer_user_id).first()
            _gathering = db.query(_Event).filter(_Event.id == event_id).first()
            creator_event = None
            if _buyer is not None and _gathering is not None:
                creator_event = emit_purchase_received_creator(
                    db,
                    space_id=_gathering.space_id,
                    buyer=_buyer,
                    experience_name=_gathering.title,
                    payment_mode="single",
                    amount_cents=amount_total,
                    currency=currency,
                    dedupe_key=f"purchase_received:txn:{txn_id}",
                    # A standalone ticket is booked, not joined.
                    experience_kind="gathering",
                )
            # Commit the emit, then route it. Both halves were missing
            # here, and the second hid the first: the row survived only
            # because ``emit_booking_confirmed`` below commits, which
            # made it look durable while nothing ever routed it — and on
            # a ticket with no booking row nothing committed it either.
            # Fulfilment is already committed above, so this commit
            # covers the notification alone and cannot affect the sale.
            if creator_event is not None:
                db.commit()
                schedule_routing_if_needed(
                    None, creator_event, "collective.purchase.received",
                )
            # The Collective's welcome. Buying a seat brings the payer
            # into the Collective (``gathering_tickets`` step 7), so a
            # standalone ticket is a joining path like any other and
            # owes the same greeting. Only for a first-time membership —
            # ``already_fulfilled`` has returned above, and the emit's
            # dedupe key is the second guard against a redelivery.
            if outcome.membership_first_time and _buyer is not None:
                from app.models.platform import Space as _Space
                from app.services.collective_welcome_emit import (
                    emit_collective_welcome as _emit_welcome,
                    schedule_welcome as _schedule_welcome,
                )
                _space = (
                    db.query(_Space)
                    .filter(_Space.id == outcome.transaction.space_id)
                    .first()
                )
                if _space is not None:
                    _welcome = _emit_welcome(
                        db, space=_space, member=_buyer,
                        join_source="ticket_purchase",
                    )
                    # Fulfilment committed above, so this commit covers
                    # the welcome row alone and cannot affect the sale.
                    if _welcome is not None:
                        db.commit()
                        _schedule_welcome(_welcome)
            # Comms — member booking confirmation. No BackgroundTasks in a
            # webhook, so routing dispatches synchronously. Commits and
            # routes itself; left exactly as it was.
            if outcome.booking is not None:
                emit_booking_confirmed(db, booking=outcome.booking)
        except Exception as exc:  # noqa: BLE001 — never let notify failure block fulfilment
            logger.warning(
                "gathering ticket: notification failed for txn=%s: %s",
                txn_id, exc,
            )


# ---------------------------------------------------------------------------
# Event handlers
# ---------------------------------------------------------------------------

def _notify_collected_not_delivered(
    db: Session, *, txn, space_id: str,
) -> None:
    """F8 — tell the member their payment is being looked at.

    Reuses the Phase 1 event rather than adding one. It already says
    exactly what is true here and nothing more: money was collected,
    the purchase could not be completed, no access was granted,
    nothing has been refunded, somebody is reviewing it, and please
    don't buy it again meanwhile.

    It also names no mechanism, which matters as much for this
    outcome as for the one it was written for. A member does not need
    to be told that Stripe's figure disagreed with ours — that is an
    implementation detail and, read the wrong way, an invitation to
    experiment.

    ``further_payments_stopped=False``: a pay-in-full purchase has no
    schedule, so the sentence about cancelled payments is omitted
    rather than being made technically-true-but-confusing.

    Never raises. The money record and the block are already committed
    by the caller; a comms failure must not turn a contained financial
    state into an unhandled webhook that Stripe retries forever.
    """
    try:
        from app.models.user import User as _User
        from app.models.payment_option import PaymentOption as _PO
        from app.services import purchase_lifecycle_emit as _ple

        member = (
            db.query(_User).filter(_User.id == txn.payer_user_id).first()
        )
        if member is None:
            return
        option = None
        if txn.payment_option_id:
            option = (
                db.query(_PO)
                .filter(_PO.id == txn.payment_option_id)
                .first()
            )
        ev = _ple.emit_collected_not_delivered(
            db, user=member, payment_option=option,
            amount_cents=txn.gross_amount_cents,
            currency=txn.currency,
            further_payments_stopped=False,
            transaction_id=txn.id,
        )
        db.commit()
        if ev is not None:
            from app.comms.rollout import schedule_routing_if_needed
            schedule_routing_if_needed(
                None, ev, "purchase.collected_not_delivered",
            )
    except Exception:
        logger.exception(
            "F8: could not notify payer=%s about blocked txn=%s. The "
            "payment record and the block are already committed; only "
            "the message is missing.",
            getattr(txn, "payer_user_id", None), getattr(txn, "id", None),
        )


def _handle_checkout_completed(
    session: dict, db: Session, *, event_livemode: bool = False,
    event_id: str | None = None,
) -> None:
    """
    checkout.session.completed — payment confirmed by Stripe.

    Idempotency: rows are locked with SELECT FOR UPDATE before mutation.
    Re-delivered events that arrive after status==succeeded are skipped cleanly.

    ``event_livemode`` is threaded down to the FIP2 finite-plan setup
    handler so it can reject a mode-mismatched event before touching
    the plan (test event on a live plan or vice versa). The pay-in-
    full path does not currently mode-check, matching pre-FIP2
    behaviour.
    """
    session_id: str = session.get("id", "")
    payment_status: str = session.get("payment_status", "")
    payment_intent_id: str | None = session.get("payment_intent")
    metadata: dict = session.get("metadata") or {}

    transaction_id: str = metadata.get("transaction_id", "")
    payer_user_id: str = metadata.get("payer_user_id", "")

    # ---------------------------------------------------------------
    # Purchase-type discriminator (added Stage 2B for paid Gatherings).
    # Standalone ticket purchases have their own fulfilment path that
    # does NOT create pathway entitlements or space memberships.
    # ---------------------------------------------------------------
    if metadata.get("purchase_type") == "standalone_gathering":
        # Run through the shared webhook-event mechanism. It gives two
        # things this path lacked: deduplication keyed on Stripe's own
        # event id (the fix now spans booking, transaction and pass, so
        # row-lock-only idempotency is thinner than it was), and a place
        # to record a TERMINAL fulfilment refusal as ``skipped`` —
        # acknowledged on purpose, and visibly distinct from success.
        #
        # A retryable failure propagates out of here so the endpoint
        # returns non-2xx and Stripe redelivers.
        if event_id:
            process_webhook_event(
                db,
                provider="stripe",
                provider_event_id=event_id,
                event_type="checkout.session.completed",
                handler=lambda: _handle_gathering_ticket_completed(
                    session, db, metadata,
                ),
            )
        else:  # pragma: no cover — every real delivery carries an id
            _handle_gathering_ticket_completed(session, db, metadata)
        return

    # ---------------------------------------------------------------
    # FIP2 — finite payment plan setup completion. Session was
    # created via ``services/finite_plan_orchestration.py`` with
    # ``mode='setup'`` and metadata carrying ``purchase_plan_id``.
    # Handler creates the Stripe SubscriptionSchedule + persists
    # provider ids on the plan; DOES NOT grant access. Access is
    # granted by the FIRST ``invoice.payment_succeeded`` event.
    # ---------------------------------------------------------------
    if metadata.get("purchase_type") == "finite_plan_setup":
        from app.webhooks.finite_plan_handlers import (
            handle_finite_plan_setup_completed,
        )
        # ``event_livemode`` came in from the top-level dispatcher —
        # the finite-plan handler enforces plan.stripe_mode alignment
        # before persisting any Stripe provider ids.
        handle_finite_plan_setup_completed(
            session, db, metadata,
            event_livemode=event_livemode,
        )
        return

    # ---------------------------------------------------------------
    # FIP4B2 — finite payment plan REPAIR setup completion. Session
    # was created via ``services/finite_plan_repair.create_repair_setup_session``
    # (invoked by ``POST /api/finite-plan/repair-session``) with
    # ``mode='setup'`` bound to the plan's existing Customer and
    # metadata carrying ``purchase_plan_id`` + ``payer_user_id``.
    # Handler swaps the default PaymentMethod on the Customer +
    # SubscriptionSchedule + Subscription (all three surfaces),
    # then retries the plan's overdue invoice. Does NOT create a
    # new SubscriptionSchedule, does NOT create a new PurchasePlan,
    # does NOT grant access. Access changes flow through the
    # existing FIP3 ``invoice.payment_succeeded`` pipeline.
    # ---------------------------------------------------------------
    if metadata.get("purchase_type") == "finite_plan_repair":
        from app.webhooks.finite_plan_handlers import (
            handle_finite_plan_repair_completed,
        )
        handle_finite_plan_repair_completed(
            session, db, metadata,
            event_livemode=event_livemode,
        )
        return

    # ---------------------------------------------------------------
    # PurchaseIntent-backed sessions (Stage 3+). The presence of
    # ``purchase_intent_id`` in metadata means the Session was
    # created via ``app.purchases.checkout``; dispatch to the
    # dedicated handler which routes further by intent.kind.
    # ---------------------------------------------------------------
    if metadata.get("purchase_intent_id"):
        _handle_purchase_intent_completed(session, db, metadata)
        return

    pathway_id: str = metadata.get("pathway_id", "")
    space_id: str = metadata.get("space_id", "")
    payment_option_id: str = metadata.get("payment_option_id", "")
    payment_option_schedule_id: str = metadata.get("payment_option_schedule_id", "")

    # ``pathway_id`` in metadata is a *legacy* hint used by
    # ``/api/checkout/pathway`` sessions. Only truly required for
    # the option-less pre-PaymentOptions purchase path — with any
    # ``payment_option_id`` on the Session the resolver derives
    # everything it needs from the option's grants (or legacy
    # shadow columns, when the option isn't grant-ready). The
    # unified checkout endpoint (B4B) writes no ``pathway_id``
    # metadata for option-based purchases.
    required_meta = [transaction_id, payer_user_id, space_id]
    if not payment_option_id:
        required_meta.append(pathway_id)
    if not all(required_meta):
        logger.error(
            "checkout.session.completed missing metadata: session=%s meta=%s",
            session_id, metadata,
        )
        return

    if payment_status != "paid":
        logger.warning(
            "checkout.session.completed payment_status=%s session=%s — skipping.",
            payment_status, session_id,
        )
        return

    # --- Lock transaction row to prevent concurrent duplicate processing -----
    # with_for_update() issues SELECT ... FOR UPDATE, serialising concurrent
    # webhook deliveries for the same session. The second delivery will wait
    # for the first to commit, then see status==succeeded and return early.
    txn = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.provider_checkout_session_id == session_id)
        .with_for_update()
        .first()
    )
    if txn is None:
        # Fallback: look up by transaction_id from metadata (handles edge case
        # where session_id was not stored before server restart)
        txn = (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.id == transaction_id)
            .with_for_update()
            .first()
        )

    if txn is None:
        logger.error(
            "checkout.session.completed: no PaymentTransaction found session=%s txn_id=%s",
            session_id, transaction_id,
        )
        return

    # --- Idempotency: already applied? --------------------------------------
    # A txn whose fulfilment already committed (``fulfilment_status
    # == applied``) is a re-delivery we skip entirely. A txn whose
    # payment succeeded but fulfilment is ``blocked`` (missing FK
    # target, resolver fatal_error) is deliberately allowed to fall
    # through — Stripe re-delivery is the natural retry once the
    # underlying data is fixed.
    if txn.fulfilment_status == PaymentFulfilmentStatus.applied:
        logger.info(
            "checkout.session.completed: already applied session=%s txn=%s — skipping.",
            session_id, txn.id,
        )
        return

    # F8 — a confirmed amount mismatch needs a person, and keeps
    # needing one however many times Stripe redelivers.
    #
    # This guard is load-bearing in a way that is easy to miss. The
    # mismatch branch below rewrites ``gross_amount_cents`` to the
    # amount actually collected, which is correct for every figure
    # that reads it — and means the *next* delivery would compare the
    # collected amount against itself, find them equal, and fulfil.
    # The purchase would quietly complete at a price nobody agreed to.
    #
    # So once a mismatch is recorded, this path refuses outright.
    # Resolution is deliberately outside the webhook: refund through
    # Stripe, or deliver the purchase by hand through the existing
    # Grant Access flow, which writes ``applied`` only after really
    # creating the entitlements. Neither happens by redelivery.
    #
    # ``amount_unverifiable`` is deliberately NOT caught here — that
    # is the case a redelivery is supposed to resolve.
    if _fbr.is_amount_mismatch(txn.fulfilment_blocked_reason):
        logger.error(
            "checkout.session.completed: txn=%s is blocked on a "
            "confirmed amount mismatch (%s) and will not be fulfilled "
            "by redelivery. Resolve it by refunding in Stripe or "
            "granting access deliberately.",
            txn.id, txn.fulfilment_blocked_reason,
        )
        return

    # --- F8: did Stripe collect what this purchase expected? ---------------
    #
    # Until this check existed, the Payment Option path read
    # ``metadata``, ``payment_status`` and ``payment_intent`` and never
    # read ``amount_total``. Every downstream figure — platform fee,
    # creator earnings, transfer, reporting — came from the amount
    # decided when the Session was *created*, and any drift was
    # absorbed in silence. A Dashboard coupon, automatic tax or a
    # settlement difference all produce that drift.
    #
    # The comparison is against the purchase snapshot on the
    # transaction (already net of any discount), never the creator's
    # current catalogue price: repricing an experience mid-checkout
    # does not change what this member agreed to pay, and re-deriving
    # the expected figure would turn the creator's edit into a
    # mismatch.
    #
    # Same function the standalone ticket path uses, so the two cannot
    # drift apart.
    _amount_check = _amount_verification.verify_collected_amount(
        expected_cents=txn.gross_amount_cents,
        expected_currency=txn.currency,
        actual_cents=(
            None if session.get("amount_total") is None
            else int(session["amount_total"])
        ),
        actual_currency=session.get("currency"),
    )
    if not _amount_check.ok:
        _unverifiable = (
            _amount_check.verdict
            is _amount_verification.AmountVerdict.UNAVAILABLE
        )

        # Money was collected either way, so the payment is recorded as
        # succeeded and the *access* is what gets withheld. Writing the
        # record first and committing it is the Phase 1 rule: the
        # durable fact that money arrived must not depend on anything
        # that happens afterwards.
        txn.status = PaymentTransactionStatus.succeeded
        txn.provider_checkout_session_id = session_id
        txn.provider_payment_intent_id = payment_intent_id
        txn.fulfilment_status = PaymentFulfilmentStatus.blocked

        if _unverifiable:
            # Nothing is known about the money except that it arrived.
            # The amounts are left exactly as the purchase recorded
            # them, because inventing a figure would be worse than
            # carrying the agreed one through a retry that is expected
            # to resolve it.
            txn.fulfilment_blocked_reason = (
                _fbr.TEMPORARY_AMOUNT_UNVERIFIABLE
            )
        else:
            # A confirmed mismatch. ``gross_amount_cents`` becomes the
            # amount **actually collected**, and this is the
            # correction the first version of F8 got wrong.
            #
            # Keeping the agreed figure here looked like preserving
            # evidence and was in fact mis-stating money in every
            # surface that reads this column: admin revenue totals,
            # Creator Studio "Payments received", gross transaction
            # volume, the member's own notification, and — worst —
            # ``refund_routes``, where the refundable ceiling is
            # ``gross_amount_cents - refunded_amount_cents``. On an
            # expected A$100 against a collected A$90 that ceiling
            # would have permitted refunding ten dollars Fresh
            # Collective never received.
            #
            # The agreed figure is preserved in the reason suffix
            # below and in full in ``notes`` — but it is preserved as
            # *history*, not used as the amount of a payment.
            _agreed_cents = txn.gross_amount_cents
            _agreed_currency = txn.currency

            txn.gross_amount_cents = _amount_check.actual_cents
            if _amount_check.actual_currency:
                # Accurate over convenient: a row must not report an
                # amount in a currency it does not name. A
                # non-AUD row is excluded from AUD payout queries by
                # construction, and is blocked besides.
                txn.currency = _amount_check.actual_currency
            # Derived figures follow the money they are derived from.
            # Left as-is they would describe a payment that did not
            # happen, and would be the numbers used if an
            # administrator later resolved this by delivering the
            # purchase.
            _fee, _net = _platform_fee.split(
                txn.gross_amount_cents, txn.platform_fee_basis_points or 0,
            )
            txn.platform_fee_cents = _fee
            txn.net_creator_amount_cents = _net
            txn.net_platform_amount_cents = _fee
            # Machine-readable, within the column's 200 characters, so
            # the agreement survives as data rather than only as prose.
            txn.fulfilment_blocked_reason = _fbr.amount_mismatch(
                expected_cents=_agreed_cents,
                expected_currency=_agreed_currency,
            )

        txn.notes = (
            f"{(txn.notes + chr(10)) if txn.notes else ''}"
            f"{_amount_check.describe()}"
        )[:4000]
        txn.updated_at = datetime.utcnow()
        db.commit()
        logger.error(
            "checkout.session.completed: F8 %s session=%s txn=%s — %s "
            "No access granted and no creator earnings released.",
            "UNVERIFIABLE" if _unverifiable else "AMOUNT MISMATCH",
            session_id, txn.id, _amount_check.describe(),
        )

        if _unverifiable:
            # Nothing is known to be wrong — only that we cannot tell.
            # The record is committed above, so raising here costs no
            # evidence and buys a redelivery: Stripe retries on a
            # non-2xx, and a complete payload fulfils normally through
            # the blocked-falls-through idempotency rule.
            raise RuntimeError(
                f"F8: amount unverifiable for txn={txn.id}; "
                "returning non-2xx so Stripe redelivers."
            )

        # A confirmed mismatch needs a person, not another delivery.
        # The member is told their payment is being looked at, using
        # the Phase 1 event — which says money was taken, nothing was
        # delivered, nothing has been refunded and somebody is on it,
        # and names no mechanism.
        _notify_collected_not_delivered(db, txn=txn, space_id=space_id)
        return

    # --- Retrieve the actual Stripe processing fee, and the charge ----------
    # Reporting only, for every payout model. The creator's transfer is
    # ``net_creator_amount_cents`` and does not reference this, because
    # Fresh Collective absorbs the processing cost — so an unknown fee no
    # longer holds up a transfer. It is still worth reading here, while the
    # PaymentIntent is already in hand, and ``fc_connect_transfer_sweeper``
    # reconciles any row this could not price.
    #
    # ``payment_intent_status`` decides whether the money is actually in.
    # Checkout completing is not the same as the payment succeeding for
    # delayed-notification methods, and FC must not send its own money
    # before the customer's has arrived.
    processing_fee_cents: int | None = None
    payment_intent_status: str | None = None
    charge_id: str | None = None
    if payment_intent_id:
        try:
            pi = stripe.PaymentIntent.retrieve(
                payment_intent_id,
                expand=["latest_charge.balance_transaction"],
            )
            payment_intent_status = getattr(pi, "status", None)
            charge = getattr(pi, "latest_charge", None)
            if charge:
                charge_id = (
                    charge if isinstance(charge, str)
                    else getattr(charge, "id", None)
                )
                bt = getattr(charge, "balance_transaction", None)
                if bt and hasattr(bt, "fee"):
                    processing_fee_cents = int(bt.fee)
        except Exception as exc:
            logger.warning("Could not retrieve Stripe processing fee: %s", exc)

    # --- Discount reservation → permanent redemption -------------------------
    # Inside this transaction on purpose: the redemption lands with the
    # fulfilment or not at all. Deliberately NOT clock-checked — Stripe
    # retries for days and our own processing can lag, so a completion
    # arriving after the reservation's nominal expiry is still a
    # completion. Refusing it would take the member's money and spend
    # their code on nothing.
    _reservation = _discount_reservations.find_by_session(db, session_id)
    if _reservation is not None:
        _discount_reservations.convert_to_redemption(
            db,
            reservation=_reservation,
            payment_transaction_id=txn.id,
            now=datetime.utcnow(),
            commit=False,
        )

    # --- Update transaction to succeeded ------------------------------------
    now = datetime.utcnow()
    txn.status = PaymentTransactionStatus.succeeded
    # BI-1 — the observed settlement moment, which until now was only
    # inferable from ``created_at`` (checkout start) or ``updated_at``
    # (any later touch, including a refund).
    business_events.mark_settled(
        db, txn, occurred_at=now, settlement_path="stripe_checkout",
    )
    txn.provider_checkout_session_id = session_id   # ensure it's set (fallback path)
    txn.provider_payment_intent_id = payment_intent_id
    txn.processing_fee_cents = processing_fee_cents
    # The transfer's ``source_transaction``. Ties a Connect transfer to
    # the charge that funds it, so Stripe holds it until those funds are
    # available rather than refusing for insufficient balance.
    if charge_id and not txn.provider_charge_id:
        txn.provider_charge_id = charge_id
    # Only manual rows enter FC's payout bookkeeping. A Connect row was
    # created ``not_applicable`` precisely because its creator share
    # reaches them through Stripe, and overwriting that here put it back
    # into the manual queue — where the admin "Pending Payouts" total and
    # the creator's own "pending payout" figure both counted money Stripe
    # had already sent. ``connect_transfer_status`` is the authority for
    # those rows; see ``connect_payout_model.manual_payout_applies``.
    if txn.payout_model != PayoutModel.connect.value:
        txn.payout_status = PayoutStatus.pending
    txn.updated_at = now

    # --- Store schedule_id on transaction (best-effort) -----------------------
    if payment_option_schedule_id and txn.payment_option_schedule_id is None:
        sched = (
            db.query(PaymentOptionSchedule)
            .filter(PaymentOptionSchedule.id == payment_option_schedule_id)
            .first()
        )
        if sched:
            txn.payment_option_schedule_id = sched.id

    # --- Resolve payment option for term_pass expiry / grants_pathway_id -----
    payment_option: PaymentOption | None = None
    if payment_option_id:
        payment_option = db.query(PaymentOption).filter(PaymentOption.id == payment_option_id).first()
        if not payment_option:
            logger.warning(
                "checkout.session.completed: payment_option %s not found — proceeding without option",
                payment_option_id,
            )

    # ── Delegate fulfilment to the shared service. Phase 1: if the
    #    ledger row carries a ``snapshot_grants_json`` populated at
    #    checkout-session creation, use it verbatim so a Creator
    #    edit to the Payment Option's grants between "Pay" and this
    #    webhook cannot silently alter the fulfilment. Falls back
    #    to the live resolver when the snapshot is absent (pre-
    #    migration rows, free-path, or a resolver hiccup at
    #    checkout time). The atomicity contract (resolve → validate
    #    → apply) is the same regardless of which path picks the
    #    intent. ──
    if txn.snapshot_grants_json is not None:
        try:
            snapshot_intent = deserialise_intent(txn.snapshot_grants_json)
            resolution = FulfilmentResolution(intent=snapshot_intent)
            logger.info(
                "checkout.session.completed: fulfilling from snapshot session=%s txn=%s",
                session_id, txn.id,
            )
        except Exception as exc:
            # Malformed snapshot is a bug — do NOT silently swallow
            # it. Block the fulfilment so operator intervention can
            # decide whether to hand-fulfil or re-run after fixing
            # the snapshot payload. Stripe re-delivery will re-hit
            # this path.
            txn.fulfilment_status = PaymentFulfilmentStatus.blocked
            txn.fulfilment_blocked_reason = (
                _fbr.TEMPORARY_SNAPSHOT_UNREADABLE
            )
            db.commit()
            logger.exception(
                "checkout.session.completed: snapshot deserialisation failed "
                "session=%s txn=%s — %s",
                session_id, txn.id, exc,
            )
            return
    else:
        resolution = resolve_intent_for_option(
            db,
            payment_option=payment_option,
            metadata_pathway_id=pathway_id or None,
            now=now,
        )

    # ── Resolver-side hard error (e.g. series-attached option
    # pointing at a missing Series row). Payment succeeded, so the
    # txn's status update commits — but we mark
    # ``fulfilment_status='blocked'`` so operational tooling can
    # surface the state and a subsequent Stripe re-delivery (after
    # the data is fixed) can retry via the applied-vs-blocked
    # idempotency check above. ──
    if resolution.fatal_error:
        txn.fulfilment_status = PaymentFulfilmentStatus.blocked
        txn.fulfilment_blocked_reason = _fbr.TEMPORARY_RESOLVER_ERROR
        db.commit()
        logger.error(
            "checkout.session.completed: blocked session=%s txn=%s — %s",
            session_id, txn.id, resolution.fatal_error,
        )
        return

    # ── Pre-write validation. Every FK target the intent references
    # is checked against the DB *before any writes happen*. A
    # missing target means the whole bundle is blocked; the
    # applier is never called with a bad intent. ──
    validation = validate_intent(db, resolution.intent)
    if not validation.ok:
        txn.fulfilment_status = PaymentFulfilmentStatus.blocked
        txn.fulfilment_blocked_reason = _fbr.TEMPORARY_VALIDATION_FAILED
        db.commit()
        logger.error(
            "checkout.session.completed: blocked session=%s txn=%s — %s",
            session_id, txn.id, "; ".join(validation.errors),
        )
        return

    # ── Eligibility, re-checked. The same rule ran before Stripe was
    # ever opened (Rule E), so reaching a refusal here means the
    # buyer's eligibility changed while they were inside Checkout — a
    # creator banning them mid-payment. The money has already moved,
    # so the safe response is to write no grants and mark the
    # transaction ``blocked``, which is what operational tooling
    # already surfaces for every other unfulfillable purchase.
    #
    # Only membership-DEPENDENT purchases are refused. A ``one_time``
    # Pathway, an Offering or a ticket does not read membership, so it
    # is delivered as promised — refusing those would create the very
    # charged-and-given-nothing outcome this check exists to prevent.
    #
    # Recoverable, deliberately: if the creator lifts the block, a
    # Stripe re-delivery or a manual replay fulfils it through the
    # applied-vs-blocked idempotency check above. Nothing here calls
    # Stripe, cancels anything or refunds anything.
    _ineligible = _co.membership_undeliverable_reason(
        db,
        user_id=payer_user_id,
        space_id=space_id,
        payment_option=payment_option,
    )
    if _ineligible is not None:
        txn.fulfilment_status = PaymentFulfilmentStatus.blocked
        txn.fulfilment_blocked_reason = _fbr.ineligible(_ineligible)
        db.commit()
        logger.error(
            "checkout.session.completed: blocked session=%s txn=%s — buyer "
            "became ineligible for membership (%s) after checkout began. "
            "Payment stands and no access was granted; needs a human "
            "decision: lift the restriction and replay, or refund via "
            "Stripe.",
            session_id, txn.id, _ineligible,
        )
        return

    # ── Apply. All-or-nothing: any raise during apply propagates
    # out (rolling back the whole in-memory session, including the
    # txn.status='succeeded' update above); Stripe re-delivers on
    # 5xx and we get another attempt. On success we set
    # ``fulfilment_status='applied'`` and commit the whole bundle
    # in one shot. ──
    try:
        result = apply_intent(
            db,
            intent=resolution.intent,
            txn=txn,
            payer_user_id=payer_user_id,
            space_id=space_id,
            payment_option_id=payment_option.id if payment_option is not None else None,
            payment_option_schedule_id=payment_option_schedule_id or None,
            session_id=session_id,
            payment_intent_id=payment_intent_id,
            now=now,
        )
        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        # R3 — emit ``purchase.completed`` (payment_mode='single')
        # after apply_intent succeeds and before commit, so the event
        # rolls back atomically if commit fails. Idempotency: the
        # ``fulfilment_status == applied`` short-circuit at the top of
        # this handler prevents this path from running twice for the
        # same checkout session, so no duplicate email is possible on
        # webhook replay. Skipped when we don't have a member (rare
        # legacy path).
        from app.services import purchase_lifecycle_emit as _r3
        from app.models.user import User as _User
        _member = db.query(_User).filter(_User.id == payer_user_id).first()
        purchase_completed_event = None
        creator_event = None
        welcome_event = None
        if _member is not None:
            purchase_completed_event = _r3.emit_purchase_completed(
                db, user=_member, payment_option=payment_option,
                payment_mode="single",
                amount_cents=txn.gross_amount_cents,
                currency=txn.currency,
                # What was actually granted, so the confirmation can
                # name it. Passed rather than re-derived: this is the
                # outcome, and the Option may be edited later.
                fulfilment_result=result,
            )
            # Stage 3E.2 — and the same purchase in Your World, as
            # personal activity. One entry for the purchase, carrying
            # its own timestamp: the Pathway's publication moment is a
            # different event and stays where it is.
            try:
                from app.services import (
                    activity_producers as _activity_producers,
                )
                from app.services.purchase_included_summary import (
                    build_included_summary,
                )

                _included = build_included_summary(
                    db, result=result, payer_user_id=payer_user_id,
                ).as_payload()
                _activity_producers.record_purchase_fulfilled(
                    db,
                    member_user_id=payer_user_id,
                    space_id=txn.space_id,
                    option_name=(
                        payment_option.name if payment_option else None
                    ),
                    included=_included,
                    dedupe_id=txn.id,
                )
            except Exception:  # pragma: no cover — never block fulfilment
                logger.exception(
                    "purchase activity failed for txn=%s", txn.id,
                )
            # And the other side of it: the Collective's leaders hear that
            # a paid signup succeeded. One per purchase — this is the
            # fulfilment of the SALE, not of the entitlements or the
            # bookings it fans out into, so a Term pass covering thirty
            # Gatherings still produces exactly one. Same idempotency as
            # above, plus a dedupe key on the transaction id.
            creator_event = _r3.emit_purchase_received_creator(
                db,
                space_id=space_id,
                buyer=_member,
                experience_name=_r3.resolve_context(
                    db, user=_member, payment_option=payment_option,
                ).experience_name,
                payment_mode="single",
                amount_cents=txn.gross_amount_cents,
                currency=txn.currency,
                dedupe_key=f"purchase_received:txn:{txn.id}",
                session_count=len(resolution.intent.bookings) or None,
                # What the option attaches to decides the verb: an
                # Offering is purchased, a Pathway joined, a Series
                # joined. ``None`` when there is no option, which falls
                # back to the original wording.
                experience_kind=(
                    payment_option.attaches_to_kind
                    if payment_option is not None else None
                ),
            )
            # The Collective's welcome, for a first-time member only.
            # Emitted here beside the other two rather than inside
            # ``apply_intent``: the dedupe insert opens a SAVEPOINT, and
            # that cannot run inside fulfilment's own transaction
            # context. Routed after the commit below.
            if getattr(result, "membership_first_time", False):
                from app.models.platform import Space as _Space
                from app.services.collective_welcome_emit import (
                    emit_collective_welcome as _emit_welcome,
                )
                _space = db.query(_Space).filter(_Space.id == space_id).first()
                if _space is not None:
                    welcome_event = _emit_welcome(
                        db, space=_space, member=_member,
                        join_source="purchase",
                    )
        db.commit()
    except Exception:
        # Unexpected DB error during apply → roll back the whole
        # in-memory session (including the txn status/fulfilment
        # updates) and re-raise. FastAPI returns 500; Stripe retries.
        db.rollback()
        logger.exception(
            "checkout.session.completed: apply raised session=%s txn=%s — "
            "rolling back for Stripe retry", session_id, txn.id,
        )
        raise

    if purchase_completed_event is not None:
        from app.comms.rollout import schedule_routing_if_needed
        schedule_routing_if_needed(
            None, purchase_completed_event, "purchase.completed",
        )
    # The creator side needs routing too, and this is where it was
    # missing: the event row was written and committed, and then nothing
    # ever turned it into intents. In production that is a
    # ``communication_events`` row with no ``communication_intents`` at
    # all — silent, and invisible unless you go looking for the absence.
    # Same shape as the finite-plan path, which is why that path worked
    # and this one did not. After the commit, deliberately: routing
    # dispatches synchronously here and must never run against state
    # that could still roll back.
    if creator_event is not None:
        from app.comms.rollout import schedule_routing_if_needed
        schedule_routing_if_needed(
            None, creator_event, "collective.purchase.received",
        )
    # Routed only after the commit — a welcome must never describe a
    # membership that then rolled back. ``None`` whenever the buyer was
    # already a member, was reactivated rather than created, or the
    # Collective has welcomes switched off.
    if welcome_event is not None:
        from app.services.collective_welcome_emit import schedule_welcome
        schedule_welcome(welcome_event)

    # Singular ``entitlement`` field in the summary line is kept
    # for log-scraping compatibility with the pre-B3 format.
    # Multi-entitlement purchases log the id list.
    ent_summary = (
        result.entitlements[0].id if len(result.entitlements) == 1
        else [e.id for e in result.entitlements] or None
    )
    logger.info(
        "checkout.session.completed: %s txn=%s entitlement=%s user=%s pathway=%s",
        result.status.upper() if isinstance(result.status, str) else result.status,
        txn.id,
        ent_summary,
        payer_user_id,
        pathway_id,
    )

    # ── Connect: send the creator their share. LAST, and deliberately
    #    outside the try/except above, so the ordering is structural rather
    #    than a convention someone could reorder:
    #
    #      fulfilment first, transfer second
    #
    #    The member's access is already committed. A transfer that fails
    #    cannot roll it back, and a transfer is never attempted before the
    #    purchase it belongs to is real. ──
    _attempt_connect_transfer(
        db,
        payment_transaction_id=txn.id,
        payment_intent_status=payment_intent_status,
        source="checkout.session.completed",
    )


def _attempt_connect_transfer(
    db: Session,
    *,
    payment_transaction_id: str,
    payment_intent_status: str | None,
    source: str,
) -> None:
    """Mark a Connect row owed and try to send it, swallowing every failure.

    Called after fulfilment has committed. Nothing here may raise: the
    member's purchase is already real, and turning a transfer problem into a
    5xx would have Stripe re-deliver a fulfilment that has nothing left to
    do. Failures are recorded on the row and retried by the sweeper.

    ``payment_intent_status`` is the gate. Only ``succeeded`` means the
    customer's money has actually arrived — Checkout completing is not the
    same thing for delayed-notification methods, and FC must not send its
    own money ahead of the payment. Anything else leaves the row
    ``awaiting_payment`` for the async success event to pick up.
    """
    from app.services import connect_transfers

    try:
        txn = (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.id == payment_transaction_id)
            .first()
        )
        if txn is None or txn.payout_model != PayoutModel.connect.value:
            return

        if payment_intent_status != "succeeded":
            logger.info(
                "connect transfer: txn=%s not yet payable via %s "
                "(payment_intent status=%r) — leaving it awaiting payment",
                payment_transaction_id, source, payment_intent_status,
            )
            return

        if not connect_transfers.mark_transfer_owed(db, txn):
            # Either already owed/sent, or the fee is still unknown. The
            # sweeper resolves both; nothing is estimated here.
            db.commit()
            return
        db.commit()

        connect_transfers.execute_transfer(
            db, payment_transaction_id=payment_transaction_id,
        )
    except Exception:
        # Never propagate. The purchase stands; the transfer is retried.
        db.rollback()
        logger.exception(
            "connect transfer: attempt via %s raised for txn=%s — the purchase "
            "is unaffected and the sweeper will retry",
            source, payment_transaction_id,
        )


def _handle_async_payment_succeeded(session: dict, db: Session) -> None:
    """``checkout.session.async_payment_succeeded`` — the delayed money landed.

    Fulfilment already happened on ``checkout.session.completed``; what was
    deliberately not done then is the transfer, because the payment had not
    succeeded yet. This is where that gets picked up.

    The fee is re-read here rather than trusted from earlier: a
    balance transaction only exists once the charge settles, which for a
    delayed method is precisely what has just happened.
    """
    session_id = session.get("id", "")
    payment_intent_id = session.get("payment_intent")
    transaction_id = (session.get("metadata") or {}).get("transaction_id", "")

    txn = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.provider_checkout_session_id == session_id)
        .first()
    )
    if txn is None and transaction_id:
        txn = (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.id == transaction_id)
            .first()
        )
    if txn is None:
        logger.warning(
            "checkout.session.async_payment_succeeded: no transaction for "
            "session=%s", session_id,
        )
        return
    if txn.payout_model != PayoutModel.connect.value:
        return

    payment_intent_status: str | None = None
    if payment_intent_id:
        try:
            pi = stripe.PaymentIntent.retrieve(
                payment_intent_id, expand=["latest_charge.balance_transaction"],
            )
            payment_intent_status = getattr(pi, "status", None)
            charge = getattr(pi, "latest_charge", None)
            if charge:
                cid = charge if isinstance(charge, str) else getattr(charge, "id", None)
                if cid and not txn.provider_charge_id:
                    txn.provider_charge_id = cid
                bt = getattr(charge, "balance_transaction", None)
                if bt and hasattr(bt, "fee") and txn.processing_fee_cents is None:
                    txn.processing_fee_cents = int(bt.fee)
            db.commit()
        except Exception as exc:
            logger.warning(
                "checkout.session.async_payment_succeeded: could not read the "
                "payment for session=%s: %s", session_id, exc,
            )
            db.rollback()

    _attempt_connect_transfer(
        db,
        payment_transaction_id=txn.id,
        payment_intent_status=payment_intent_status,
        source="checkout.session.async_payment_succeeded",
    )


def _handle_async_payment_failed(session: dict, db: Session) -> None:
    """``checkout.session.async_payment_failed`` — the delayed money never came.

    Recorded rather than acted on. The row stays ``awaiting_payment``, which
    already means "no transfer is due", so there is nothing to undo — the
    point of logging it is that a Connect row which never becomes payable
    should be explainable later.
    """
    session_id = session.get("id", "")
    txn = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.provider_checkout_session_id == session_id)
        .first()
    )
    if txn is None or txn.payout_model != PayoutModel.connect.value:
        return
    logger.warning(
        "checkout.session.async_payment_failed: txn=%s will never be payable "
        "(transfer status stays %s)", txn.id, txn.connect_transfer_status,
    )


def _handle_checkout_expired(session: dict, db: Session) -> None:
    """
    checkout.session.expired — member did not complete checkout within the session window.
    Cancel the pending PaymentTransaction if it still exists and is still pending.

    For standalone-gathering purchases the hold row on `event_bookings`
    must ALSO be cancelled so the seat is released for someone else.
    Delegates to `services.gathering_tickets.release_hold_for_transaction`
    which handles both txn + booking atomically and is idempotent.
    """
    session_id: str = session.get("id", "")

    # ---------------------------------------------------------------
    # FIP2 — a finite payment plan's setup Session. These carry no
    # PaymentTransaction (nothing is charged until the first invoice),
    # so the lookup below would find nothing and this handler would
    # return having done nothing — which is exactly how an abandoned
    # weekly checkout came to block its Payment Option permanently.
    # Routed first, and returns, so every other checkout type keeps
    # the behaviour it has always had.
    # ---------------------------------------------------------------
    metadata: dict = session.get("metadata") or {}
    if metadata.get("purchase_type") == "finite_plan_setup":
        from app.webhooks.finite_plan_handlers import (
            handle_finite_plan_setup_expired,
        )
        handle_finite_plan_setup_expired(session, db, metadata)
        return

    txn = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.provider_checkout_session_id == session_id)
        .with_for_update()
        .first()
    )
    if txn is None or txn.status != PaymentTransactionStatus.pending:
        return

    if txn.transaction_type == PaymentTransactionType.gathering_ticket_purchase:
        from app.services.gathering_tickets import release_hold_for_transaction  # local import — avoid cycles
        release_hold_for_transaction(
            db,
            transaction_id=txn.id,
            final_status=PaymentTransactionStatus.cancelled,
            reason=_gt_reasons.CANCEL_CHECKOUT_EXPIRED,
        )
        db.commit()
        logger.info("checkout.session.expired: released gathering hold txn=%s session=%s",
                    txn.id, session_id)
        return

    txn.status = PaymentTransactionStatus.cancelled
    txn.payout_status = PayoutStatus.not_applicable
    txn.updated_at = datetime.utcnow()
    db.commit()

    # Stripe has told us this session is dead, which is the positive
    # knowledge a discount slot needs before it can go to someone else.
    # This is the fast path; without it the slot would wait out its window
    # and then need a verification round trip to reach the same answer.
    _reservation = _discount_reservations.find_by_session(db, session_id)
    if _reservation is not None:
        _discount_reservations.release(
            db, reservation=_reservation,
            reason="stripe_session_expired_webhook", now=datetime.utcnow(),
        )

    logger.info("checkout.session.expired: cancelled txn=%s session=%s", txn.id, session_id)


def _handle_payment_failed(payment_intent: dict, db: Session) -> None:
    """
    payment_intent.payment_failed — Stripe could not collect payment.

    Lookup strategy:
      1. transaction_id from payment intent metadata (set via payment_intent_data at session creation)
      2. provider_payment_intent_id (set once checkout.session.completed fires — usually not needed here)

    Note: For Stripe Checkout, this event fires when the customer's payment attempt
    fails mid-session (e.g. card declined). Stripe will let them retry within the
    same session. The session only fully fails once it expires, at which point
    checkout.session.expired fires. This handler is a belt-and-suspenders cleanup.
    """
    pi_id: str = payment_intent.get("id", "")
    pi_metadata: dict = payment_intent.get("metadata") or {}
    txn_id_from_meta: str = pi_metadata.get("transaction_id", "")

    txn = None

    # Primary: look up by transaction_id embedded in PI metadata
    if txn_id_from_meta:
        txn = (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.id == txn_id_from_meta)
            .with_for_update()
            .first()
        )

    # Fallback: look up by PI ID (only works if checkout.session.completed already ran,
    # which shouldn't happen here, but covers edge cases)
    if txn is None and pi_id:
        txn = (
            db.query(PaymentTransaction)
            .filter(PaymentTransaction.provider_payment_intent_id == pi_id)
            .with_for_update()
            .first()
        )

    if txn and txn.status == PaymentTransactionStatus.pending:
        # Standalone gathering path: also release the hold row.
        if txn.transaction_type == PaymentTransactionType.gathering_ticket_purchase:
            from app.services.gathering_tickets import release_hold_for_transaction
            txn.provider_payment_intent_id = pi_id
            release_hold_for_transaction(
                db,
                transaction_id=txn.id,
                final_status=PaymentTransactionStatus.failed,
                reason=_gt_reasons.CANCEL_PAYMENT_FAILED,
            )
            db.commit()
            logger.info("payment_intent.payment_failed: released gathering hold txn=%s pi=%s",
                        txn.id, pi_id)
            return

        txn.status = PaymentTransactionStatus.failed
        txn.payout_status = PayoutStatus.not_applicable
        txn.provider_payment_intent_id = pi_id
        txn.updated_at = datetime.utcnow()
        db.commit()
        logger.info("payment_intent.payment_failed: failed txn=%s pi=%s", txn.id, pi_id)
    elif txn is None:
        logger.warning("payment_intent.payment_failed: no txn found for pi=%s meta_txn=%s", pi_id, txn_id_from_meta)
