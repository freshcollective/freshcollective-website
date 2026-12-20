"""The one place an invitation to a Collective is created.

Three endpoints issued ``SpaceInvitation`` rows independently —
``create_invitation``, ``add_or_invite_member`` and
``invite_managed_member`` — each with its own copy of the
"already a member?" and "already invited?" checks. They had drifted,
and they shared a defect (see ``live_invitation_for``). This module is
the shared implementation they now call, so a rule lives once.

It also owns :data:`IS_LIVE` — the answer to "is this invitation
still outstanding?" — because the same drift happened to the *reading*
side: migration 192 made an accepted invitation survive as history,
and every list, count and lookup still matched on ``space_id`` alone.
A member who joined and then left reappeared under Pending invites,
with working Cancel and Copy link actions.

It deliberately does **not** create memberships. An invitation is an
offer to join one specific Collective; admission happens when the
person accepts it, in ``accept_invite``, which is where the member
allowance, rejoining rules, payment requirement and the welcome all
belong. Having an account on Fresh Collective is not, by itself,
grounds for membership of anybody's Collective.
"""

from __future__ import annotations

from uuid import uuid4

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.platform import (
    Space,
    SpaceInvitation,
    SpaceMembership,
    SpaceMembershipStatus,
)
from app.models.user import User


#: An invitation that has not been spent.
#:
#: Acceptance stamps ``accepted_at`` instead of deleting the row, so
#: "exists" and "outstanding" stopped being the same question in
#: migration 192. Every surface that means *outstanding* — the Pending
#: invites list and its count, the member's own
#: ``has_pending_invite``, the admin worklist, the CSV export, the
#: duplicate checks, and the Send and Cancel endpoints — filters on
#: this. Surfaces that genuinely mean *ever existed*, such as
#: ``pathway_commerce``'s deletion guard, deliberately do not.
#:
#: Matches the partial unique index 192 created,
#: ``uq_space_invitations_live_email WHERE accepted_at IS NULL``.
IS_LIVE = SpaceInvitation.accepted_at.is_(None)


def live_invitation_for(
    db: Session, *, space_id: str, email: str,
) -> SpaceInvitation | None:
    """An outstanding invitation for this email, or ``None``.

    "Live" means not yet spent. Migration 192 made an accepted
    invitation survive as history rather than being deleted on
    acceptance, and the duplicate checks that predate it match on
    ``(space_id, email)`` alone — so once somebody accepted an
    invitation, every later attempt to invite that address to the same
    Collective was refused as "already pending" by a row that had
    already been used and could never be used again.

    Nobody hit it while invitations were only ever issued to people
    without accounts, because such a person rarely needs a second one.
    It becomes reachable the moment every invitation goes through this
    door, including re-inviting somebody who joined, left and is being
    invited back.

    The filter matches the partial unique index 192 created
    (``uq_space_invitations_live_email WHERE accepted_at IS NULL``):
    at most one live invitation per (Collective, email), with spent
    ones kept and ignored.
    """
    return (
        db.query(SpaceInvitation)
        .filter(
            SpaceInvitation.space_id == space_id,
            func.lower(SpaceInvitation.email) == email.strip().lower(),
            IS_LIVE,
        )
        .first()
    )


def membership_for_email(
    db: Session, *, space_id: str, email: str,
) -> SpaceMembership | None:
    """Any membership row for this email — active, paused or removed.

    Any row, not only an active one, because the callers need to tell
    "already a member" from "was removed and blocked from rejoining",
    and both are answered from this row.
    """
    return (
        db.query(SpaceMembership)
        .join(User, User.id == SpaceMembership.user_id)
        .filter(
            SpaceMembership.space_id == space_id,
            func.lower(User.email) == email.strip().lower(),
        )
        .first()
    )


def is_active(membership: SpaceMembership | None) -> bool:
    if membership is None:
        return False
    status = (
        membership.status.value
        if hasattr(membership.status, "value")
        else str(membership.status)
    )
    return status == SpaceMembershipStatus.active.value


def create_draft_invitation(
    db: Session,
    *,
    space: Space,
    email: str,
    name: str | None,
    role,
    note: str | None = None,
    invited_by_id: str,
    payment_option_id: str | None = None,
    payment_status: str = "unpaid",
) -> SpaceInvitation:
    """Write a draft invitation. No email is sent.

    ``sent_at`` stays ``None`` so the row is a draft: the creator
    reviews it under Pending invites and sends it deliberately through
    ``POST /invitations/{id}/send``. That two-step shape is the
    existing workflow and is preserved exactly — this does not send,
    schedule or notify anything.

    ``payment_option_id`` and ``payment_status`` carry the
    off-platform payment arrangement a creator recorded for this
    person. They travel on the invitation and are untouched here.
    """
    invitation = SpaceInvitation(
        id=str(uuid4()),
        space_id=space.id,
        email=email.strip().lower(),
        name=name,
        role=role,
        note=note,
        invited_by_id=invited_by_id,
        token=str(uuid4()),
        payment_option_id=payment_option_id,
        payment_status=payment_status,
    )
    db.add(invitation)
    return invitation
