"""Transactional messages for the paid Collective membership lifecycle.

Every member-facing fact is resolved **here**, at emit time, from the
member's own agreement — never later from live rows. A resolver or
template that re-derived a price would describe the creator's current
catalogue rather than what this member agreed to pay, which is the one
thing these messages must get right.

Two properties carried over from ``creator_billing_emit`` because both
were learned the hard way:

* **A comms failure never breaks a billing webhook.** The state
  transition is the fact of record and the email is a courtesy on top
  of it. A raising emit would roll back the caller's transaction and
  leave Stripe retrying something already handled.
* **Dedupe keys are per-occurrence, not per-subscription.** A renewal
  is keyed on its invoice, a failure on the window it opened, an ending
  on when it ended — so a replayed webhook sends nothing while a
  genuinely new occurrence still sends.

The creator is never a recipient. What they get is their Payments
received ledger; the rest of a member's billing is not theirs.
"""

from __future__ import annotations

import functools
import logging
from typing import TYPE_CHECKING, Any, Callable, Final

from sqlalchemy.orm import Session

from app.core.public_url import public_app_url
from app.models.collective_membership import (
    CollectiveMembership, is_one_time,
)
from app.models.platform import Space
from app.models.user import User

if TYPE_CHECKING:
    from app.comms.models import CommunicationEvent

logger = logging.getLogger(__name__)


#: Session key holding events emitted here and not yet routed.
#:
#: Routing cannot run inside the transaction that produced the event.
#: ``_route_event_bg`` opens its **own** session and looks the event up
#: by id, so an event that is merely flushed is invisible to it — it
#: logs "event … vanished before routing" and delivers nothing. The
#: queue exists so the decision to route survives until after the
#: commit, which is the only moment it can succeed.
_PENDING_ROUTING: Final = "collective_membership_pending_routing"


def _queue_for_routing(db: Session, event: "CommunicationEvent | None") -> None:
    """Remember an emitted event so it can be routed after the commit."""
    if event is None:
        return
    db.info.setdefault(_PENDING_ROUTING, []).append(event)


def queue_for_routing(db: Session, event: "CommunicationEvent | None") -> None:
    """Public entry to the same queue, for events this module did not emit.

    The queue is keyed to the session, not to this module's events, and
    ``route_pending`` routes each one by its own ``event_type`` — so an
    event emitted elsewhere inside a membership webhook's transaction
    belongs here rather than in parallel post-commit plumbing. The
    creator's "somebody joined" notification on the paid activation
    path is the first such caller.

    Same contract as everything else in the queue: emitted before the
    commit, routed only after it, discarded with the transaction.
    """
    _queue_for_routing(db, event)


def route_pending(db: Session) -> int:
    """Schedule routing for every membership event this session committed.

    **Call only after a successful commit.** The caller owns the
    transaction and only the caller knows it succeeded; this function
    deliberately does not commit, check, or guess.

    ``schedule_routing_if_needed`` is the one call every other trigger
    site in the codebase makes after ``emit()`` — twenty-four modules
    do, and membership did not, which is why the first real membership
    payment produced an event that was written, committed, and never
    delivered. ``background_tasks=None`` runs it inline, matching
    ``creator_billing_handlers``: a webhook has no request-scoped
    background tasks to hang it on.

    Never raises. A message that cannot be scheduled must not turn a
    collected payment into a failed one.
    """
    pending = db.info.pop(_PENDING_ROUTING, [])
    if not pending:
        return 0
    from app.comms.rollout import schedule_routing_if_needed

    routed = 0
    for event in pending:
        try:
            schedule_routing_if_needed(None, event, event.event_type)
            routed += 1
        except Exception:
            logger.exception(
                "collective_membership_emit: could not schedule routing "
                "for event %s — the membership and the payment are "
                "unaffected and the event remains routable",
                getattr(event, "id", "?"),
            )
    return routed


def discard_pending(db: Session) -> None:
    """Forget queued events after a rollback.

    The events went away with the transaction. Routing them would ask
    the delivery layer for rows that no longer exist.
    """
    db.info.pop(_PENDING_ROUTING, None)


def _safe_emit(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def _wrapped(*args: Any, **kwargs: Any) -> "CommunicationEvent | None":
        try:
            event = fn(*args, **kwargs)
        except Exception:
            logger.exception(
                "collective_membership_emit: %s failed — the membership "
                "state is unaffected, no message will be sent for this "
                "transition", fn.__name__,
            )
            return None
        # Queued here rather than at each call site, so all six
        # notifications are covered by one rule and a seventh cannot
        # be added without it.
        db = kwargs.get("db")
        if db is None and args and isinstance(args[0], Session):
            db = args[0]
        if db is not None:
            _queue_for_routing(db, event)
        return event
    return _wrapped


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _money(cents: int | None, currency: str | None) -> str:
    """"A$29" — the member's agreed amount, formatted once, here.

    Whole amounts lose their trailing zeros, because "A$29.00 per month"
    reads like a system and "A$29 per month" reads like a price.
    """
    if cents is None:
        return ""
    symbol = "A$" if (currency or "").upper() == "AUD" else (
        f"{(currency or '').upper()} "
    )
    whole, remainder = divmod(int(cents), 100)
    return f"{symbol}{whole}" if remainder == 0 else (
        f"{symbol}{whole}.{remainder:02d}"
    )


#: How an agreement's interval is said to a member.
#:
#: ``one_time`` reads "once", not "per once" — the templates compose
#: this straight after the amount, so "A$199 once" is the sentence.
_INTERVALS = {"month": "per month", "year": "per year", "one_time": "once"}


def _base_payload(
    db: Session, sub: CollectiveMembership,
) -> dict[str, Any]:
    space = db.query(Space).filter(Space.id == sub.space_id).first()
    user = db.query(User).filter(User.id == sub.user_id).first()
    slug = space.slug if space else ""
    return {
        "first_name": ((getattr(user, "name", "") or "").split(" ") or [""])[0],
        "collective_name": space.name if space else "",
        "collective_url": public_app_url(f"/spaces/{slug}") if slug else "",
        #: The Collective's own timezone, so a date a member reads is
        #: the date where the Collective lives rather than in UTC.
        #: There is no per-member timezone to use; this is the same
        #: reference ``membership_pricing.transition_instant`` already
        #: treats as authoritative for membership dates.
        "collective_timezone": (getattr(space, "timezone", None) or ""),
        "membership_url": public_app_url("/settings/membership"),
        # The agreement, not the catalogue.
        "amount_label": _money(sub.amount_cents, sub.currency),
        "interval_label": _INTERVALS.get(sub.interval, ""),
        # Derived, not assumed. This was hard-coded False while a
        # one-off joining fee could not be bought; once 5A.3c made it
        # buyable, leaving it would have told somebody who paid once
        # that their membership "continues until you cancel it" —
        # the misleading renewal reference §13 forbids, sent to the
        # one member it is least true of.
        "one_time": is_one_time(sub),
    }


@_safe_emit
def emit_membership_purchased(
    db: Session, *, sub: CollectiveMembership,
) -> "CommunicationEvent | None":
    """The first verified payment made them a member."""
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["next_renewal_at"] = _iso(sub.current_period_end)
    return comms_emit(
        db,
        event_type="collective.membership.purchased",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id, "space_id": sub.space_id},
        payload=payload,
        # One welcome per agreement, however many times the activating
        # webhook is replayed.
        dedupe_key=f"cmem_purchased:{sub.id}",
    )


@_safe_emit
def emit_membership_renewed(
    db: Session, *, sub: CollectiveMembership, invoice_id: str,
) -> "CommunicationEvent | None":
    """A later payment landed. Keyed on the invoice, so a replay is silent."""
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["next_renewal_at"] = _iso(sub.current_period_end)
    start, end = sub.current_period_start, sub.current_period_end
    payload["period_label"] = (
        f"{start.strftime('%-d %B')} to {end.strftime('%-d %B %Y')}"
        if start and end else ""
    )
    return comms_emit(
        db,
        event_type="collective.membership.renewed",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id, "invoice_id": invoice_id},
        payload=payload,
        dedupe_key=f"cmem_renewed:{sub.id}:{invoice_id}",
    )


@_safe_emit
def emit_membership_payment_failed(
    db: Session, *, sub: CollectiveMembership,
) -> "CommunicationEvent | None":
    """A NEW grace window opened.

    Keyed on the window's own expiry, so repeated failures inside one
    window stay silent — the window runs from the first failure and does
    not extend — while a later, genuinely separate failure gets its own
    message.
    """
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["grace_expires_at"] = _iso(sub.grace_expires_at)
    return comms_emit(
        db,
        event_type="collective.membership.payment_failed",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id},
        payload=payload,
        dedupe_key=f"cmem_failed:{sub.id}:{_iso(sub.grace_expires_at)}",
    )


@_safe_emit
def emit_membership_cancellation_scheduled(
    db: Session, *, sub: CollectiveMembership,
) -> "CommunicationEvent | None":
    """Renewal stopped; the paid period continues.

    Deliberately not an ending, and the template says so with a date.
    """
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["access_until"] = _iso(sub.current_period_end)
    return comms_emit(
        db,
        event_type="collective.membership.cancellation_scheduled",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id},
        payload=payload,
        # Keyed on the period it preserves, so cancelling, resuming and
        # cancelling again inside one period sends once, while the same
        # choice in a later period sends again.
        dedupe_key=(
            f"cmem_cancel_sched:{sub.id}:{_iso(sub.current_period_end)}"
        ),
    )


@_safe_emit
def emit_membership_ended(
    db: Session, *, sub: CollectiveMembership,
) -> "CommunicationEvent | None":
    """Access has actually ended — not merely scheduled to."""
    from app.comms import Source, emit as comms_emit

    return comms_emit(
        db,
        event_type="collective.membership.ended",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id},
        payload=_base_payload(db, sub),
        dedupe_key=f"cmem_ended:{sub.id}:{_iso(sub.ended_at)}",
    )


@_safe_emit
def emit_voluntary_departure(
    db: Session, *, sub: CollectiveMembership, billing_cancelled: bool,
    departed_at: Any, offerings_retained: int = 0,
) -> "CommunicationEvent | None":
    """They chose to leave, and here is what that did to the billing.

    Not :func:`emit_membership_ended`, which describes a membership
    running out — something that happened *to* a member. This one is
    their own decision, taken a moment ago, and the wording has to
    match or it reads as a notice about somebody else's action.

    ``billing_cancelled`` carries the honest outcome rather than an
    assumption. Cancelling at Stripe can fail while the departure
    itself succeeds — deliberately, because a member must be able to
    leave even when Stripe is unreachable — and in that case the
    message says the cancellation is still being finalised instead of
    promising that payments have stopped.

    Keyed on the departure instant, so a member who leaves, rejoins
    and leaves again is told each time.
    """
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["billing_cancelled"] = bool(billing_cancelled)
    payload["offerings_retained"] = int(offerings_retained or 0)
    return comms_emit(
        db,
        event_type="collective.membership.voluntary_departure",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id},
        payload=payload,
        dedupe_key=f"cmem_departed:{sub.id}:{_iso(departed_at)}",
    )


@_safe_emit
def emit_departure_billing_stopped(
    db: Session, *, sub: CollectiveMembership,
) -> "CommunicationEvent | None":
    """The retry worked. Said only to somebody who was told it hadn't.

    Reached from the reconciler's billing-after-departure sweep, which
    only ever picks up agreements still live after the member has
    gone — exactly the case where the departure notice had to say the
    cancellation was still being finalised. It closes that sentence
    rather than contradicting it.
    """
    from app.comms import Source, emit as comms_emit

    return comms_emit(
        db,
        event_type="collective.membership.departure_billing_stopped",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id},
        payload=_base_payload(db, sub),
        dedupe_key=f"cmem_departure_billing_stopped:{sub.id}",
    )


@_safe_emit
def emit_membership_payment_method_updated(
    db: Session, *, sub: CollectiveMembership, setup_session_id: str,
) -> "CommunicationEvent | None":
    """The card on this one membership was changed.

    A security-sensitive account change: no money moves, but somebody
    who did not make it needs to hear that it happened, which is why
    it is transactional and not subject to a preference.

    Keyed on the **setup Session**, not the agreement. A member may
    legitimately change their card more than once on one membership,
    and each genuine change deserves its own confirmation — while the
    two completion paths for a single change (the return page and the
    webhook) must produce exactly one. The Session id is the identity
    of the change itself, so it separates those two cases where an
    agreement id would collapse them.
    """
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["next_renewal_at"] = _iso(sub.current_period_end)
    return comms_emit(
        db,
        event_type="collective.membership.payment_method_updated",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={
            "collective_membership_id": sub.id,
            "setup_session_id": setup_session_id,
        },
        payload=payload,
        dedupe_key=f"cmem_pm_updated:{sub.id}:{setup_session_id}",
    )


@_safe_emit
def emit_membership_renewal_resumed(
    db: Session, *, sub: CollectiveMembership,
) -> "CommunicationEvent | None":
    """They turned renewal back on before the period ran out.

    Not :func:`emit_membership_reactivated`, which says access has been
    *restored*. This member never lost access — they changed their mind
    while still inside the period they had paid for, and telling them
    their access was back would invent an interruption that never
    happened.

    Keyed on the agreement and the period it was resumed within, so
    cancelling and resuming twice inside one period confirms once while
    a genuine second period can confirm again.
    """
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["next_renewal_at"] = _iso(sub.current_period_end)
    return comms_emit(
        db,
        event_type="collective.membership.renewal_resumed",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id},
        payload=payload,
        dedupe_key=(
            f"cmem_renewal_resumed:{sub.id}:{_iso(sub.current_period_end)}"
        ),
    )


@_safe_emit
def emit_membership_reactivated(
    db: Session, *, sub: CollectiveMembership,
) -> "CommunicationEvent | None":
    """A paused membership came back after a payment."""
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["next_renewal_at"] = _iso(sub.current_period_end)
    return comms_emit(
        db,
        event_type="collective.membership.reactivated",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id},
        payload=payload,
        dedupe_key=(
            f"cmem_reactivated:{sub.id}:{_iso(sub.current_period_start)}"
        ),
    )


@_safe_emit
def emit_join_approved_awaiting_payment(
    db: Session, *, space: Space, user: User, occasion: str = "",
) -> "CommunicationEvent | None":
    """Their access request was approved; the fee is still outstanding.

    The only message in this module with **no agreement behind it** —
    there is nothing to buy from yet, which is exactly what it says. So
    it builds its payload from the Collective and the person rather
    than through ``_base_payload``, and it quotes the creator's
    *current* advertised price because that is the only price there is.
    Every other message here deliberately refuses to do that, and the
    distinction is worth keeping clear: those describe an agreement the
    member already holds, this one describes an offer they have not
    accepted.

    Where it sends them is the Collective's **joining surface**, not
    ``/spaces/<slug>`` and not About. The members' area is not theirs
    yet, and About does not render at all for a ``visibility='private'``
    Collective — 404 to anybody without an active membership — so it
    would be a dead end on exactly the Collectives most likely to be
    approval-only. ``/join`` reads the eligibility-gated offer endpoint
    and works for both visibilities.

    Dedupe is per **approval**, not per person. ``occasion`` carries
    what makes one approval different from the next — the request row
    and the moment it was approved — so a retried click sends one
    message while a genuine second approval sends another.

    That distinction stopped being an edge case when 5A.4e made an
    unused approval revocable: revoke, re-request, approve again is now
    a workflow a creator can actually perform, and keyed on the pair
    alone the second approval would have notified nobody. Callers that
    pass no ``occasion`` keep the old once-per-person behaviour, which
    is the safe default for anything that is not a fresh decision.
    """
    from app.comms import Source, emit as comms_emit
    from app.services import membership_pricing_terms as terms

    slug = space.slug or ""
    payload = {
        "first_name": ((getattr(user, "name", "") or "").split(" ") or [""])[0],
        "collective_name": space.name or "",
        "collective_url": (
            public_app_url(f"/spaces/{slug}/join") if slug else ""
        ),
        "collective_timezone": (getattr(space, "timezone", None) or ""),
        "membership_url": public_app_url("/settings/membership"),
    }

    # The offer, named as an offer, and priced by the same function
    # checkout prices it with — so the figure in the message cannot
    # drift from the figure on the button.
    #
    # ``resolve_any`` rather than ``resolve``: the latter knows only the
    # two recurring arrangements and raises a 409 for ``paid_one_time``,
    # which would have sent an approved one-time buyer a message with no
    # price and no ``one_time`` key — describing the one arrangement it
    # is least true of as though it recurred. ``resolve_any`` is the
    # single entry point for all three, and is what the checkout uses.
    #
    # It still raises a 409 for a Collective whose pricing is
    # incomplete. That must not silence the message: being told "you
    # are approved, and membership here is paid" is the part this
    # person needs, and a missing amount is the creator's
    # configuration problem rather than a reason to leave an approved
    # member hearing nothing. The templates already omit the money
    # line when no terms are present.
    try:
        agreed = terms.resolve_any(space)
    except Exception:
        logger.info(
            "join_approved_awaiting_payment: no resolvable terms for "
            "space=%s — sending without a price", space.id,
        )
    else:
        payload["amount_label"] = _money(agreed.amount_cents, agreed.currency)
        payload["interval_label"] = _INTERVALS.get(agreed.interval, "")
        payload["one_time"] = agreed.is_one_time
    return comms_emit(
        db,
        event_type="collective.membership.join_approved_awaiting_payment",
        source_type=Source.COLLECTIVE,
        source_id=space.id,
        actor_user_id=user.id,
        subject_type="space",
        subject_id=space.id,
        context={"space_id": space.id},
        payload=payload,
        dedupe_key=(
            f"cmem_join_approved:{space.id}:{user.id}:{occasion}"
            if occasion else
            f"cmem_join_approved:{space.id}:{user.id}"
        ),
    )


@_safe_emit
def emit_purchase_undeliverable(
    db: Session, *, sub: CollectiveMembership, refund_amount_cents: int,
    refund_operation_id: str,
) -> "CommunicationEvent | None":
    """Their money is coming back, because we could not deliver.

    Sent when Stripe **accepts** the refund, which is not when the
    member sees it — card refunds take days. So the wording is "on its
    way", and ``purchase.refunded`` is the separate message that fires
    from the refund webhook once Stripe has settled it. Two facts, two
    messages; collapsing them would have this one promise something
    the bank had not done.

    Keyed on the refund operation, so one message per refund attempt. A
    retry after a failed attempt is a new operation and a new message,
    which is correct: the member was never told about the one that
    failed.
    """
    from app.comms import Source, emit as comms_emit

    payload = _base_payload(db, sub)
    payload["refund_amount_label"] = _money(refund_amount_cents, sub.currency)
    payload["refund_pending"] = True
    return comms_emit(
        db,
        event_type="collective.membership.purchase_undeliverable",
        source_type=Source.FRESH_COLLECTIVE,
        actor_user_id=sub.user_id,
        subject_type="collective_membership",
        subject_id=sub.id,
        context={"collective_membership_id": sub.id, "space_id": sub.space_id},
        payload=payload,
        dedupe_key=f"cmem_undeliverable:{refund_operation_id}",
    )
