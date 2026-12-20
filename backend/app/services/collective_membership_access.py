"""What a subscription ending does to belonging — and what it must not.

The separation this module defends
----------------------------------
A financial agreement ending **pauses membership-derived access**. It
does not remove the member, does not erase their history, and is not a
moderation decision. ``SpaceMembership.paused`` says exactly that: not
active, recoverable, provenance intact — which is why it is used here
and ``removed`` is not. Using ``removed`` would destroy the
``removal_kind`` that ``may_rejoin`` depends on, and make resubscribing
look like a creator reversing themselves.

Access checks never read Stripe
-------------------------------
The 78 call sites that filter ``status == active`` are untouched and
know nothing about billing. The subscription drives the membership
column; the membership column drives access. That one-way linkage is
what keeps an invited, comped or creator-owned membership unaffected by
anybody's card.

Bookings
--------
Ending membership releases only future reservations whose **sole** basis
was membership. A seat bought with a ticket, a Series pass, a Pathway or
a Payment Option is somebody's property and survives — Stage 4B's
booking attribution is what makes the difference legible, and
``retained_reservations`` already makes a paid seat usable to a former
member.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.platform import (
    BookingStatus, Event, EventBooking, Space, SpaceMembership,
    SpaceMembershipStatus,
)

logger = logging.getLogger(__name__)

#: Booking sources that mean "this seat exists because you belong here".
#: Everything else — a bought ticket, a Payment Option, a caretaker
#: adding somebody — is a claim of its own and is left alone.
MEMBERSHIP_ONLY_SOURCES: frozenset[str] = frozenset({"member"})


#: Subscription statuses that satisfy a paid-membership requirement.
#:
#: Narrower than ``LIVE_STATUSES``, and deliberately: that set includes
#: ``pending``, which is a checkout nobody has paid for yet. A pending
#: agreement must not keep anybody's access when the transition date
#: arrives — abandoning Stripe would otherwise be indistinguishable
#: from paying. ``cancel_scheduled`` *is* here, because the period
#: already paid for is still running.
SATISFYING_STATUSES: frozenset[str] = frozenset({
    CollectiveMembershipStatus.active.value,
    CollectiveMembershipStatus.past_due.value,
    CollectiveMembershipStatus.cancel_scheduled.value,
})


def holds_satisfying_agreement(
    db: Session, *, user_id: str, space_id: str,
) -> bool:
    """Does this member already pay to belong here?"""
    return (
        db.query(CollectiveMembership.id)
        .filter(
            CollectiveMembership.user_id == user_id,
            CollectiveMembership.space_id == space_id,
            CollectiveMembership.status.in_(sorted(SATISFYING_STATUSES)),
        )
        .first()
    ) is not None


def _another_agreement_still_pays(
    db: Session, *, subscription: CollectiveMembership,
) -> bool:
    """Does this member hold a *different* live agreement here?

    Same predicate as :func:`holds_satisfying_agreement`, minus the
    agreement that is ending. Written separately rather than adding a
    parameter there because the two questions differ: that one asks
    "is there anything to buy", this one asks "is the belonging still
    paid for by something else".
    """
    return (
        db.query(CollectiveMembership.id)
        .filter(
            CollectiveMembership.user_id == subscription.user_id,
            CollectiveMembership.space_id == subscription.space_id,
            CollectiveMembership.id != subscription.id,
            CollectiveMembership.status.in_(sorted(SATISFYING_STATUSES)),
        )
        .first()
    ) is not None


def members_without_agreement(
    db: Session, *, space: Space,
) -> list[SpaceMembership]:
    """Active members who would be paused if the transition ran now.

    One predicate, two readers: the transition sweep pauses exactly
    these people, and Creator Studio counts them to tell a creator what
    their date will do. Written once so the warning a creator is shown
    cannot describe a different group from the one the sweep acts on —
    a number that quietly disagreed with the behaviour would be worse
    than no number at all.

    The Collective's owner is never included. They are not paused (see
    ``pause_membership_for_lapse``) and they cannot subscribe to their
    own Collective, so counting them would overstate the impact by one
    and name somebody who has nothing to do.
    """
    rows = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.status == SpaceMembershipStatus.active,
        )
        .all()
    )
    return [
        row for row in rows
        if row.user_id != space.creator_id
        and not holds_satisfying_agreement(
            db, user_id=row.user_id, space_id=space.id,
        )
    ]


@dataclass(frozen=True)
class LapseOutcome:
    membership_paused: bool
    bookings_released: int
    skipped_reason: str | None = None


def _booking_has_independent_support(booking: EventBooking) -> bool:
    """Does anything other than membership hold this seat?

    Reads the attribution Stage 4B put on the row. A pass, a payment or
    a plan each means somebody has a claim that outlived their
    membership; ``creator_manual`` and ``creator_pass`` mean a caretaker
    put them there, which a lapsed card does not undo.
    """
    if booking.access_pass_id:
        return True
    if booking.payment_transaction_id:
        return True
    if booking.purchase_plan_id:
        return True
    source = (booking.source or "").strip()
    if source and source not in MEMBERSHIP_ONLY_SOURCES:
        return True
    return False


def release_membership_only_bookings(
    db: Session, *, user_id: str, space_id: str, now: datetime,
) -> int:
    """Release future seats that only membership was holding.

    Future only: a Gathering that has already happened is history, and
    rewriting attendance because a card later failed would falsify the
    record. Idempotent — an already-cancelled booking is skipped, so a
    reconciler may run this as often as it likes.

    Capacity follows automatically: ``capacity_used`` counts confirmed
    bookings and live holds, so cancelling the row frees the seat
    without any separate bookkeeping.
    """
    rows = (
        db.query(EventBooking)
        .join(Event, Event.id == EventBooking.event_id)
        .filter(
            EventBooking.user_id == user_id,
            Event.space_id == space_id,
            Event.starts_at > now,
            EventBooking.status.in_([
                BookingStatus.confirmed, BookingStatus.pending_payment,
            ]),
        )
        .all()
    )
    released = 0
    for booking in rows:
        if _booking_has_independent_support(booking):
            logger.info(
                "membership lapse: keeping booking=%s event=%s — "
                "supported independently (source=%s pass=%s txn=%s plan=%s)",
                booking.id, booking.event_id, booking.source,
                booking.access_pass_id, booking.payment_transaction_id,
                booking.purchase_plan_id,
            )
            continue
        booking.status = BookingStatus.cancelled
        booking.cancelled_at = now
        released += 1
        logger.info(
            "membership lapse: released booking=%s event=%s user=%s "
            "space=%s — membership was its only support",
            booking.id, booking.event_id, user_id, space_id,
        )
    if released:
        db.flush()
    return released


def pause_membership_for_lapse(
    db: Session, *,
    subscription: CollectiveMembership,
    now: datetime,
    release_bookings: bool = True,
) -> LapseOutcome:
    """The agreement has ended. Pause the belonging it was paying for.

    Deliberately narrow about what it will touch:

    * Only an ``active`` membership is paused. A ``removed`` one has
      already ended for a reason that outranks billing, and overwriting
      it would erase why.
    * The Collective's **owner is never paused**. Their access is
      management, not something they bought, and a creator locked out of
      their own Collective by their own pricing would be absurd.
    * A membership that did not come from this subscription is paused
      just the same — it is membership-derived access that has stopped
      being paid for, however it began. What is *not* touched is any
      purchased entitlement, which lives in its own tables.
    * **Unless another live agreement is still paying for it.** That
      sentence above is true of one agreement at a time, which is the
      only case this function was written for. A member who left and
      rejoined has a *newer* agreement, and a delayed
      ``customer.subscription.deleted`` for the one they left would
      otherwise pause the belonging the new one is paying for — ending
      an old agreement correctly, then revoking current access as a
      side effect. The lookup that finds the agreement is already
      agreement-specific; this is the consequence catching up with it.
    """
    space = db.query(Space).filter(Space.id == subscription.space_id).first()
    if space is not None and space.creator_id == subscription.user_id:
        logger.info(
            "membership lapse: not pausing the Collective's owner "
            "(user=%s space=%s)", subscription.user_id, subscription.space_id,
        )
        return LapseOutcome(False, 0, skipped_reason="collective_owner")


    # Locked before the question below is asked, and that order is
    # the whole point. Deciding whether to pause is a read ("does
    # anything else still pay?") followed by a write ("pause this membership"),
    # and two Stripe deliveries can run those concurrently: a late
    # cancellation for an old agreement and the activation of a new
    # one. Under READ COMMITTED the cancellation's read can miss an
    # activation that commits a moment later, and then pause a
    # membership that is paid for.
    #
    # The activation path writes this same row —
    # ``reactivate_paused_membership`` sets it ``active``,
    # ``ensure_membership_for_purchase`` inserts or updates it — so it
    # holds the row lock until it commits. This blocks, then reads the
    # committed truth rather than a stale snapshot.
    membership = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.space_id == subscription.space_id,
            SpaceMembership.user_id == subscription.user_id,
        )
        .with_for_update()
        .first()
    )

    if _another_agreement_still_pays(db, subscription=subscription):
        logger.info(
            "membership lapse: not pausing — a newer agreement still pays "
            "(user=%s space=%s ending=%s)",
            subscription.user_id, subscription.space_id, subscription.id,
        )
        return LapseOutcome(False, 0, skipped_reason="newer_agreement_pays")

    if membership is None:
        return LapseOutcome(False, 0, skipped_reason="no_membership")

    status = (
        membership.status.value
        if hasattr(membership.status, "value") else str(membership.status)
    )
    if status == SpaceMembershipStatus.paused.value:
        # Already paused. Still sweep bookings — a previous run may have
        # paused and then failed partway.
        released = (
            release_membership_only_bookings(
                db, user_id=subscription.user_id,
                space_id=subscription.space_id, now=now,
            ) if release_bookings else 0
        )
        return LapseOutcome(False, released, skipped_reason="already_paused")
    if status != SpaceMembershipStatus.active.value:
        return LapseOutcome(False, 0, skipped_reason=f"status_{status}")

    membership.status = SpaceMembershipStatus.paused
    db.flush()
    logger.info(
        "membership lapse: paused membership user=%s space=%s (sub=%s)",
        subscription.user_id, subscription.space_id, subscription.id,
    )

    released = (
        release_membership_only_bookings(
            db, user_id=subscription.user_id,
            space_id=subscription.space_id, now=now,
        ) if release_bookings else 0
    )
    return LapseOutcome(True, released)


def reactivate_paused_membership(
    db: Session, *,
    subscription: CollectiveMembership,
    now: datetime,
) -> str:
    """Bring a subscription-lapsed membership back, and nothing else.

    Why this exists rather than widening
    ``membership_grant.ensure_membership_for_purchase``: that function
    deliberately skips a ``paused`` row with ``skipped_reason=
    "status_paused"``, and four other purchase paths share it. Teaching
    it to unpause would mean any purchase of anything could silently
    reverse a pause applied for a reason that had nothing to do with
    that purchase — including ``creator_eligibility``'s. So the narrow
    path is here, reached only by a verified membership payment for the
    same Collective.

    Readmission restrictions still hold. A ``removed`` membership is not
    unpaused by this at any price — ``ensure_membership_for_purchase``
    owns that case and refuses a creator's removal or an admin's
    revocation, which is correct and is left alone.
    """
    # Locked even though this function may not write the row, and that
    # is the point.
    #
    # ``pause_membership_for_lapse`` locks this row before deciding, so
    # the two serialise — but only if *both* sides take the lock. While
    # this side merely read, the lock protected one case and missed its
    # sibling:
    #
    #   * membership ``paused`` — this function unpauses it, the UPDATE
    #     takes a row lock, and a concurrent lapse blocks behind it.
    #     Covered.
    #   * membership already ``active`` — this function returned
    #     ``already_active`` **without touching the row**, so there was
    #     nothing for the lapse to block on. It could read this
    #     member's agreements before the new one committed, see only a
    #     ``pending`` row, and pause a member who had just paid. Nothing
    #     unpauses them afterwards: this function has already run.
    #
    # Reproduced, not theorised — roughly one race in ten in
    # ``test_stage5a4d_concurrency.py``, which recorded
    # ``{'activate': 'activated', 'lapse': 'paused'}`` with a live
    # agreement behind it.
    #
    # Taking the lock on the read makes the "already active" case
    # serialise exactly like the paused one: the lapse waits, then asks
    # its question of committed truth.
    membership = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.space_id == subscription.space_id,
            SpaceMembership.user_id == subscription.user_id,
        )
        .with_for_update()
        .first()
    )
    if membership is None:
        return "no_membership"
    status = (
        membership.status.value
        if hasattr(membership.status, "value") else str(membership.status)
    )
    if status == SpaceMembershipStatus.active.value:
        return "already_active"
    if status != SpaceMembershipStatus.paused.value:
        # ``removed`` and anything new. Not this function's business.
        return f"status_{status}"

    membership.status = SpaceMembershipStatus.active
    db.flush()
    logger.info(
        "collective membership: unpaused membership user=%s space=%s "
        "after payment (sub=%s)",
        subscription.user_id, subscription.space_id, subscription.id,
    )
    return "unpaused"


def end_subscription(
    db: Session, *,
    subscription: CollectiveMembership,
    reason: str,
    now: datetime,
    release_bookings: bool = True,
) -> LapseOutcome:
    """The paid period is over, or grace ran out. Stop everything.

    Cancels at Stripe as well as locally. Grace expiring is not the same
    as Stripe having given up — it may still be retrying on its own
    schedule — so the provider is told explicitly rather than assumed to
    have stopped.
    """
    from app.services.collective_membership_lifecycle import (
        cancel_subscription_now,
    )

    if subscription.status not in (
        CollectiveMembershipStatus.ended.value,
        CollectiveMembershipStatus.cancelled.value,
    ):
        cancel_subscription_now(
            db, subscription=subscription, reason=reason, now=now,
        )
        subscription.status = CollectiveMembershipStatus.ended.value
        subscription.ended_at = now
        subscription.updated_at = now
        db.flush()

        # Said only where access actually stops — never where a
        # cancellation is merely scheduled. Conflating the two is the
        # specific mistake the brief names.
        from app.services import collective_membership_emit as _emit

        _emit.emit_membership_ended(db, sub=subscription)

    return pause_membership_for_lapse(
        db, subscription=subscription, now=now,
        release_bookings=release_bookings,
    )
