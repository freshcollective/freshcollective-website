"""Resolvers for collective-membership events.

R2A coverage: ``collective.invitation.sent`` — one recipient (the
prospective member), addressed by the email the creator entered on
the draft invitation. The recipient almost never has a Fresh
Collective account yet, so we address them via
``recipient_address_override`` and fall back to the inviter's
user_id for ``ResolvedRecipient.user_id`` (the decision pipeline
requires a real id).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.comms.models import CommunicationEvent
from app.comms.recipients import (
    collective_financial_recipients,
    collective_leaders,
)
from app.comms.routing.resolver import ResolvedRecipient, resolver_for


@resolver_for("collective.invitation.sent")
class InvitationSentResolver:
    event_type = "collective.invitation.sent"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        payload = event.payload or {}
        target = payload.get("recipient_email")
        if not isinstance(target, str) or not target:
            return []
        # A prospective member usually has no account yet. We need a
        # real user_id for the ResolvedRecipient (the decision layer
        # loads preferences off it); the inviter is the only party we
        # can be sure has one, and using them keeps the audit trail
        # honest ("this send was authorised by this inviter").
        pipeline_user_id = event.actor_user_id
        if not pipeline_user_id:
            return []
        return [
            ResolvedRecipient(
                user_id=pipeline_user_id,
                role_in_event="invitee",
                human_reason=(
                    "A creator invited you to join their Collective on "
                    "Fresh Collective."
                ),
                recipient_address_override=target,
                template_context={
                    "inviter_name":     payload.get("inviter_name") or "",
                    "collective_name":  payload.get("collective_name") or "",
                    "accept_url":       payload.get("accept_url") or "",
                },
            ),
        ]


@resolver_for("collective.purchase.received")
class CollectivePurchaseReceivedResolver:
    """Who hears that someone bought access to this Collective.

    **The owner, and only the owner** — because this email carries
    ``amount_display``.

    Corrected in Stage 1 (Notifications). This resolver previously
    fanned out to the owner *plus* every active creator and
    **moderator** membership, on the reasoning that it was following
    the canonical "leader" rule used by ``_get_managed_space`` and
    ``SpaceViewer.is_leader``. That rule is right for managing a
    Collective and wrong for seeing its money: moderators *"do not own
    the collective and do not inherit billing privileges"*
    (``docs/permissions-matrix.md:142``), and
    ``creator.routes._resolve_owned_space_ids`` — which exists for
    precisely this question — resolves financial scope as
    ``Space.creator_id`` alone.

    An additional creator is excluded for the same reason, which is
    worth stating because it is the less obvious half: every Creator
    Studio financial surface keys on ``Space.creator_id``, not on the
    creator role, so a co-creator who cannot open Payments received
    for this Collective should not be sent its figures by email
    either.

    A platform administrator receives nothing here on the strength of
    their platform role. ``_get_managed_space`` already takes that
    position — *"Platform admins do not get automatic creator rights
    over other creators' collectives here"* — and the admin portal is
    where cross-Collective oversight belongs. An admin who genuinely
    owns this Collective is picked up as its owner.

    The buyer is excluded: a creator buying from their own Collective
    does not need telling.

    The owner-exclusion defect this docstring used to flag in
    ``notification_service.trigger_event_booking_creator`` has since
    been fixed; both now resolve through ``comms.recipients``.
    """

    event_type = "collective.purchase.received"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        payload = event.payload or {}
        space_id = (event.context or {}).get("space_id") or payload.get("space_id")
        if not space_id:
            return []

        # Owner only. This resolver used to fan out to the owner plus
        # every active creator **and moderator** membership — and the
        # template it feeds carries ``amount_display``. Moderators are
        # excluded from financial visibility by
        # ``docs/permissions-matrix.md:142`` and by
        # ``creator.routes._resolve_owned_space_ids``, which exists for
        # exactly this rule and says so in its docstring; an additional
        # creator is excluded too, because every Creator Studio
        # financial surface keys on ``Space.creator_id`` rather than on
        # the creator role. Somebody who cannot open Payments received
        # for this Collective should not learn its figures by email.
        leader_ids = collective_financial_recipients(
            db, space_id, exclude_user_id=event.actor_user_id,
        )
        if not leader_ids:
            return []

        keys = (
            "buyer_name", "collective_name", "experience_name",
            "amount_display", "payment_mode", "session_count", "cta_url",
            # Resolved at emit time from the option's attaches_to_kind,
            # so the template does not re-query to learn what was sold.
            "experience_kind", "purchase_verb", "purchase_suffix",
            "is_free",
        )
        context = {k: payload.get(k) for k in keys}
        return [
            ResolvedRecipient(
                user_id=leader_id,
                role_in_event="creator",
                human_reason=(
                    "Someone bought access to a Collective you run on "
                    "Fresh Collective."
                ),
                template_context=context,
            )
            for leader_id in leader_ids
        ]


@resolver_for("collective.membership.welcome")
class CollectiveMembershipWelcomeResolver:
    """One recipient: the person who just became a member.

    ``actor_user_id`` is the new member — set by
    ``emit_collective_welcome``, which is the only emitter. Everything
    the template needs was resolved at emit time and travels on the
    payload, so this does not re-query the domain graph; that keeps the
    rendered copy identical to what the creator previewed.

    No leader fan-out here. The Collective's leaders hear about a *sale*
    through ``collective.purchase.received``; this is the member's own
    greeting and goes to them alone.
    """

    event_type = "collective.membership.welcome"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        if not event.actor_user_id:
            return []
        p = event.payload or {}
        return [
            ResolvedRecipient(
                user_id=event.actor_user_id,
                role_in_event="new_member",
                human_reason=(
                    "You joined "
                    f"{p.get('collective_name') or 'a Collective'} "
                    "on Fresh Collective."
                ),
                template_context={
                    "space_id":           p.get("space_id") or "",
                    "collective_name":    p.get("collective_name") or "",
                    "member_first_name":  p.get("member_first_name") or "",
                    "creator_name":       p.get("creator_name") or "",
                    "collective_url":     p.get("collective_url") or "",
                    "join_source":        p.get("join_source") or "",
                },
            ),
        ]


@resolver_for("collective.membership.joined")
class CollectiveMembershipJoinedResolver:
    """The Collective's leaders hear that somebody joined.

    Community awareness, not money — so this uses
    :func:`collective_leaders` (owner + active creator role) rather
    than the owner-only financial rule above. Nothing in the payload
    is financial: a name, the Collective, and a link to People.

    Two people are excluded, not one: ``actor_user_id`` (whoever
    performed the admission — the member themselves at a self-serve
    door, the approving creator at a managed one) and the member the
    notification is *about*. At most doors these are the same person
    and the second exclusion does nothing. At the approval door they
    differ, and both matter — the creator who approved already knows,
    and a co-creator who joined should not be told about their own
    arrival while still being told about everybody else's.

    Everything the template needs travels on the payload, resolved at
    emit time. This does not re-query the domain graph — the member
    may have been renamed, or even removed, between the join and the
    delivery, and the notification should describe the moment it was
    written about.
    """

    event_type = "collective.membership.joined"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        payload = event.payload or {}
        space_id = (
            (event.context or {}).get("space_id") or payload.get("space_id")
        )
        if not space_id:
            return []

        recipients = collective_leaders(
            db, space_id,
            exclude_user_id=[
                uid for uid in (
                    event.actor_user_id, payload.get("member_id"),
                ) if uid
            ],
        )
        if not recipients:
            return []

        context = {
            "member_name":     payload.get("member_name") or "A new member",
            "collective_name": payload.get("collective_name") or "",
            "people_url":      payload.get("people_url") or "",
            "join_source":     payload.get("join_source") or "",
        }
        return [
            ResolvedRecipient(
                user_id=user_id,
                role_in_event="creator",
                human_reason=(
                    "Somebody joined a Collective you run on Fresh "
                    "Collective."
                ),
                template_context=context,
            )
            for user_id in recipients
        ]


@resolver_for("collective.access_request.received")
class CollectiveAccessRequestReceivedResolver:
    """The Collective's leaders hear that somebody asked to join.

    Same audience and same reasoning as the join above — community
    awareness, so :func:`collective_leaders`, and nothing financial in
    the payload. The difference is consequence rather than recipients:
    a join has happened whether or not anybody hears about it, and a
    request has not.

    The requester is excluded as the actor. They are not a member and
    so would not be a leader in any case; the exclusion is kept because
    a person who already holds a creator role in a Collective can still
    lodge a request against it, and telling them about their own is
    noise.

    The requester's own message is deliberately absent from the
    context: it is member-authored text of unbounded length bound for
    an email, and the leader reads it on the queue where they act on
    it. See ``collective_access_request_emit``.
    """

    event_type = "collective.access_request.received"

    def resolve(
        self, db: Session, event: CommunicationEvent,
    ) -> list[ResolvedRecipient]:
        payload = event.payload or {}
        space_id = (
            (event.context or {}).get("space_id") or payload.get("space_id")
        )
        if not space_id:
            return []

        recipients = collective_leaders(
            db, space_id,
            exclude_user_id=[
                uid for uid in (
                    event.actor_user_id, payload.get("requester_id"),
                ) if uid
            ],
        )
        if not recipients:
            return []

        context = {
            "requester_name":  payload.get("requester_name") or "Someone",
            "collective_name": payload.get("collective_name") or "",
            "people_url":      payload.get("people_url") or "",
        }
        return [
            ResolvedRecipient(
                user_id=user_id,
                role_in_event="creator",
                human_reason=(
                    "Somebody asked to join a Collective you run on Fresh "
                    "Collective."
                ),
                template_context=context,
            )
            for user_id in recipients
        ]
