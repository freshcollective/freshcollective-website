"""The creator's own news: somebody joined.

The gap this closes, stated plainly: on 1 January 2027 a genuine new
member joined EMBODY and the creator was told nothing — no email, no
in-platform notification. Not a regression. No creator-facing
"new member joined" notification had ever been built, on any channel.

Four independent things were blocking the event that was supposed to
carry it. ``collective.membership.joined`` was registered with
``PRIORITY_SILENT``, had no resolver, had no template, and sat on a
topic absent from ``comms_live_topics``. The registry said why: it
*"stays silent and exists for the activity record rather than for
mail"*. The design assumed a creator learns of new members through
**sales** — and for a free-to-join Collective, which EMBODY is, no sale
ever happens.

Exactly-once, structurally
--------------------------
Same discipline as ``collective_welcome_emit``, and for the same
reason: membership is created in nine places and there is no single
lifecycle function to hook. The partial unique index on
``(event_type, dedupe_key)`` means::

    member_joined:{space_id}:{user_id}

can exist at most once, ever. So duplicate webhook delivery, a
double-submitted join, and a member who leaves and rejoins all resolve
to one notification without any call site coordinating with another.

That last one is a product choice worth naming: a **returning** member
produces no second notification. Rejoining is not news of the same kind
as arriving, and the alternative — keying on the membership row — would
fire again every time a removed member was reactivated, which is the
noisiest possible reading of "new member".

What this deliberately does not cover
-------------------------------------
**Purchase-established membership.** When somebody buys access and
becomes a member in the same act, the Collective's leaders already hear
``collective.purchase.received``. Sending "new member joined" beside
"someone bought access" is the duplication the brief warns about, so
``source="purchase"`` is excluded here. The paid *Collective
membership* path is **not** excluded — it emits
``collective.membership.purchased`` to the member alone and fires no
leader notification at all, so without this the creator would hear
nothing about a paying member either.

``creator_owner`` and ``auto_role`` are excluded for the reasons
``collective_welcome_emit.EXCLUDED_SOURCES`` gives: a creator is not a
guest in their own Collective, and platform-computed membership is not
somebody choosing to join.

**A shared ``activities`` row.** The brief asked for
``ActivityType.member_joined`` *where appropriate*, and on inspection
it is not. Two reasons, either sufficient:

* The in-platform notification already exists. The comms ``in_app``
  channel writes to the ``notifications`` table, which is where every
  other comms event's in-platform entry lands. Writing an ``activities``
  row for the same arrival would give it two in-platform entries and
  two unread counts — which is the duplication ``CLAUDE.md`` forbids,
  arrived at from the other direction.
* ``activity_producers`` is a **shared, member-facing** feed: "content
  became available to members", with no recipient, visible to anybody
  who can see the thing it describes. A ``member_joined`` row there
  would announce every arrival to every member. That may well be a
  good feature — it is *not* creator awareness, and it is not a
  decision to make as a side effect of fixing a silence.

``ActivityType.member_joined`` and its category mapping already exist
and are left untouched, so a later stage that wants either reading can
produce rows without a migration.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.orm import Session

    from app.comms.models import CommunicationEvent
    from app.models.platform import Space
    from app.models.user import User

logger = logging.getLogger(__name__)

EVENT_TYPE = "collective.membership.joined"

#: Membership origins that produce no creator notification.
#:
#: ``creator_owner`` / ``auto_role`` — not a person joining; see
#: ``collective_welcome_emit.EXCLUDED_SOURCES``.
#:
#: ``purchase`` / ``ticket_purchase`` — the leaders already hear
#: ``collective.purchase.received`` for the same act. Excluding these
#: is what keeps a paid join from producing two notifications.
#:
#: The exclusion is by *source*, and one call site writes
#: ``source="purchase"`` for an act that fires no purchase notification
#: at all: paid **Collective membership**, which tells the member and
#: nobody else. Source alone cannot tell the two apart — a Pathway
#: bought inside a free Collective writes the same value — so that one
#: call site states the fact explicitly via ``announced_by_purchase``
#: rather than the set being loosened for everybody.
#: Not a person choosing to join, so never a notification and never
#: overridable.
NOT_A_JOIN_SOURCES: frozenset[str] = frozenset({
    "creator_owner", "auto_role",
})

#: A real join that some *other* notification already reports. Only
#: these respond to ``announced_by_purchase``.
ANNOUNCED_BY_PURCHASE_SOURCES: frozenset[str] = frozenset({
    "purchase", "ticket_purchase",
})

EXCLUDED_SOURCES: frozenset[str] = (
    NOT_A_JOIN_SOURCES | ANNOUNCED_BY_PURCHASE_SOURCES
)


def dedupe_key_for(space_id: str, user_id: str) -> str:
    """One notification per person per Collective, forever."""
    return f"member_joined:{space_id}:{user_id}"


def _never_breaks_the_join(fn):
    """A notification must never take down the thing it describes.

    Joining a Collective is the member's action and must succeed even
    if nothing can be written about it. The same guarantee
    ``collective_welcome_emit`` makes, for the same reason.
    """
    def _wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            logger.exception(
                "member_joined: emit failed; the membership stands and "
                "only the notification is missing",
            )
            return None
    _wrapped.__name__ = fn.__name__
    _wrapped.__wrapped__ = fn  # type: ignore[attr-defined]
    return _wrapped


def _display_name(user: "User") -> str:
    return (getattr(user, "name", None) or "A new member").strip()


@_never_breaks_the_join
def emit_member_joined(
    db: "Session",
    *,
    space: "Space",
    member: "User",
    join_source: str | None,
    actor_user_id: str | None = None,
    announced_by_purchase: bool | None = None,
) -> "CommunicationEvent | None":
    """Write the event, or decline with a reason in the log.

    Returns the event when one was written, ``None`` otherwise. The
    caller schedules routing for a non-``None`` return **after commit**
    — the event row has to be visible to the routing session, which
    opens its own.

    Called only where membership has genuinely been established. The
    boundary is the ``SpaceMembership`` row existing and active, not an
    invitation accepted, an approval granted, a checkout started, or a
    payment collected whose fulfilment is still blocked. Each of those
    has its own later moment, and this fires at that moment instead.

    ``actor_user_id`` names who performed the admission where that is
    somebody other than the member — a creator approving an access
    request, for instance. It defaults to the member, which is correct
    for every door a person walks through themselves. It is *not* the
    same thing as the member: the resolver excludes both, because the
    actor already knows (they just did it) and the member is not the
    audience for their own arrival.

    ``announced_by_purchase`` overrides the source-based exclusion.
    Left ``None`` it is derived from ``join_source``, which is right
    everywhere except paid Collective membership — that writes
    ``source="purchase"`` and yet produces no leader notification, so
    it passes ``False`` to say so. It is deliberately not a general
    ``force`` flag: it reaches only ``ANNOUNCED_BY_PURCHASE_SOURCES``,
    and ``NOT_A_JOIN_SOURCES`` stays excluded whatever is passed —
    an owner is not a guest in their own Collective on any path.
    """
    from app.comms import Source, emit as comms_emit

    _source = join_source or ""
    # Two separate refusals. The first is what the membership *is* and
    # no caller may override it; the second is only about whether
    # somebody else already said it.
    _announced = (
        _source in ANNOUNCED_BY_PURCHASE_SOURCES
        if announced_by_purchase is None
        else announced_by_purchase
    )
    if _source in NOT_A_JOIN_SOURCES or _announced:
        logger.info(
            "member_joined: skipped space=%s user=%s reason=source_%s",
            space.id, member.id, join_source,
        )
        return None

    if space.creator_id and space.creator_id == member.id:
        logger.info(
            "member_joined: skipped space=%s user=%s reason=is_owner",
            space.id, member.id,
        )
        return None

    from app.comms.recipients import collective_leaders

    # Resolved here as a cheap decline rather than left to the
    # resolver: a Collective with no reachable leader produces no
    # recipients, and writing an event nobody can receive leaves a row
    # that looks like a delivery failure.
    if not collective_leaders(db, space.id, exclude_user_id=member.id):
        logger.info(
            "member_joined: skipped space=%s user=%s reason=no_leaders",
            space.id, member.id,
        )
        return None

    from app.comms.recipients import people_url_for

    payload = {
        "space_id":        space.id,
        "collective_name": space.name or "",
        "member_name":     _display_name(member),
        "member_id":       member.id,
        "join_source":     join_source or "",
        # The People management surface — what a creator actually
        # wants from this notification: see who arrived, and act if
        # they need welcoming or checking.
        #
        # Creator Studio scopes by the Collective selected in the
        # sidebar rather than by a slug in the path
        # (``CreatorStudioSidebar.tsx:129``), so the route is
        # ``/creator-studio/people`` — verified rather than
        # constructed, because a notification whose link 404s is worse
        # than none.
        #
        # ``?collective=`` is what makes it the *right* People page.
        # Without it a creator who runs two Collectives and has the
        # other one selected lands on the wrong list and is told
        # nobody joined. The proxy syncs the active-collective cookie
        # from this parameter, the same way it already does from a
        # path slug (``proxyRouting.extractActiveSpaceSlug``). It
        # grants nothing: the cookie resolves only against the
        # caller's own Collectives, and every page behind it still
        # guards with ``_get_managed_space``.
        "people_url": people_url_for(space),
    }
    return comms_emit(
        db,
        event_type=EVENT_TYPE,
        source_type=Source.COLLECTIVE,
        source_id=space.id,
        # Whoever performed the admission — the member at a self-serve
        # door, the approving creator at a managed one. The resolver
        # excludes the actor *and* ``payload["member_id"]``, so both
        # spellings are covered whichever this is.
        actor_user_id=actor_user_id or member.id,
        subject_type="space",
        subject_id=space.id,
        context={"space_id": space.id},
        payload=payload,
        dedupe_key=dedupe_key_for(space.id, member.id),
    )


def schedule_member_joined(
    event: "CommunicationEvent | None",
    background_tasks: object | None = None,
) -> None:
    """Hand the event to routing. Call **after** ``db.commit()``.

    A no-op for ``None``, so a call site passes the emitter's result
    straight through without branching — including the ``None`` the
    emitter returns when it declines, and the ``None`` the dedupe
    index returns for a repeat.

    Mirrors ``collective_welcome_emit.schedule_welcome`` exactly,
    including why: routing opens its own session and looks the event up
    by id, so before the commit it would be handed a row no other
    session can see. The event-type string lives here rather than at
    each call site, because a typo there routes nothing and looks
    identical to "no notification was due".
    """
    if event is None:
        return
    from app.comms.rollout import schedule_routing_if_needed

    schedule_routing_if_needed(background_tasks, event, EVENT_TYPE)


__all__ = [
    "EVENT_TYPE",
    "dedupe_key_for",
    "emit_member_joined",
    "schedule_member_joined",
]
