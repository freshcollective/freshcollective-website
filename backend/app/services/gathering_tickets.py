"""
Service layer for standalone paid Gathering tickets.

Everything the Stage 2B checkout endpoint and the Stripe webhook branch
need to safely reserve capacity, create/reuse holds, and fulfil a
successful payment lives here. The HTTP router is a thin wrapper; the
webhook handler dispatches into `fulfil_ticket_purchase`.

Design invariants (each enforced in code AND in tests):

  I1. Client never supplies price, currency, or user identity. Every
      trust-sensitive value is loaded from the database.
  I2. Capacity is calculated as confirmed + pending_payment. NO clock
      appears in that sum, and that is the whole point: a hold is a seat
      until FC has POSITIVE KNOWLEDGE the checkout behind it can no
      longer complete.

      The previous rule counted only holds whose ``hold_expires_at`` was
      still in the future, which oversold. A buyer who paid at 10:59:59
      against a hold expiring at 11:00, whose webhook arrived at 11:01,
      had their seat sold to somebody else at 11:00 — and then got it
      too, because fulfilment does not consult the clock either (I6). Two
      confirmed bookings, one seat.

      A stalled buyer therefore does hold a seat past the window. It is
      returned by ``release_hold_for_transaction`` on Stripe's expiry
      webhook, or by ``verify_stale_hold`` asking Stripe directly when
      another buyer wants it — never by the clock alone.
  I3. Hold creation acquires SELECT ... FOR UPDATE on the Event row.
      Concurrent last-seat buyers serialise on that lock; the loser
      sees sold_out before Stripe is ever contacted.
  I4. If the same user retries checkout with an EXPIRED hold, the
      existing row is reused (UPDATE) rather than a new row inserted.
      This avoids UNIQUE(event_id, user_id) violations and keeps the
      audit trail single-file per (user, event).
  I5. If the same user retries with an ACTIVE hold, they get the
      original Stripe Checkout URL back — no new Session, no new hold.
  I6. Fulfilment (webhook) SELECT ... FOR UPDATE both the hold row and
      the event row. It refuses to fulfil a hold that has been cancelled
      or does not match the trusted metadata.

      It deliberately does NOT check ``hold_expires_at``. This file used
      to claim it did; it never has, and it must not start. Stripe
      retries for days and our own processing can lag, so a completion
      arriving after the window is still a completion — refusing it would
      take the member's money and give them nothing, which is worse than
      the oversell the window exists to prevent. Capacity safety comes
      from I2 keeping the seat counted, not from rejecting late payment.
  I7. Repeated webhook delivery is a no-op after the first successful
      fulfilment (idempotency via status='succeeded' short-circuit and
      UNIQUE constraints on the resulting rows).
  I8. Two-key live guard. `standalone_gathering_sales_enabled` must be
      True for any sale at all. In Stripe **live** mode
      `standalone_gathering_live_confirmed` must be True as well —
      the second key is the operator saying the payout and
      merchant-of-record arrangements for ticket money are settled.
      Test mode needs only the first, so the flow can be exercised
      end to end without that decision having been made.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services import platform_fee as _platform_fee
from app.core.config import settings
from app.models.access_pass import (
    AccessPass,
    AccessPassEvent,
    AccessPassStatus,
    AccessPassSource,
    AccessPassType,
)
from app.services import payment_amount_verification as _amount_verification
from app.services.connect_payout_model import resolve_payout_model
from app.models.payment import (
    PaymentProvider,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentTransactionType,
    PayoutModel,
    PayoutStatus,
)
from app.models.platform import BookingStatus, Event, EventBooking, Space
from app.models.user import User
from app.services import membership_grant as _membership_grant
from app.services.ticket_pricing import (
    SUPPORTED_CURRENCIES,
    TicketPricingError,
    validate_paid_gathering_price,
)
from app.services import business_events

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Custom, HTTP-agnostic exceptions. The router maps these to status codes.
# ---------------------------------------------------------------------------

class TicketCheckoutError(Exception):
    """Base — router maps to a specific HTTP code via subclass."""
    http_status: int = 400
    code: str = "ticket_checkout_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class TicketSalesDisabled(TicketCheckoutError):
    http_status = 503
    code = "sales_disabled"


class NotAPaidGathering(TicketCheckoutError):
    http_status = 409
    code = "not_paid_gathering"


class GatheringUnavailable(TicketCheckoutError):
    """Event is unpublished, cancelled, ended, or booking has closed."""
    http_status = 409
    code = "gathering_unavailable"


class FulfilmentTerminal(TicketCheckoutError):
    """Fulfilment cannot succeed, and retrying will not change that.

    An amount that does not match, a currency that does not match, a
    transaction that does not exist, a booking already cancelled. Retrying
    these hammers Stripe for days and reaches the same answer; they need a
    person. Raised as a distinct type so the webhook can acknowledge the
    delivery deliberately rather than by swallowing everything.
    """


class FulfilmentRetryable(TicketCheckoutError):
    """Fulfilment failed for a reason that may not hold next time.

    A missing hold row is the real case: a read racing a write that has
    not committed yet. Stripe redelivers, and the second attempt usually
    finds it. Distinguished from terminal because the cost of getting this
    wrong is a member who paid and silently got nothing.
    """


class SoldOut(TicketCheckoutError):
    http_status = 409
    code = "sold_out"


class AlreadyHasTicket(TicketCheckoutError):
    """User already has a confirmed booking for this event."""
    http_status = 409
    code = "already_has_ticket"


class InvalidTicketConfig(TicketCheckoutError):
    """Event's ticket_price_cents / ticket_currency is missing or invalid.
    This should never happen at runtime — the CHECK constraint prevents
    publishing a paid event without valid price+currency."""
    http_status = 500
    code = "invalid_ticket_config"


# ---------------------------------------------------------------------------
# Configuration guard — invoked at the top of the checkout endpoint AND at
# the top of every webhook branch. If tests want to bypass, they patch
# `settings.standalone_gathering_sales_enabled` and `settings.stripe_mode`.
# ---------------------------------------------------------------------------

def ensure_sales_enabled_or_raise() -> None:
    """
    Two-tier live-mode guard:
      1. `standalone_gathering_sales_enabled` must be True. Default False.
      2. If Stripe is in live mode, `standalone_gathering_sales_enabled`
         alone is not enough — this is the tier where the operator has
         separately confirmed payout/merchant-of-record before flipping
         the flag on. Reported at Stage 1 as a live-mode blocker until
         Stripe Connect is implemented.

    In test mode with the flag set, we proceed. In dev with the flag
    unset (the default), we refuse — surfaces the misconfiguration
    early instead of failing at Stripe API time.
    """
    if not settings.standalone_gathering_sales_enabled:
        raise TicketSalesDisabled(
            "Standalone Gathering ticket sales are disabled on this "
            "environment. Set STANDALONE_GATHERING_SALES_ENABLED=true in "
            ".env to enable in Stripe test mode."
        )
    # Tier 2. This used to be a comment promising a later stage, which
    # left live mode resting on the convention that production ran
    # test keys — a convention nothing enforced and nothing would have
    # noticed breaking. Turning the first flag on in an environment
    # holding an sk_live_ key would have begun charging members for
    # real.
    if settings.stripe_mode == "live" and not (
        settings.standalone_gathering_live_confirmed
    ):
        raise TicketSalesDisabled(
            "Standalone Gathering ticket sales are enabled but not "
            "confirmed for live payments on this environment. Set "
            "STANDALONE_GATHERING_LIVE_CONFIRMED=true once the payout "
            "and merchant-of-record arrangements for ticket money are "
            "settled."
        )


# ---------------------------------------------------------------------------
# Capacity SQL — invariant I2. Copy-pasted deliberately so callers can't
# accidentally forget the timezone() call.
# ---------------------------------------------------------------------------

#: Seats taken. Both live states count, with no clock in the predicate —
#: see invariant I2. A ``pending_payment`` row stops consuming a seat only
#: when something moves it to ``cancelled`` or ``confirmed``, and only
#: positive knowledge does that.
#: The two occupying statuses, named once. Both SQL statements below are
#: built from this, so the single-event and bulk answers cannot drift —
#: which is exactly how the member-facing list came to count only
#: ``confirmed`` while the allocation gate counted both.
CAPACITY_OCCUPYING_STATUSES: tuple[str, ...] = ("confirmed", "pending_payment")

_OCCUPYING_SQL_LIST = ", ".join(f"'{s}'" for s in CAPACITY_OCCUPYING_STATUSES)

CAPACITY_USED_SQL = text(f"""
    SELECT COUNT(*)
    FROM event_bookings
    WHERE event_id = :event_id
      AND status IN ({_OCCUPYING_SQL_LIST})
""")

#: Bulk sibling for list endpoints. One grouped query for any number of
#: Gatherings, because the alternative in a list view is an N+1 — and the
#: alternative to *that*, as happened here, is a hand-rolled second
#: predicate that forgets the holds.
CAPACITY_USED_BULK_SQL = text(f"""
    SELECT event_id, COUNT(*) AS used
    FROM event_bookings
    WHERE event_id = ANY(:event_ids)
      AND status IN ({_OCCUPYING_SQL_LIST})
    GROUP BY event_id
""")


def capacity_used_bulk(db: Session, event_ids: list[str]) -> dict[str, int]:
    """``{event_id: seats_taken}`` for many Gatherings in one query.

    Events with nothing booked are absent from the mapping rather than
    present as 0 — callers already default a missing id to 0, and
    returning a row per requested id would mean a second pass over the
    list for no gain.
    """
    if not event_ids:
        return {}
    rows = db.execute(CAPACITY_USED_BULK_SQL, {"event_ids": event_ids})
    return {row[0]: int(row[1]) for row in rows}


def capacity_used(db: Session, event_id: str) -> int:
    """Seats taken: confirmed bookings plus every unresolved hold.

    "Unresolved" is a status, not a deadline. A hold past its window is
    still counted, because the buyer behind it may be completing payment
    at this moment and a seat given away on that assumption is a seat
    sold twice.
    """
    return int(db.execute(CAPACITY_USED_SQL, {"event_id": event_id}).scalar_one())


# ---------------------------------------------------------------------------
# Trusted event validation
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TrustedTicketOffer:
    """Everything the checkout endpoint needs, resolved from the DB — never
    from client input."""
    event: Event
    space: Space
    price_cents: int
    currency: str


def load_and_validate_offer(
    db: Session,
    space_slug: str,
    event_id: str,
) -> TrustedTicketOffer:
    """
    Load Space + Event and enforce every precondition for a paid-ticket
    purchase. Raises the appropriate TicketCheckoutError subclass on
    the first failed check. Never touches user input.
    """
    space = db.query(Space).filter(Space.slug == space_slug).first()
    if space is None:
        raise GatheringUnavailable(f"Collective '{space_slug}' not found.")

    event = (
        db.query(Event)
        .filter(Event.id == event_id, Event.space_id == space.id)
        .first()
    )
    if event is None:
        raise GatheringUnavailable("Gathering not found in this Collective.")

    if event.booking_access_type != "paid_separately":
        raise NotAPaidGathering(
            "This Gathering does not sell standalone tickets."
        )
    if not event.is_published:
        raise GatheringUnavailable("This Gathering is not published.")
    if event.status != "active":
        raise GatheringUnavailable(
            f"This Gathering is {event.status} and no longer available."
        )

    # Ended-check uses the same end_marker convention the archive uses
    # (ends_at IS NULL → starts_at + 1 hour). We do it in Python since
    # we already have the row.
    end_marker = event.ends_at or (event.starts_at + timedelta(hours=1))
    if end_marker <= datetime.utcnow():
        raise GatheringUnavailable("This Gathering has already ended.")

    if event.booking_closes_at and event.booking_closes_at <= datetime.utcnow():
        raise GatheringUnavailable("Ticket sales for this Gathering have closed.")

    # Trust-sensitive: price and currency come from the DB.
    try:
        price_cents, currency = validate_paid_gathering_price(
            event.ticket_price_cents,
            event.ticket_currency,
        )
    except TicketPricingError as exc:
        # This means the DB row somehow got past the CHECK constraint —
        # should be impossible unless the constraint was disabled or the
        # row was mutated outside the app. Loud failure.
        logger.error(
            "Paid event %s has invalid ticket config: %s", event.id, exc
        )
        raise InvalidTicketConfig(
            "This Gathering is misconfigured. Please contact the creator."
        ) from exc

    return TrustedTicketOffer(
        event=event, space=space, price_cents=price_cents, currency=currency,
    )


# ---------------------------------------------------------------------------
# Duplicate-purchase checks
# ---------------------------------------------------------------------------

def _existing_confirmed_booking(db: Session, event_id: str, user_id: str) -> EventBooking | None:
    return (
        db.query(EventBooking)
        .filter(
            EventBooking.event_id == event_id,
            EventBooking.user_id == user_id,
            EventBooking.status == BookingStatus.confirmed,
        )
        .first()
    )


def _existing_active_hold(db: Session, event_id: str, user_id: str) -> EventBooking | None:
    """Return the caller's non-expired pending_payment booking, if any.

    **This one is deliberately clock-based, and must stay that way.**

    It asks a different question from ``capacity_used``. That one asks "is
    this seat still taken?", which must ignore the clock — a past-due hold
    keeps its seat until Stripe confirms the checkout is dead (invariant
    I2). This asks "does this member still have a payment page worth
    sending them back to?", and that genuinely expires: past the window
    the Stripe Session is closed and its URL leads nowhere, so the caller
    should fall through and open a fresh one.

    Aligning this with I2 would hand a member a dead Stripe URL instead of
    a working checkout. Two questions, two rules, one timestamp.
    """
    row = db.execute(
        text("""
            SELECT id FROM event_bookings
            WHERE event_id = :e AND user_id = :u
              AND status = 'pending_payment'
              AND hold_expires_at > timezone('UTC', NOW())
            LIMIT 1
        """),
        {"e": event_id, "u": user_id},
    ).first()
    if row is None:
        return None
    return db.get(EventBooking, row[0])


# ---------------------------------------------------------------------------
# Hold create-or-reuse (invariants I2, I3, I4)
# ---------------------------------------------------------------------------

@dataclass
class HoldOutcome:
    booking: EventBooking
    transaction: PaymentTransaction
    reused: bool  # True if we UPDATE-reused an expired row


def create_or_reuse_hold(
    db: Session,
    *,
    offer: TrustedTicketOffer,
    buyer: User,
    fee_bps: int,
    creator_plan_id: str | None,
    creator_subscription_id: str | None,
    hold_ttl_minutes: int,
    #: Stage 4 — a validated discount against this ticket's price, or
    #: ``None``. Only lowers what the transaction records and charges;
    #: it has no bearing on capacity, which is decided on seats.
    applied_discount: Any = None,
) -> HoldOutcome:
    """
    Atomically:
      1. Lock the Event row (SELECT ... FOR UPDATE).
      2. Compute capacity_used inside the lock; refuse if full.
      3. Reject if buyer already has a confirmed booking.
      4. If buyer has an EXPIRED hold → UPDATE-reuse the same row.
      5. Else INSERT a new pending_payment booking row.
      6. Create the pending PaymentTransaction.

    Caller must commit. The Stripe Checkout Session is created AFTER
    this returns; the caller then writes the Session's own ``expires_at``
    back into ``booking.hold_expires_at`` (so the two cannot disagree)
    along with ``transaction.provider_checkout_*``, and commits.

    If Stripe fails the caller ROLLS BACK, so this hold never existed —
    it is not "left in place to expire naturally", as this docstring
    previously claimed.

    The expiry set here is PROVISIONAL and deliberately generous. Stripe
    enforces a minimum Session lifetime measured from its own clock, and
    work happens between this call and that one, so an exact figure
    computed here can be rejected or can undercut the Session. Erring
    long only over-counts a seat briefly; erring short reopens the
    oversell window.
    """

    # Rule F — a banned person buys nothing from this Collective,
    # tickets included. Before the seat lock and before Stripe, so a
    # refusal consumes no capacity.
    from app.services.checkout_orchestration import check_not_banned_or_raise

    check_not_banned_or_raise(db, user=buyer, space=offer.space)
    # 1. Row lock the event
    db.execute(text("SELECT id FROM events WHERE id = :id FOR UPDATE"),
               {"id": offer.event.id})

    # 3. Duplicate confirmed guard (do first — cheaper than hold check)
    if _existing_confirmed_booking(db, offer.event.id, buyer.id):
        raise AlreadyHasTicket("You already have a ticket for this Gathering.")

    # 2. Capacity math under lock
    used = capacity_used(db, offer.event.id)
    if offer.event.capacity is not None and used >= offer.event.capacity:
        raise SoldOut("This Gathering is sold out.")

    now_utc = datetime.utcnow()
    new_expiry = now_utc + timedelta(minutes=hold_ttl_minutes)

    # 4/5. Reuse-or-insert. Query first, then decide — because we've
    # taken the FOR UPDATE lock on the event, no other checkout for this
    # (event, user) can slip in between the SELECT and INSERT/UPDATE.
    existing = db.execute(
        text("""
            SELECT id, status, hold_expires_at
            FROM event_bookings
            WHERE event_id = :e AND user_id = :u
            LIMIT 1
        """),
        {"e": offer.event.id, "u": buyer.id},
    ).first()

    txn = _build_pending_transaction(
        db,
        offer=offer,
        buyer=buyer,
        fee_bps=fee_bps,
        creator_plan_id=creator_plan_id,
        creator_subscription_id=creator_subscription_id,
        applied_discount=applied_discount,
    )
    db.add(txn)
    db.flush()

    if existing is None:
        booking = EventBooking(
            id=f"bk_{uuid.uuid4().hex[:20]}",
            event_id=offer.event.id,
            user_id=buyer.id,
            status=BookingStatus.pending_payment,
            source="ticket_purchase",
            hold_expires_at=new_expiry,
            payment_transaction_id=txn.id,
        )
        db.add(booking)
        db.flush()
        return HoldOutcome(booking=booking, transaction=txn, reused=False)

    # existing row present — verify shape and reuse
    if existing.status == BookingStatus.confirmed.value:
        # Should have been caught by _existing_confirmed_booking above;
        # this is a belt-and-braces guard against enum-value drift.
        raise AlreadyHasTicket("You already have a ticket for this Gathering.")

    # Must be pending_payment. It could be expired or (rare, if we race
    # ourselves) still valid — the caller should have caught the active
    # case before entering this function. We accept both here to keep
    # this function self-contained, and the endpoint has a separate
    # early-return path for "still active" that avoids ever reaching here.
    booking = db.get(EventBooking, existing.id)
    booking.status = BookingStatus.pending_payment
    booking.hold_expires_at = new_expiry
    booking.payment_transaction_id = txn.id
    booking.cancelled_at = None
    booking.source = "ticket_purchase"
    db.flush()
    return HoldOutcome(booking=booking, transaction=txn, reused=True)


def _build_pending_transaction(
    db: Session,
    *,
    offer: TrustedTicketOffer,
    buyer: User,
    fee_bps: int,
    creator_plan_id: str | None,
    creator_subscription_id: str | None,
    applied_discount: Any = None,
) -> PaymentTransaction:
    """PaymentTransaction row for a pending gathering ticket purchase.

    Stage 4: ``applied_discount`` lowers the gross, and with it the
    platform fee — §12's rule that a creator's fee follows the amount
    actually charged, never the list price. The figure is taken from the
    discount, which froze it when the code's slot was reserved; nothing
    is recomputed here.
    """
    gross = (
        applied_discount.amounts.final_cents if applied_discount is not None
        else offer.price_cents
    )
    # F4 — was ``gross * fee_bps // 10_000``. Floor was never a
    # convention chosen for tickets, it was this rule written
    # slightly wrong: the specification forbids floor, and every
    # other purchase path rounded. A ticket therefore charged the
    # creator a cent less than an identical purchase made any other
    # way, wherever the exact fee landed above .5.
    platform_fee, net_creator = _platform_fee.split(gross, fee_bps)

    # Platform-owned Collective: fee=0, payout_status=not_applicable.
    is_platform_owned = offer.space.creator_id is None
    # Decided now and frozen onto the row. A creator who completes Connect
    # onboarding while this buyer is away at Stripe must not change how
    # this ticket pays out.
    payout = resolve_payout_model(
        db,
        creator_user_id=offer.space.creator_id,
        is_platform_owned=is_platform_owned,
    )
    # Connect rows are not_applicable: FC's manual payout process does not
    # cover them.
    payout_status = (
        PayoutStatus.pending if payout.manual_payout_applies
        else PayoutStatus.not_applicable
    )

    return PaymentTransaction(
        id=f"txn_{uuid.uuid4().hex[:20]}",
        transaction_type=PaymentTransactionType.gathering_ticket_purchase,
        status=PaymentTransactionStatus.pending,
        payment_provider=PaymentProvider.stripe,
        payer_user_id=buyer.id,
        creator_user_id=offer.space.creator_id,
        space_id=offer.space.id,
        currency=offer.currency,
        gross_amount_cents=gross,
        platform_fee_basis_points=fee_bps,
        platform_fee_cents=platform_fee,
        net_creator_amount_cents=net_creator,
        creator_plan_id=creator_plan_id,
        creator_subscription_id=creator_subscription_id,
        stripe_mode=settings.stripe_mode,
        # The immutable record of how this charge was reached, so a
        # discounted ticket stays explicable after the code is edited or
        # deleted. NULL for every undiscounted ticket.
        discount_snapshot_json=(
            applied_discount.snapshot if applied_discount is not None else None
        ),
        payout_status=payout_status,
        payout_model=payout.payout_model,
        connect_destination_account_id=payout.destination_account_id,
        connect_transfer_status=payout.initial_transfer_status,
    )


# ---------------------------------------------------------------------------
# Webhook fulfilment (invariants I6, I7)
# ---------------------------------------------------------------------------

@dataclass
class FulfilOutcome:
    already_fulfilled: bool           # True → webhook re-delivery, no-op
    booking: EventBooking | None
    access_pass: AccessPass | None
    transaction: PaymentTransaction
    #: True when buying this seat made the payer a member of the
    #: Collective for the FIRST time — not a reactivation, and not an
    #: existing member buying another ticket. Reported rather than acted
    #: on: the webhook emits the Collective's welcome, alongside the
    #: purchase events it already emits, because this function runs
    #: inside the caller's transaction and the dedupe insert opens a
    #: SAVEPOINT that cannot.
    membership_first_time: bool = False


def fulfil_ticket_purchase(
    db: Session,
    *,
    transaction_id: str,
    event_id: str,
    payer_user_id: str,
    stripe_amount_total: int,
    stripe_currency: str,
    stripe_payment_intent_id: str | None,
    stripe_charge_id: str | None,
) -> FulfilOutcome:
    """
    Convert a paid hold into a confirmed booking + AccessPass.

    Atomically:
      1. Lock the PaymentTransaction row. If already succeeded → no-op.
      2. Verify Stripe-reported amount+currency match the pending txn.
      3. Lock the Event row.
      4. Load the buyer's hold; verify it matches txn/event/user AND is
         either 'pending_payment' with unexpired hold OR was already
         flipped to 'confirmed' (idempotent re-delivery mid-fulfilment).
      5. Convert to confirmed; clear hold_expires_at.
      6. Insert the event_ticket AccessPass, source=one_time_purchase.
         Link back to the booking (booking.access_pass_id).
      7. Create or reactivate the buyer's Collective membership.
      8. Mark the transaction succeeded; record payment_intent + charge.
      9. Caller commits.

    Any failure aborts the transaction without side effects (Postgres
    rolls back). The caller — the webhook — will then return non-2xx
    so Stripe retries; the FIRST successful run will short-circuit
    subsequent deliveries via step 1.
    """
    # 1. Lock the transaction
    txn = db.execute(
        text("SELECT * FROM payment_transactions WHERE id = :id FOR UPDATE"),
        {"id": transaction_id},
    ).first()
    if txn is None:
        # A transaction id that does not exist will not start existing.
        raise FulfilmentTerminal(
            f"PaymentTransaction {transaction_id!r} not found."
        )
    # Reload as ORM object for convenience
    txn_obj = db.get(PaymentTransaction, transaction_id)

    if txn_obj.status == PaymentTransactionStatus.succeeded:
        booking = (
            db.query(EventBooking)
            .filter(EventBooking.payment_transaction_id == txn_obj.id)
            .first()
        )
        access_pass = (
            db.query(AccessPass)
            .filter(AccessPass.payment_transaction_id == txn_obj.id)
            .first()
        )
        return FulfilOutcome(
            already_fulfilled=True,
            booking=booking,
            access_pass=access_pass,
            transaction=txn_obj,
        )

    if txn_obj.status not in (PaymentTransactionStatus.pending,):
        # e.g. already 'failed' or 'cancelled' — refuse to un-fail it.
        # Already failed or cancelled. Un-failing it on a redelivery
        # would resurrect state we deliberately ended.
        raise FulfilmentTerminal(
            f"PaymentTransaction {txn_obj.id!r} is in status "
            f"{txn_obj.status!r}; refusing to fulfil."
        )

    # 2. Amount + currency sanity
    # F8 — the same comparison the Payment Option path now makes, from
    # the same function, so the two cannot drift. Behaviour here is
    # unchanged: a disagreement is terminal, because no redelivery
    # reconciles two figures that genuinely differ.
    #
    # The expected figures come from the transaction written when the
    # hold was placed — never the Gathering's current price. A creator
    # who repriced mid-checkout has not changed what this member
    # agreed to pay.
    _check = _amount_verification.verify_collected_amount(
        expected_cents=txn_obj.gross_amount_cents,
        expected_currency=txn_obj.currency,
        actual_cents=stripe_amount_total,
        actual_currency=stripe_currency,
    )
    if not _check.ok:
        raise FulfilmentTerminal(
            f"{_check.describe()} (txn {txn_obj.id})"
        )

    # 3. Lock the Event row
    db.execute(text("SELECT id FROM events WHERE id = :id FOR UPDATE"),
               {"id": event_id})

    # 4. Find the hold
    booking = (
        db.query(EventBooking)
        .filter(
            EventBooking.event_id == event_id,
            EventBooking.user_id == payer_user_id,
            EventBooking.payment_transaction_id == transaction_id,
        )
        .first()
    )
    if booking is None:
        # Retryable: most likely a read that raced the hold's own
        # commit. Stripe redelivers and the next attempt finds it.
        raise FulfilmentRetryable(
            f"No hold row for event={event_id!r} user={payer_user_id!r} "
            f"txn={transaction_id!r}."
        )
    if booking.status not in (BookingStatus.pending_payment, BookingStatus.confirmed):
        # ``cancelled`` is terminal — the hold was verified dead or
        # released, and a payment against it needs a human deciding
        # between granting a seat and refunding. Any other unexpected
        # status is treated the same way rather than retried blindly.
        raise FulfilmentTerminal(
            f"Booking {booking.id!r} is {booking.status!r}; cannot fulfil."
        )

    # 5. Flip to confirmed (idempotent if already flipped)
    booking.status = BookingStatus.confirmed
    booking.hold_expires_at = None

    # 5b. Conversations — join any channel this Gathering is linked to.
    # Here rather than at hold creation, which is the §4 rule: starting
    # Stripe Checkout admits nobody. A hold is ``pending_payment`` and
    # only this flip means the money arrived.
    #
    # Idempotent, so repeated webhook delivery cannot produce a second
    # membership, and it refuses anybody the creator has removed.
    from app.services import channel_membership as _chm
    _space_id = db.execute(
        text("SELECT space_id FROM events WHERE id = :id"), {"id": event_id},
    ).scalar()
    if _space_id:
        _chm.admit_for_experience(
            db,
            space_id=_space_id,
            kind="gathering",
            experience_id=event_id,
            user_id=booking.user_id,
        )

    # 6. AccessPass — the event-specific entitlement
    access_pass = (
        db.query(AccessPass)
        .filter(AccessPass.payment_transaction_id == txn_obj.id)
        .first()
    )
    if access_pass is None:
        access_pass = AccessPass(
            id=f"ap_{uuid.uuid4().hex[:20]}",
            user_id=payer_user_id,
            space_id=txn_obj.space_id,
            payment_transaction_id=txn_obj.id,
            pass_type=AccessPassType.event_ticket,
            status=AccessPassStatus.active,
            source=AccessPassSource.one_time_purchase,
            valid_from=datetime.utcnow(),
        )
        db.add(access_pass)
        db.flush()
        # Scope the pass to exactly this event via the join table so
        # access checks can positively prove "this pass unlocks THIS
        # event" (and nothing else in the Collective).
        db.add(AccessPassEvent(access_pass_id=access_pass.id, event_id=event_id))
        db.flush()

    booking.access_pass_id = access_pass.id

    # 7. Membership — buying a seat brings you into the Collective, the
    # same as every other purchase. This path used to be the exception:
    # it minted the booking and the pass and left the buyer a
    # non-member, so a purchase-required Collective could sell a
    # Gathering to someone who then could not enter. Same session, same
    # transaction as the booking above — it lands or it doesn't,
    # together with the seat it accompanies.
    membership_outcome = _membership_grant.ensure_membership_for_purchase(
        db,
        user_id=payer_user_id,
        space_id=txn_obj.space_id,
        now=datetime.utcnow(),
        source="ticket_purchase",
    )
    if membership_outcome.skipped_reason:
        logger.info(
            "gathering_tickets: membership unchanged user=%s space=%s reason=%s",
            payer_user_id, txn_obj.space_id, membership_outcome.skipped_reason,
        )

    # 8. Mark transaction succeeded + record Stripe refs
    txn_obj.status = PaymentTransactionStatus.succeeded
    business_events.mark_settled(
        db, txn_obj, occurred_at=datetime.utcnow(),
        settlement_path="gathering_ticket",
    )
    if stripe_payment_intent_id and not txn_obj.provider_payment_intent_id:
        txn_obj.provider_payment_intent_id = stripe_payment_intent_id
    if stripe_charge_id and not txn_obj.provider_charge_id:
        txn_obj.provider_charge_id = stripe_charge_id

    db.flush()

    return FulfilOutcome(
        already_fulfilled=False,
        booking=booking,
        access_pass=access_pass,
        transaction=txn_obj,
        membership_first_time=membership_outcome.created,
    )


# ---------------------------------------------------------------------------
# Expiry / failure release (invariants I2, I7)
# ---------------------------------------------------------------------------

def release_hold_for_transaction(
    db: Session,
    *,
    transaction_id: str,
    final_status: PaymentTransactionStatus,
    reason: str,
) -> None:
    """
    Called by webhook when Stripe reports:
      - checkout.session.expired  → final_status=cancelled
      - payment_intent.payment_failed → final_status=failed

    Marks the PaymentTransaction as terminal AND flips the associated
    hold to 'cancelled' with cancelled_at populated. Idempotent: if the
    transaction is already succeeded/failed/cancelled we leave the row
    alone (never resurrect state).
    """
    assert final_status in (
        PaymentTransactionStatus.cancelled,
        PaymentTransactionStatus.failed,
    ), f"unexpected release status {final_status!r}"

    txn = db.get(PaymentTransaction, transaction_id)
    if txn is None:
        logger.warning("release_hold_for_transaction: no txn %s", transaction_id)
        return
    if txn.status != PaymentTransactionStatus.pending:
        # Already terminal — nothing to do (idempotency)
        return

    txn.status = final_status
    # A ledger row is born carrying ``payout_status='pending'``, set when
    # the Checkout Session opens and before any money exists. The two
    # sibling release paths in the webhook handler clear it on their way
    # to a terminal status; this one did not, so every expired or failed
    # Gathering-ticket checkout left behind a creator payout obligation
    # for money no member ever paid. Connect rows are left alone — theirs
    # was never ``pending`` and ``connect_transfer_status`` is their
    # authority.
    if txn.payout_model != PayoutModel.connect.value:
        txn.payout_status = PayoutStatus.not_applicable

    # ``.all()``, not ``.first()``. A direct ticket purchase holds one
    # seat, but a Stage 3 Payment Option can hold several against the
    # same transaction — and releasing only the first would strand the
    # rest, each still consuming capacity until the stale-hold sweep
    # happened to reach it. Unchanged for the single-booking case.
    bookings = (
        db.query(EventBooking)
        .filter(EventBooking.payment_transaction_id == transaction_id)
        .all()
    )
    released = 0
    for booking in bookings:
        if booking.status != BookingStatus.pending_payment:
            continue
        booking.status = BookingStatus.cancelled
        booking.cancelled_at = datetime.utcnow()
        booking.hold_expires_at = None
        booking.note = (booking.note or "") + f"\n[{reason}]"
        released += 1

    if released > 1:
        logger.info(
            "release_hold_for_transaction: released %d seats for txn=%s (%s)",
            released, transaction_id, reason,
        )

    db.flush()


# ---------------------------------------------------------------------------
# Access-source label — used by creator UI + attendee list
# ---------------------------------------------------------------------------

def booking_access_source_label(booking: EventBooking) -> str:
    """
    Human label for the creator-facing attendee list. Mirrors your spec:
      - Paid          → confirmed + source='ticket_purchase' + access_pass
      - Complimentary → confirmed + source='creator_manual' + no txn
      - Creator added → confirmed + source='creator_manual'
      - Payment pending → status='pending_payment'
      - Cancelled     → status='cancelled'
    """
    if booking.status == BookingStatus.pending_payment:
        return "Payment pending"
    if booking.status == BookingStatus.cancelled:
        return "Cancelled"
    if booking.source == "ticket_purchase" and booking.payment_transaction_id:
        return "Paid"
    if booking.source == "creator_manual":
        return "Creator added"
    # Stage 3 — a Payment Option booking is paid for, whether by one
    # payment or by a plan. Falling through to "Complimentary" told a
    # creator the opposite of the truth about somebody who had paid.
    if booking.source == "payment_option":
        return (
            "Paid (payment plan)"
            if getattr(booking, "purchase_plan_id", None)
            else "Paid (Payment Option)"
        )
    return "Complimentary"


# ---------------------------------------------------------------------------
# Verification — the positive knowledge invariant I2 depends on
# ---------------------------------------------------------------------------
#
# A hold past its window keeps its seat until FC learns what happened to
# the checkout behind it. Usually Stripe tells us, via
# ``checkout.session.expired`` or ``payment_intent.payment_failed``. When
# it has not, and another buyer wants the seat, we ask.
#
# Asking is a network call, so it happens with NO Event row lock held: a
# lock spanning a third-party request makes a slow provider into a stuck
# table, with every other buyer of that Gathering queued behind it.

#: Structured cancellation reasons. A closed set rather than free prose,
#: so a cancelled hold can be told apart from a buyer who changed their
#: mind, and so nothing can invent a reason that means "we guessed".
CANCEL_CHECKOUT_EXPIRED = "checkout_expired"
CANCEL_PAYMENT_FAILED = "payment_failed"
CANCEL_VERIFIED_EXPIRED = "verified_expired"

VERIFY_CONFIRMED = "confirmed"
VERIFY_CANCELLED = "cancelled"
VERIFY_UNKNOWN = "unknown"


def stale_holds_for_event(db: Session, event_id: str) -> list[EventBooking]:
    """Holds past their window, oldest first.

    Past the window makes a hold eligible for verification. It is
    emphatically not what makes its seat available.
    """
    return (
        db.query(EventBooking)
        .filter(
            EventBooking.event_id == event_id,
            EventBooking.status == BookingStatus.pending_payment,
            EventBooking.hold_expires_at.isnot(None),
            EventBooking.hold_expires_at <= datetime.utcnow(),
        )
        .order_by(EventBooking.hold_expires_at.asc())
        .all()
    )


#: Returned when a plan-held seat must stay reserved: the agreement is
#: live and nothing a clock knows may release it.
def _plan_hold_verdict(db: Session, booking: EventBooking, plan) -> str | None:
    """What to do about a seat held by a payment plan, or ``None`` to
    carry on with the ordinary Stripe ladder.

    A plan-held seat is a different question from a ticket hold,
    because the thing that will eventually pay for it is an agreement
    rather than a single Session.

      * The plan is over (``cancelled`` / ``failed``) → nothing will
        charge this member, so the seat returns.
      * The plan is live (``active``, ``completed``, ``payment_problem``,
        ``suspended``) → leave it alone, always. By then the booking
        should be confirmed; if it is still pending the webhook is
        merely behind, and releasing would sell a seat somebody is
        paying for. A later failed instalment is ``payment_problem``
        and has its own recovery process — Decision A is explicit that
        it must not cancel a confirmed booking, and it does not get to
        release a held one either.
      * The plan is still ``pending_setup`` → the member has not paid
        anything yet. Past the initial-payment deadline the seat
        returns; before it, fall through and ask Stripe about the
        setup Session, which is the same question a ticket hold asks.

    The deadline exists because the alternative is a seat reserved
    for ever: a plan that is opened and abandoned has no transaction,
    no completed Session and no end. It is measured from when the plan
    was created, applies only while nothing has been paid, and is
    deliberately not the rule for any later instalment.
    """
    from app.core.config import settings
    from app.models.purchase_plan import PurchasePlanStatus

    status = getattr(plan.status, "value", plan.status)

    if status in (
        PurchasePlanStatus.cancelled.value, PurchasePlanStatus.failed.value,
    ):
        _cancel_hold(db, booking=booking, txn=None,
                     reason=CANCEL_VERIFIED_EXPIRED)
        return VERIFY_CANCELLED

    if status != PurchasePlanStatus.pending_setup.value:
        # Live agreement. Never released here.
        return VERIFY_UNKNOWN

    opened = plan.created_at
    deadline_hours = settings.gathering_plan_initial_payment_hours
    if opened is not None and datetime.utcnow() > opened + timedelta(
        hours=deadline_hours,
    ):
        logger.info(
            "gathering plan hold past initial-payment deadline: booking=%s "
            "plan=%s opened=%s hours=%s — seat returns.",
            booking.id, plan.id, opened, deadline_hours,
        )
        _cancel_hold(db, booking=booking, txn=None,
                     reason=CANCEL_VERIFIED_EXPIRED)
        return VERIFY_CANCELLED

    return None


def verify_stale_hold(db: Session, *, booking_id: str) -> str:
    """Ask Stripe what became of one stale hold, and act on the answer.

    Commits. Returns one of the ``VERIFY_*`` constants.

    No Event lock is taken here, and no Stripe call happens under one.
    Each database mutation takes a short lock on the single booking row it
    touches; the caller reacquires the Event lock afterwards and recounts.

    The ladder, and why each rung is where it is:

      * Session ``complete`` → the buyer paid and we missed the webhook.
        Their seat is theirs. Fulfilment is left to the webhook path
        rather than duplicated here, so there is exactly one place that
        grants a pass; this only records that the hold must not be
        released.
      * Session ``expired`` → cancel, seat returns.
      * Session ``open`` past its intended window → expire it explicitly
        rather than waiting on Stripe's own timeout, then re-read. The
        expire call can lose a race with a buyer paying at that instant,
        which is exactly why the answer comes from the re-read.
      * anything unreadable → leave the hold alone. An unanswered
        question is not permission to sell the seat twice.
    """
    from app.services import discount_stripe_sessions as _sessions

    booking = db.get(EventBooking, booking_id)
    if booking is None or booking.status != BookingStatus.pending_payment:
        return VERIFY_UNKNOWN

    txn = (
        db.get(PaymentTransaction, booking.payment_transaction_id)
        if booking.payment_transaction_id else None
    )

    # Stage 3 — a seat held by a payment plan asks a different question
    # first. Its Session lives on the plan, not on a transaction, and
    # the plan's own status can settle the matter without Stripe.
    session_id = getattr(txn, "provider_checkout_session_id", None)
    if booking.purchase_plan_id:
        from app.models.purchase_plan import PurchasePlan

        plan = db.get(PurchasePlan, booking.purchase_plan_id)
        if plan is not None:
            verdict = _plan_hold_verdict(db, booking, plan)
            if verdict is not None:
                return verdict
            session_id = plan.provider_setup_session_id or session_id

    if not session_id:
        # No Session was ever recorded against this hold. The endpoint
        # commits the Session id in the same transaction as the hold and
        # rolls back when Stripe fails, so a hold without one means the
        # Session never existed — nothing can charge this buyer.
        _cancel_hold(db, booking=booking, txn=txn,
                     reason=CANCEL_VERIFIED_EXPIRED)
        return VERIFY_CANCELLED

    try:
        status = _sessions.session_status(session_id)
    except _sessions.StripeUnavailable as exc:
        logger.warning(
            "gathering hold unverifiable: booking=%s session=%s err=%s — "
            "seat stays held rather than risking a double sale.",
            booking.id, session_id, exc,
        )
        return VERIFY_UNKNOWN

    if status == "complete":
        logger.warning(
            "gathering hold found COMPLETE during verification: booking=%s "
            "session=%s — completion webhook was missed; seat is theirs.",
            booking.id, session_id,
        )
        return VERIFY_CONFIRMED

    if status == "expired":
        _cancel_hold(db, booking=booking, txn=txn,
                     reason=CANCEL_VERIFIED_EXPIRED)
        return VERIFY_CANCELLED

    # 'open' past its window — close it, then let the re-read decide.
    try:
        _sessions.expire_session(session_id)
    except _sessions.StripeStateChanged:
        pass
    except _sessions.StripeUnavailable as exc:
        logger.warning(
            "gathering hold expire failed: booking=%s err=%s — staying held.",
            booking.id, exc,
        )
        return VERIFY_UNKNOWN

    try:
        status = _sessions.session_status(session_id)
    except _sessions.StripeUnavailable:
        return VERIFY_UNKNOWN

    if status == "complete":
        logger.warning(
            "gathering hold completed during expire attempt: booking=%s — "
            "treating as paid, not released.", booking.id,
        )
        return VERIFY_CONFIRMED
    if status == "expired":
        _cancel_hold(db, booking=booking, txn=txn,
                     reason=CANCEL_VERIFIED_EXPIRED)
        return VERIFY_CANCELLED
    return VERIFY_UNKNOWN


def _cancel_hold(
    db: Session, *, booking: EventBooking,
    txn: PaymentTransaction | None, reason: str,
) -> None:
    """Release one seat, under a short lock on that booking row only."""
    db.execute(
        text("SELECT id FROM event_bookings WHERE id = :id FOR UPDATE"),
        {"id": booking.id},
    )
    db.refresh(booking)
    if booking.status != BookingStatus.pending_payment:
        db.commit()
        return
    booking.status = BookingStatus.cancelled
    booking.cancelled_at = datetime.utcnow()
    booking.hold_expires_at = None
    booking.note = f"{booking.note or ''}\n[{reason}]".strip()
    if txn is not None and txn.status == PaymentTransactionStatus.pending:
        txn.status = PaymentTransactionStatus.cancelled
    db.commit()
    logger.info(
        "gathering hold released: booking=%s reason=%s", booking.id, reason,
    )


def sweep_stale_holds(db: Session, *, event_id: str) -> int:
    """Verify every stale hold on one Gathering; return how many resolved.

    Called when a buyer has been refused for capacity, from OUTSIDE the
    Event row lock. The caller retakes the lock and recounts afterwards.

    A hold that cannot be verified is left alone, so the waiting buyer is
    refused. That is the cost of never selling one seat twice.
    """
    resolved = 0
    for booking in stale_holds_for_event(db, event_id):
        try:
            outcome = verify_stale_hold(db, booking_id=booking.id)
        except Exception:
            logger.exception(
                "gathering hold verification raised: booking=%s — leaving held.",
                booking.id,
            )
            continue
        if outcome == VERIFY_CANCELLED:
            resolved += 1
    return resolved


# ---------------------------------------------------------------------------
# Stage 3 — seats held for a Payment Option purchase
# ---------------------------------------------------------------------------


def hold_option_seats_or_raise(
    db: Session,
    *,
    payment_option,
    buyer: User,
    hold_ttl_minutes: int,
    now: datetime | None = None,
    purchase_plan_id: str | None = None,
) -> list[EventBooking]:
    """Hold a seat on every standalone Gathering a Payment Option grants.

    Called at checkout, **before Stripe**, so a sold-out Gathering
    refuses the purchase instead of taking the money and discovering
    the problem at fulfilment. Returns the hold rows so the caller can
    link them to its PaymentTransaction once that exists.

    ``purchase_plan_id`` is the finite-plan caller's linkage instead.
    A plan has no transaction at this point — the ledger row is written
    when its first invoice is paid, which is what the hold is waiting
    for — so the seat records the plan, and the sweep resolves it
    through ``plan.provider_setup_session_id`` rather than through a
    transaction's session.

    All or nothing
    --------------
    A bundle that cannot be fully honoured is not sold. The caller runs
    this inside its own transaction, so a ``SoldOut`` part-way through
    rolls back the holds already taken here — §7's "partial fulfilment
    must not leave the member charged for an incomplete purchase",
    enforced by refusing before the charge rather than compensating
    after it.

    Deadlocks
    ---------
    Events are locked in sorted id order. Two members buying overlapping
    bundles concurrently therefore take the same locks in the same
    sequence, which is what stops them deadlocking against each other.
    Nothing else in this module locks more than one Event at a time, so
    this ordering is the whole of the protocol.

    Already booked
    --------------
    A Gathering the buyer already holds a confirmed booking for is
    skipped, not refused and not double-booked. They keep the booking
    they have, the bundle still sells, and no second seat is consumed —
    the purchase simply grants less than its full list to this
    particular member, which is the correct reading of "handle
    overlapping access".

    This reuses the ticket flow's capacity rule rather than restating
    it: the same ``capacity_used``, the same row lock, the same
    ``pending_payment`` hold that counts against capacity until it is
    confirmed or swept.
    """
    from app.core.config import settings
    from app.services.checkout_orchestration import GRANT_KIND_GATHERING

    if not settings.standalone_gathering_payment_options_enabled:
        # Defensive. ``unfulfillable_grant_reason`` already refuses
        # these Options upstream while the flag is off, so reaching
        # here would mean that guard had been bypassed.
        return []

    at = now or datetime.utcnow()

    grants = list(getattr(payment_option, "grants", None) or [])
    event_ids = sorted({
        g.event_id for g in grants
        if g.grant_kind == GRANT_KIND_GATHERING and g.event_id
    })
    if not event_ids:
        return []

    # Rule F — a banned person buys nothing here either. Before any
    # seat is locked, so a refusal consumes no capacity.
    from app.services.checkout_orchestration import check_not_banned_or_raise

    space = getattr(payment_option, "space", None)
    if space is not None:
        check_not_banned_or_raise(db, user=buyer, space=space)

    held: list[EventBooking] = []
    for event_id in event_ids:
        db.execute(
            text("SELECT id FROM events WHERE id = :id FOR UPDATE"),
            {"id": event_id},
        )
        event = db.get(Event, event_id)
        if event is None:
            raise GatheringUnavailable(
                "One of the Gatherings in this option is no longer available."
            )

        existing = (
            db.query(EventBooking)
            .filter(
                EventBooking.event_id == event_id,
                EventBooking.user_id == buyer.id,
            )
            .first()
        )
        if existing is not None and existing.status == BookingStatus.confirmed:
            continue

        if existing is None or existing.status == BookingStatus.cancelled:
            used = capacity_used(db, event_id)
            if event.capacity is not None and used >= event.capacity:
                raise SoldOut(
                    f"“{event.title}” is sold out, so this option "
                    "cannot be purchased right now."
                )

        expiry = at + timedelta(minutes=hold_ttl_minutes)
        if existing is None:
            booking = EventBooking(
                id=str(uuid.uuid4()),
                event_id=event_id,
                user_id=buyer.id,
                status=BookingStatus.pending_payment,
                booked_at=at,
                source="payment_option",
                hold_expires_at=expiry,
                purchase_plan_id=purchase_plan_id,
            )
            db.add(booking)
            held.append(booking)
        else:
            # An expired hold, or a cancelled row, reused in place —
            # ``(event_id, user_id)`` is unique, so there is no second
            # row to insert.
            existing.status = BookingStatus.pending_payment
            existing.cancelled_at = None
            existing.booked_at = at
            existing.source = "payment_option"
            existing.hold_expires_at = expiry
            existing.purchase_plan_id = purchase_plan_id
            held.append(existing)

    db.flush()
    return held


def sweep_option_seats(db: Session, *, payment_option) -> int:
    """Give stale holds a chance to resolve before an Option purchase
    is refused for capacity. Returns how many seats were recovered.

    Decision 2. The direct-ticket path has always done this: refused
    for capacity, it sweeps that Gathering and tries once more, so an
    abandoned checkout does not keep a place out of circulation. The
    Payment Option path refused without trying, which could block a
    genuinely available seat behind somebody else's abandoned plan.

    **Call this before beginning your own writes.** ``verify_stale_hold``
    commits — it must, because each answer from Stripe has to survive
    whatever happens to the next one — so anything uncommitted in the
    caller's transaction would be committed along with it.

    Also called with no Event lock held, for the reason the ticket path
    documents: these are external Stripe calls, and making them under a
    row lock is how a checkout turns into a deadlock. The caller takes
    its locks afterwards and recounts, so nothing here is trusted — a
    swept seat still has to be won under the lock.

    Only Gatherings that are *currently* full are swept. A Gathering
    with room needs no recovery, and asking Stripe about holds nobody
    is waiting on would make every purchase pay for the rare case.
    """
    from app.core.config import settings
    from app.services.checkout_orchestration import GRANT_KIND_GATHERING

    if not settings.standalone_gathering_payment_options_enabled:
        return 0

    grants = list(getattr(payment_option, "grants", None) or [])
    event_ids = sorted({
        g.event_id for g in grants
        if g.grant_kind == GRANT_KIND_GATHERING and g.event_id
    })

    recovered = 0
    for event_id in event_ids:
        event = db.get(Event, event_id)
        if event is None or event.capacity is None:
            continue
        if capacity_used(db, event_id) < event.capacity:
            continue
        recovered += sweep_stale_holds(db, event_id=event_id)
    if recovered:
        logger.info(
            "payment option seat recovery: %d stale hold(s) released across "
            "option=%s", recovered, getattr(payment_option, "id", "-"),
        )
    return recovered
