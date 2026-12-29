"""Catching what the webhooks missed.

Webhooks are not guaranteed to arrive once, in order, or at all. Most of
the time they do, and this sweep finds nothing. The cases it exists for
are the ones where silence costs money or access:

``grace_expired``
    A renewal failed, the window passed and nothing recovered. Ends the
    agreement — **at Stripe as well as locally**, because grace expiring
    is Fresh Collective's policy and not Stripe giving up; it may still
    be retrying.

``period_elapsed``
    A cancellation was scheduled and the paid period has run out.
    Stripe's own ``customer.subscription.deleted`` normally does this;
    this is the backstop for when it does not arrive.

``billing_after_departure``
    **The one that matters most.** A membership has ended — left,
    removed or banned — and the agreement is still live. Either the
    Stripe cancel failed at the time or an agreement was opened after.
    Retried here, which is the durable recovery ``end_membership``
    promises when it cannot reach Stripe.

``paid_transition``
    A Collective's ``paid_membership_effective_at`` has passed and a
    member has no paid agreement. Their membership pauses. Nobody is
    charged and nobody is subscribed: the creator told their members,
    and those who did not subscribe lose membership-derived access.

Safe to run as often as the schedule likes. Every branch checks the
state it is about to change, so a second pass over the same row does
nothing, and a run that dies halfway leaves the rows it already fixed
fixed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.platform import (
    Space, SpaceMembership, SpaceMembershipStatus,
)
from app.services import collective_membership_access as access
from app.services import collective_membership_lifecycle as lifecycle
from app.spaces import membership_pricing

from app.services import collective_membership_emit as _emit

logger = logging.getLogger(__name__)


@dataclass
class ReconcileReport:
    grace_expired: int = 0
    period_elapsed: int = 0
    billing_after_departure: int = 0
    billing_after_departure_failed: int = 0
    transitions_paused: int = 0
    bookings_released: int = 0
    #: Stage 5A.4e — payments Stripe took that FC had not recorded.
    #: ``recovery_needs_attention`` is the one an alert should key on:
    #: a paid agreement that could not be resolved automatically and is
    #: deliberately **not** forced.
    recovery_recovered: int = 0
    recovery_closed_dead: int = 0
    recovery_needs_attention: int = 0
    recovery_unreadable: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "grace_expired": self.grace_expired,
            "period_elapsed": self.period_elapsed,
            "billing_after_departure": self.billing_after_departure,
            "billing_after_departure_failed":
                self.billing_after_departure_failed,
            "transitions_paused": self.transitions_paused,
            "bookings_released": self.bookings_released,
            "recovery_recovered": self.recovery_recovered,
            "recovery_closed_dead": self.recovery_closed_dead,
            "recovery_needs_attention": self.recovery_needs_attention,
            "recovery_unreadable": self.recovery_unreadable,
            "errors": self.errors,
        }


def _sweep_grace_expired(
    db: Session, *, now: datetime, report: ReconcileReport,
) -> None:
    rows = (
        db.query(CollectiveMembership)
        .filter(
            CollectiveMembership.status
            == CollectiveMembershipStatus.past_due.value,
            CollectiveMembership.grace_expires_at.isnot(None),
            CollectiveMembership.grace_expires_at < now,
        )
        .all()
    )
    for sub in rows:
        # Read before the attempt. After ``db.rollback()`` these
        # attributes are expired and reloading them can raise, which
        # would lose the very error being reported.
        sub_id = sub.id
        try:
            outcome = access.end_subscription(
                db, subscription=sub, reason="grace_expired", now=now,
            )
            report.grace_expired += 1
            report.bookings_released += outcome.bookings_released
            db.commit()
            _emit.route_pending(db)
        except Exception as exc:
            db.rollback()
            _emit.discard_pending(db)
            report.errors.append(f"grace_expired {sub_id}: {exc}")
            logger.exception(
                "membership reconcile: could not end lapsed sub=%s", sub_id,
            )


def _sweep_period_elapsed(
    db: Session, *, now: datetime, report: ReconcileReport,
) -> None:
    rows = (
        db.query(CollectiveMembership)
        .filter(
            CollectiveMembership.status
            == CollectiveMembershipStatus.cancel_scheduled.value,
            CollectiveMembership.current_period_end.isnot(None),
            CollectiveMembership.current_period_end < now,
        )
        .all()
    )
    for sub in rows:
        sub_id = sub.id
        try:
            outcome = access.end_subscription(
                db, subscription=sub, reason="paid_period_ended", now=now,
            )
            report.period_elapsed += 1
            report.bookings_released += outcome.bookings_released
            db.commit()
            _emit.route_pending(db)
        except Exception as exc:
            db.rollback()
            _emit.discard_pending(db)
            report.errors.append(f"period_elapsed {sub_id}: {exc}")
            logger.exception(
                "membership reconcile: could not close expired sub=%s", sub_id,
            )


#: What this sweep may cancel: a billing agreement left behind by a
#: departure. Deliberately ``_CANCELLABLE_STATUSES`` **minus**
#: ``pending``.
#:
#: The reason is *not* that a pending agreement has never billed — it
#: may well have. Stripe can take the money and the webhook can still
#: be in flight, so ``pending`` means "we have not yet recorded an
#: outcome", not "no money has moved". That is precisely why it must be
#: excluded: of the two things a pending row can be, cancelling is
#: wrong for both.
#:
#:   * **Paid, webhook in flight** — the member has been charged and
#:     is about to become active. Cancelling destroys a membership they
#:     have paid for.
#:   * **Abandoned checkout** — there is nothing to cancel.
#:     ``cancel_subscription_now`` only calls Stripe when
#:     ``stripe_subscription_id`` is set, and a pending row from an
#:     unfinished checkout has none, so sweeping it only rewrites a
#:     local status. The row is tidied by ``_supersede`` the next time
#:     that member opens checkout, and it blocks nothing meanwhile.
#:
#: So the exclusion protects the first case and costs nothing in the
#: second. See :func:`_sweep_billing_after_departure`.
_SWEEPABLE_AFTER_DEPARTURE: frozenset[str] = (
    lifecycle._CANCELLABLE_STATUSES
    - {CollectiveMembershipStatus.pending.value}
)


def _sweep_billing_after_departure(
    db: Session, *, now: datetime, report: ReconcileReport,
) -> None:
    """Live agreements whose membership has already ended.

    The retry behind ``end_membership``'s promise. A failure here is
    logged as an ERROR and counted, never swallowed: it means somebody
    who has left is still being charged.

    **Scoped to agreements that existed when the member left**, and that
    is not a refinement — without it this sweep reaches across a
    departure into the member's *next* agreement. A paid rejoin inserts
    a ``pending`` agreement while the ``SpaceMembership`` is still
    ``removed``, because activation only happens when the webhook
    arrives. That pair matched every filter here, so a member who left
    and rejoined inside one reconciler cadence had the subscription they
    had just bought cancelled by the cleanup for the one they left.
    Production testing on 15 December saw the visible half of this: a
    "payments have stopped" notice arriving minutes after a new
    purchase.

    Two independent rails, because one of them has a hole:

    * **``created_at <= removed_at``** — the agreement existed when the
      member left. ``removed_at`` is the boundary rather than agreement
      identity because the sweep has to find agreements nobody recorded
      a link to.
    * **never ``pending``** — and this is the rail that does not depend
      on a timestamp. A rejoin's new agreement is exactly ``pending``
      until its webhook lands, so even where ``removed_at`` is null and
      the first rail cannot apply, a new agreement is out of reach.
      Note this is not a claim that a pending agreement has not billed:
      it may have, with the webhook still in flight, which is the
      stronger reason not to cancel it. See
      ``_SWEEPABLE_AFTER_DEPARTURE``.

    A null ``removed_at`` predates migration 166 and so does any
    *billing* agreement it could match, so those are still let through
    rather than stranded — leaving a departed member being billed is the
    worse failure. The ``pending`` rail is what makes that fallback safe
    instead of a reopened hole.

    Boundary equality is deliberately inclusive: an agreement created at
    exactly ``removed_at`` reads as pre-existing. A rejoin is created
    strictly after the departure commits, and the ``pending`` rail
    covers it regardless, so the tie cannot admit a newer agreement.
    """
    rows = (
        db.query(CollectiveMembership, SpaceMembership)
        .join(
            SpaceMembership,
            (SpaceMembership.user_id == CollectiveMembership.user_id)
            & (SpaceMembership.space_id == CollectiveMembership.space_id),
        )
        .filter(
            CollectiveMembership.status.in_(
                sorted(_SWEEPABLE_AFTER_DEPARTURE)
            ),
            SpaceMembership.status == SpaceMembershipStatus.removed,
            or_(
                SpaceMembership.removed_at.is_(None),
                CollectiveMembership.created_at <= SpaceMembership.removed_at,
            ),
        )
        .all()
    )
    for sub, membership in rows:
        sub_id, user_id, space_id = sub.id, sub.user_id, sub.space_id
        try:
            lifecycle.cancel_subscription_now(
                db, subscription=sub,
                reason="reconcile:membership_already_ended", now=now,
            )
            report.billing_after_departure += 1
            # Closes the departure notice that could only say the
            # cancellation was still being finalised — and *only* that
            # one. ``payment_action_required`` is set by
            # ``end_membership`` exactly when the Stripe cancellation
            # failed, which is exactly when the member was told it was
            # unfinished. Emitting without checking produced a
            # "the cancellation we were finalising is complete" notice
            # to a member whose departure notice had already said it was
            # done: a message referring back to a state they were never
            # in. Silence is correct when there is nothing to close.
            if membership.payment_action_required:
                _emit.emit_departure_billing_stopped(db, sub=sub)
            logger.warning(
                "membership reconcile: stopped billing that outlived a "
                "departure sub=%s user=%s space=%s",
                sub_id, user_id, space_id,
            )
            db.commit()
            _emit.route_pending(db)
        except Exception as exc:
            db.rollback()
            _emit.discard_pending(db)
            report.billing_after_departure_failed += 1
            report.errors.append(f"billing_after_departure {sub_id}: {exc}")
            logger.exception(
                "membership reconcile: STILL cannot stop billing for a "
                "departed member sub=%s user=%s space=%s",
                sub_id, user_id, space_id,
            )


def _sweep_paid_transitions(
    db: Session, *, now: datetime, report: ReconcileReport,
) -> None:
    """Collectives whose paid-membership date has arrived.

    Pauses members who have no live paid agreement. Charges nobody,
    subscribes nobody, and emails nobody — the creator owns that
    conversation, and by this point they have had it.

    The Collective's owner is never paused; ``pause_membership_for_lapse``
    refuses that case, so this does not have to remember to.
    """
    spaces = (
        db.query(Space)
        .filter(
            Space.paid_membership_effective_at.isnot(None),
            Space.paid_membership_effective_at <= now,
        )
        .all()
    )
    for space in spaces:
        # A date on a Collective that does not charge for membership
        # pauses people out of something they cannot buy their way back
        # into: eligibility answers NOT_PAID, so there is no checkout to
        # open. The settings route clears the date when pricing leaves
        # paid, and this is the second half of that — a row already
        # carrying the combination, however it got there, is skipped
        # rather than acted on.
        if not membership_pricing.transition_supported(space.pricing_type):
            logger.info(
                "membership reconcile: skipping transition for space=%s — "
                "pricing_type=%s offers no subscription to hold",
                space.slug, space.pricing_type,
            )
            continue
        # The same objection, arriving by the other road: the pricing
        # type offers a subscription, and this deployment cannot sell
        # it. Pausing here would take somebody's access for not having
        # bought a thing the platform has switched off — the checkout
        # answers ``membership_billing_unavailable``, so there is no
        # door for them to go through and nothing they could have done
        # differently.
        #
        # Deliberately a *skip*, not a pause that is later reversed:
        # unpausing is not a clean inverse. It would emit, it would
        # churn access, and it would do so to people who were never
        # at fault. The date does not expire while it waits — the
        # sweep finds the Collective again on the next tick after
        # billing returns, and pauses exactly whoever still holds no
        # agreement then.
        #
        # Nothing else in this reconciler is affected. Grace expiry,
        # paid-period expiry and the stop-billing-for-a-departed-member
        # retry all run regardless, because each of those services an
        # agreement that already exists.
        if membership_pricing.membership_payment_unavailable(
            space.pricing_type
        ):
            logger.info(
                "membership reconcile: skipping transition for space=%s — "
                "membership payments are unavailable, so nobody is paused "
                "for not having bought one",
                space.slug,
            )
            continue
        space_id, space_slug = space.id, space.slug
        # The same predicate Creator Studio counts when it warns a
        # creator what their date will do — see
        # ``access.members_without_agreement``.
        for membership in access.members_without_agreement(db, space=space):
            member_user_id = membership.user_id
            try:
                # A synthetic agreement carrying only the identity the
                # pause needs. Nothing is written for it — this member
                # never had an agreement, which is precisely why they
                # are being paused.
                stand_in = CollectiveMembership(
                    id="reconcile-transition",
                    user_id=membership.user_id,
                    space_id=space.id,
                    status=CollectiveMembershipStatus.ended.value,
                    interval="month", interval_count=1,
                    amount_cents=1, currency="AUD",
                )
                outcome = access.pause_membership_for_lapse(
                    db, subscription=stand_in, now=now,
                )
                if outcome.membership_paused:
                    report.transitions_paused += 1
                report.bookings_released += outcome.bookings_released
                db.commit()
                _emit.route_pending(db)
            except Exception as exc:
                db.rollback()
                _emit.discard_pending(db)
                report.errors.append(
                    f"paid_transition {space_slug}/{member_user_id}: {exc}"
                )
                logger.exception(
                    "membership reconcile: transition pause failed "
                    "space=%s user=%s", space_id, member_user_id,
                )


def _sweep_paid_but_pending(
    db: Session, *, now: datetime, report: ReconcileReport,
) -> None:
    """Record payments Stripe took that no webhook ever landed.

    Stage 5A.4e. Lives here rather than in its own cron because the
    reconciler already runs every fifteen minutes and already owns
    "catch what the webhooks missed" — a second job would be a second
    place for that answer to drift.

    Per-row transactions, like every sweep above: one agreement that
    cannot be resolved must not roll back the ones already recorded.

    The work itself is in
    ``collective_membership_recovery``, which reads Stripe and **writes
    nothing there**. What it cannot resolve it reports rather than
    forces — an admission legitimately refused stays refused.
    """
    from app.services import collective_membership_recovery as recovery

    rows = recovery.candidates(db, now=now)
    if not rows:
        return

    sweep = recovery.RecoveryReport()
    for row in rows:
        try:
            recovery.recover_one(db, row=row, now=now, report=sweep)
            db.commit()
            _emit.route_pending(db)
        except Exception as exc:                 # pragma: no cover - defensive
            db.rollback()
            _emit.discard_pending(db)
            report.errors.append(f"recovery {row.id}: {exc}")
            logger.exception(
                "membership reconcile: recovery failed for sub=%s", row.id,
            )

    report.recovery_recovered += sweep.recovered
    report.recovery_closed_dead += sweep.closed_dead
    report.recovery_needs_attention += sweep.needs_attention
    report.recovery_unreadable += sweep.unreadable

    if sweep.needs_attention:
        # ERROR so it reaches Sentry, which is where these are triaged.
        # Each row was already logged individually with its reason; this
        # is the one line that says a run needs looking at.
        logger.error(
            "membership reconcile: %s paid membership(s) could not be "
            "resolved automatically and need a person — %s",
            sweep.needs_attention, sweep.details,
        )
    if sweep.recovered or sweep.closed_dead:
        logger.warning(
            "membership reconcile: recovery %s", sweep.as_dict(),
        )


def reconcile_collective_memberships(
    db: Session, *, now: datetime | None = None,
) -> ReconcileReport:
    """Run every sweep. Commits per row, so one bad row cannot undo the rest."""
    now = now or datetime.utcnow()
    report = ReconcileReport()
    _sweep_grace_expired(db, now=now, report=report)
    _sweep_period_elapsed(db, now=now, report=report)
    _sweep_billing_after_departure(db, now=now, report=report)
    _sweep_paid_transitions(db, now=now, report=report)
    _sweep_paid_but_pending(db, now=now, report=report)
    logger.info("membership reconcile: %s", report.as_dict())
    return report
