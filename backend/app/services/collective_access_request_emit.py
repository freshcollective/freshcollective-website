"""Stage 1 §2 — a leader hears that somebody asked to join.

The gap
-------
A private Collective's whole joining journey runs through an access
request, and nothing told anybody one had arrived. The request lands in
the "Access requests" section of Creator Studio → People and waits
there to be noticed. Somebody who asks to join a private Collective is
blocked until a leader acts, and no part of the system asked a leader
to act.

This is the same silence as the missing join notification and a
different consequence: a join that nobody hears about has at least
happened, and a request that nobody hears about has not.

Exactly-once, but not forever
-----------------------------
Unlike ``collective.membership.joined``, the dedupe key is **not**
``(Collective, person)`` for all time. A declined request may
legitimately be made again — and after an approval has been spent on an
admission the person has since left, asking again is how they come
back. Both are new requests and both deserve an answer, so the key
carries the request's ``created_at``, which the re-request path resets
for exactly this reason (it is also what Creator Studio sorts the queue
by).

A *pending* request asked about twice is a different matter: the
endpoint returns ``already_pending`` without touching the row, so a
repeat press cannot reach the emitter at all, and the unchanged
``created_at`` would refuse it if it did.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from datetime import datetime

    from sqlalchemy.orm import Session

    from app.comms.models import CommunicationEvent
    from app.models.platform import Space
    from app.models.user import User

logger = logging.getLogger(__name__)

EVENT_TYPE = "collective.access_request.received"


def dedupe_key_for(space_id: str, user_id: str, requested_at: "datetime") -> str:
    """One notification per *request*, not per person.

    ``requested_at`` is the request row's ``created_at``, which the
    re-request path rewrites — see the module docstring. Second
    resolution would collapse a decline and an immediate re-request
    into one notification, so the key keeps microseconds.
    """
    return f"access_request:{space_id}:{user_id}:{requested_at.isoformat()}"


def _never_breaks_the_request(fn):
    """A notification must never take down the thing it describes.

    Asking to join is the member's action and must succeed even if
    nothing can be written about it. Losing the request would be far
    worse than losing the notification: the person would believe they
    had asked.
    """
    def _wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            logger.exception(
                "access_request: emit failed; the request stands and only "
                "the notification is missing",
            )
            return None
    _wrapped.__name__ = fn.__name__
    _wrapped.__wrapped__ = fn  # type: ignore[attr-defined]
    return _wrapped


def _display_name(user: "User") -> str:
    return (getattr(user, "name", None) or "Someone").strip()


@_never_breaks_the_request
def emit_access_request_received(
    db: "Session",
    *,
    space: "Space",
    requester: "User",
    requested_at: "datetime",
    message: str | None = None,
) -> "CommunicationEvent | None":
    """Write the event, or decline with a reason in the log.

    The caller schedules routing for a non-``None`` return **after
    commit** — the event row has to be visible to the routing session,
    which opens its own.

    ``message`` is the requester's own words where they left any. It
    travels on the payload but is deliberately **not** rendered into
    the notification: it is member-authored text of unbounded length
    going to an email, and the leader reads it on the queue where they
    are about to act on it anyway. Carried so a later stage can include
    it without a migration.
    """
    from app.comms import Source, emit as comms_emit
    from app.comms.recipients import collective_leaders

    if space.creator_id and space.creator_id == requester.id:
        logger.info(
            "access_request: skipped space=%s user=%s reason=is_owner",
            space.id, requester.id,
        )
        return None

    # Resolved here as a cheap decline rather than left to the resolver,
    # for the reason ``collective_member_joined_emit`` gives: an event
    # with no possible recipient leaves a row that looks exactly like a
    # delivery failure.
    if not collective_leaders(db, space.id, exclude_user_id=requester.id):
        logger.info(
            "access_request: skipped space=%s user=%s reason=no_leaders",
            space.id, requester.id,
        )
        return None

    from app.comms.recipients import people_url_for

    payload = {
        "space_id":          space.id,
        "collective_name":   space.name or "",
        "requester_name":    _display_name(requester),
        "requester_id":      requester.id,
        "requester_message": (message or "").strip(),
        # The same surface as the join notification, and for the same
        # reason: the "Access requests" section lives on Creator Studio
        # → People (``PeopleClient.tsx:3612``), which is also where the
        # approve and decline controls are. Verified rather than
        # constructed — and carrying the Collective, so a creator who
        # runs several lands on the queue this request is actually in.
        "people_url": people_url_for(space),
    }
    return comms_emit(
        db,
        event_type=EVENT_TYPE,
        source_type=Source.COLLECTIVE,
        source_id=space.id,
        # The person asking is the actor; the resolver excludes them
        # and fans out to the Collective's leaders.
        actor_user_id=requester.id,
        subject_type="space",
        subject_id=space.id,
        context={"space_id": space.id},
        payload=payload,
        dedupe_key=dedupe_key_for(space.id, requester.id, requested_at),
    )


def schedule_access_request(
    event: "CommunicationEvent | None",
    background_tasks: object | None = None,
) -> None:
    """Hand the event to routing. Call **after** ``db.commit()``.

    A no-op for ``None``, so a call site passes the emitter's result
    straight through without branching. Same contract and same reason
    as ``collective_member_joined_emit.schedule_member_joined``.
    """
    if event is None:
        return
    from app.comms.rollout import schedule_routing_if_needed

    schedule_routing_if_needed(background_tasks, event, EVENT_TYPE)


__all__ = [
    "EVENT_TYPE",
    "dedupe_key_for",
    "emit_access_request_received",
    "schedule_access_request",
]
