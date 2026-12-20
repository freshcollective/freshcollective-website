"""May this person buy membership of this Collective?

Paid membership does not create a new way in. It adds a fee to the ways
that already exist, so every existing restriction still has to hold —
and a card being charged must never be able to overturn one.

The rules, in the order they are asked:

1. **Billing is switched on.** Otherwise there is nothing to sell.
2. **The Collective charges for membership.** A free Collective has no
   subscription to open.
3. **Membership is deliverable at all** — the Collective is not
   auto-managed, where membership is computed from platform
   eligibility rather than bought.
4. **They do not own the place.** A creator does not buy membership of
   their own Collective, and the sweep never pauses them, so there is
   nothing here for them to hold.
5. **They are not banned.** ``membership_removal.is_banned`` — the same
   predicate pay-in-full checkout asks.
6. **Their membership row does not bar readmission.** A creator's
   removal, an admin's revocation, or a removal whose provenance was
   never recorded. Reuses ``checkout_orchestration``'s own readmission
   block, so the answer cannot drift from the one every other paid
   door gets — with one documented exception, below.
7. **They do not already pay to be here.** Not *they are not a member*
   — see below.

Being a member is not the same as paying to be one
--------------------------------------------------
This is the distinction the whole free-to-paid transition rests on.

A Collective with a hundred free members decides to charge from 1
January. Every one of those hundred is an **active member** who holds
**no agreement**, and each of them has to be able to buy one — without
leaving, without rejoining, and without losing the history they
already have. So the question asked here is whether they already hold
an agreement, never whether they are already a member.

Refusing an active member was this module's original rule, and it was
right while the only way to be a member of a paid Collective was to
have paid: the two questions had one answer. The transition is what
separates them.

What still refuses, so the relaxation does not become a hole:

* an agreement that already satisfies the requirement — ``active``,
  ``past_due`` or ``cancel_scheduled``, the same three the sweep
  accepts — because a second one would charge twice for one place;
* a ban, a creator's removal, an admin's revocation, every one of them
  unchanged;
* the Collective's own join policy, which the route asks before this
  is ever called.

A ``pending`` agreement deliberately does not refuse. It is a checkout
nobody has paid for, and the billing layer hands the member back their
own live Stripe Session rather than opening a second one — so a member
who closed the tab can pick it up where they left it.

The ``paused`` exception
------------------------
The shared readmission block refuses a ``paused`` membership row, and
for every other paid door that is correct. Here it would be a trap:
the transition sweep pauses exactly the members who did not subscribe
in time, and a paused member who then wants to pay is the single case
this stage exists to serve. Refusing them would leave the one group
the system deliberately created with no way back.

It is safe to make the exception *here* and nowhere else, because
inside a Collective this module will still be talking to, ``paused``
has only one author. ``creator_eligibility`` pauses only memberships
in Collectives with an ``auto_grant_role``, and those are refused two
rules earlier. That leaves the billing lapse and the transition sweep
— both of them this system's own doing, and both of them cured by
paying. The fulfilment side already agrees: a verified invoice calls
``collective_membership_access.reactivate_paused_membership``, which
exists for precisely this and refuses a ``removed`` row at any price.

What this deliberately does **not** do
--------------------------------------
It does not consult ``join_policy``. Paid membership is an additional
condition on joining, never a replacement for it, so an invite-only or
approval-required Collective keeps its own door and this keeps the fee.
Stage 5A.0's join gate holds the other half, and the two are composed by
the route rather than folded together here.

Nor does it treat an invitation as a waiver. An invitation grants
eligibility to join; it has never granted free access to something
priced, and inferring a comp from one would make every paid Collective
free to anyone the creator ever invited.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.platform import Space, SpaceMembership, SpaceMembershipStatus
from app.models.user import User
from app.services import collective_membership_access as access
from app.services import membership_removal
from app.spaces import membership_pricing

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Refusal:
    status_code: int
    code: str
    message: str


#: They already pay to be here. Not "already a member" — see the
#: module docstring for why those are different questions.
ALREADY_SUBSCRIBED = Refusal(
    status_code=409,
    code="already_subscribed",
    message="You already have a membership subscription here.",
)

#: A creator does not buy membership of their own Collective.
OWN_COLLECTIVE = Refusal(
    status_code=409,
    code="membership_own_collective",
    message="This is your collective — your membership of it never lapses.",
)

#: Not for sale here.
NOT_PAID = Refusal(
    status_code=409,
    code="membership_not_paid",
    message="This collective does not charge for membership.",
)

#: The feature is not switched on for this deployment.
NOT_AVAILABLE = Refusal(
    status_code=409,
    code="membership_billing_unavailable",
    message="Paid membership isn't available yet.",
)

#: Deliberately vague, and deliberately 402. A checkout error is not the
#: place to disclose a moderation decision, and the member-facing answer
#: is "not right now, speak to the creator" — the same wording and the
#: same code as checkout Rule E.
NOT_ELIGIBLE = Refusal(
    status_code=402,
    code="membership_not_available_to_you",
    message=(
        "Membership of this collective cannot be purchased right now. "
        "Please contact the collective's creator."
    ),
)

#: Membership here is computed, not sold.
AUTO_MANAGED = Refusal(
    status_code=409,
    code="membership_auto_managed",
    message="Membership of this collective is managed by Fresh Collective.",
)


#: The one readmission block this module overrides, and the only one.
#:
#: Named rather than inlined so the exception is greppable from the
#: shared helper that produces it — ``_membership_readmission_block``
#: returns ``f"status_{status}"`` for anything that is neither active
#: nor removed.
#: The Collective restricts who may join and this person does not
#: qualify. 403 rather than 402: paying is not the remedy, which is the
#: whole point of the refusal — a fee and an invitation are separate
#: conditions and neither satisfies the other.
NOT_INVITED = Refusal(
    status_code=403,
    code="membership_join_not_permitted",
    message=(
        "This collective is private. Request access from its creator — "
        "membership can be purchased once you're able to join."
    ),
)

#: Community Care has paused or closed the Collective. Nobody is
#: admitted, at any price.
COLLECTIVE_UNAVAILABLE = Refusal(
    status_code=403,
    code="membership_collective_unavailable",
    message=(
        "This collective isn't accepting new members at the moment."
    ),
)

#: The owning creator's plan caps members per Collective and it is
#: full. Selling a membership into a full Collective would take money
#: for access the plan does not permit.
COLLECTIVE_FULL = Refusal(
    status_code=409,
    code="membership_collective_full",
    message=(
        "This collective has reached its member limit. Please contact "
        "its creator."
    ),
)

PAUSED_BLOCK: str = f"status_{SpaceMembershipStatus.paused.value}"


def refusal_for(
    db: Session, *, user: User, space: Space,
) -> Refusal | None:
    """Why this person may not subscribe, or ``None`` if they may."""
    if not membership_pricing.billing_enabled():
        return NOT_AVAILABLE
    if not membership_pricing.is_paid_membership(space.pricing_type):
        return NOT_PAID
    if getattr(space, "auto_grant_role", None) is not None:
        return AUTO_MANAGED
    if space.creator_id == user.id:
        return OWN_COLLECTIVE

    if membership_removal.is_banned(db, user_id=user.id, space_id=space.id):
        logger.info(
            "membership checkout refused: banned user=%s space=%s",
            user.id, space.id,
        )
        return NOT_ELIGIBLE

    # The same readmission question every other paid door asks, asked
    # through the same helper so the two cannot answer differently —
    # except for ``paused``, which here means "the sweep did this, and
    # paying is the cure". See the module docstring.
    from app.services.checkout_orchestration import (
        _membership_readmission_block,
    )
    blocked = _membership_readmission_block(db, user=user, space=space)
    if blocked is not None and blocked != PAUSED_BLOCK:
        logger.info(
            "membership checkout refused: readmission blocked user=%s "
            "space=%s — %s", user.id, space.id, blocked,
        )
        return NOT_ELIGIBLE

    # Already paying? Then there is nothing to buy. Being a *member*
    # is not what is asked here — an active free member of a
    # Collective that has started charging is exactly who this path
    # is for.
    if access.holds_satisfying_agreement(
        db, user_id=user.id, space_id=space.id,
    ):
        return ALREADY_SUBSCRIBED

    # Every condition the free door applies to *who may join at all*.
    # Pricing says what belonging costs; this says who is allowed to
    # belong, and paying has never been a way to answer the second
    # question. See :func:`joining_eligibility_refusal`.
    not_eligible = joining_eligibility_refusal(db, user=user, space=space)
    if not_eligible is not None:
        return not_eligible

    return None


def has_joining_eligibility(db: Session, *, user: User, space: Space) -> bool:
    """May this person join this Collective at all, fee aside?

    Three ways to qualify, and an invitation is deliberately one of
    them. A private Collective admits by invitation or approval, and
    the invitation is what establishes eligibility — so requiring a
    *membership row* here would make a paid private Collective
    unjoinable: the invitee could not accept for free (the fee applies)
    and could not pay (no membership row yet). Recognising the pending
    invitation is what keeps both doors passable in the right order.

    ``SpaceInvitation`` rows are deleted on acceptance, so a row's
    existence is exactly "invited and not yet in". Matched on email
    because that is what the invitation names and what
    :func:`accept_invite` checks.

    **Reading an About page is not eligibility.** Visibility and joining
    are separate axes — a ``link``-visible Collective can be read by any
    signed-in visitor — so nothing here consults what the viewer can
    see.
    """
    if space.is_public:
        return True
    if occupies_a_place(db, user=user, space=space):
        return True
    return was_admitted_but_has_not_paid(db, user=user, space=space)


def occupies_a_place(db: Session, *, user: User, space: Space) -> bool:
    """Does this person already hold a membership place here?

    Any row that is not ``removed`` — ``active`` and ``paused`` both
    count. A removed row does not: whether *that* person may come back
    is ``may_rejoin``, already asked through
    ``_membership_readmission_block``, and answering it twice here in
    different words is how two doors start disagreeing.

    Two callers want this one question. Eligibility asks it because an
    existing member of a Collective that has started charging is
    exactly who the paid door is for. The member cap asks it because
    somebody who already has a place is not taking another, and
    ``guard_member_allowance`` says so in its own docstring: *callers
    must invoke this only for genuinely new active learners*.
    """
    row = (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.user_id == user.id,
        )
        .first()
    )
    if row is None:
        return False
    status_value = (
        row.status.value if hasattr(row.status, "value") else str(row.status)
    )
    return status_value != SpaceMembershipStatus.removed.value


def was_admitted_but_has_not_paid(
    db: Session, *, user: User, space: Space,
) -> bool:
    """Admitted by the creator, and not yet a member because of the fee.

    Two durable records, either of which is the creator saying "this
    person may belong here":

    * an **unspent ``SpaceInvitation``** for their email —
      ``accepted_at IS NULL``. Acceptance used to delete the row, which
      consumed the invitation and destroyed its record together;
      migration 192 separated those, so the row survives as history and
      the timestamp is what makes it spent.
      On a paid Collective ``accept_invite`` deliberately leaves it
      standing rather than consuming it — consuming it would delete
      the very eligibility the buyer needs at checkout.
    * an **approved and unadmitted ``SpaceAccessRequest``** —
      ``admitted_at IS NULL``. ``status`` persists after approval, which
      is what makes it durable; on a paid Collective the approval no
      longer creates the membership, so this row is the only thing
      carrying the decision until the fee is paid.

    Both are spent at admission, never at checkout. An invitation or an
    approval authorises **one** admission, so somebody who joins and
    then leaves of their own accord needs fresh eligibility rather than
    holding a standing right to return.

    Neither is a waiver. An invitation grants eligibility to join, and
    it has never granted free access to something priced — inferring a
    comp from one would make every paid Collective free to anyone the
    creator ever invited.
    """
    from app.models.platform import SpaceAccessRequest, SpaceInvitation

    invited = (
        db.query(SpaceInvitation.id)
        .filter(
            SpaceInvitation.space_id == space.id,
            func.lower(SpaceInvitation.email) == (user.email or "").lower(),
            # Spent on a previous admission. The row is kept as history;
            # it is no longer a way in.
            SpaceInvitation.accepted_at.is_(None),
        )
        .first()
    )
    if invited is not None:
        return True

    approved = (
        db.query(SpaceAccessRequest.id)
        .filter(
            SpaceAccessRequest.space_id == space.id,
            SpaceAccessRequest.user_id == user.id,
            SpaceAccessRequest.status == "approved",
            SpaceAccessRequest.admitted_at.is_(None),
        )
        .first()
    )
    return approved is not None


def consume_eligibility(
    db: Session, *, user: User, space: Space, now: datetime,
) -> list[str]:
    """Spend the invitation or approval that admitted this person.

    Called at the moment of **admission** — a membership exists — and
    never when a checkout opens or a payment begins. A person who
    abandons a checkout keeps their eligibility and can come back to
    it; a person who is admitted has used it.

    Returns what was consumed, for the caller's log. Safe to call when
    there is nothing to spend, and safe to call twice: a row already
    carrying its timestamp is left exactly as it was, so a replayed
    webhook cannot rewrite the history of when somebody joined.

    Both records are marked, not just the one that happened to be used.
    Somebody holding an invitation *and* an approval has been admitted
    once, and leaving the other standing would be leaving the lifetime
    pass this exists to remove.

    The rows survive. ``accepted_at`` and ``admitted_at`` are what make
    them spent, so the Collective keeps its record of who was invited,
    who was approved and when each was acted on.
    """
    from app.models.platform import SpaceAccessRequest, SpaceInvitation

    spent: list[str] = []

    invitations = (
        db.query(SpaceInvitation)
        .filter(
            SpaceInvitation.space_id == space.id,
            func.lower(SpaceInvitation.email) == (user.email or "").lower(),
            SpaceInvitation.accepted_at.is_(None),
        )
        .all()
    )
    for invitation in invitations:
        invitation.accepted_at = now
        spent.append(f"invitation:{invitation.id}")

    requests = (
        db.query(SpaceAccessRequest)
        .filter(
            SpaceAccessRequest.space_id == space.id,
            SpaceAccessRequest.user_id == user.id,
            SpaceAccessRequest.status == "approved",
            SpaceAccessRequest.admitted_at.is_(None),
        )
        .all()
    )
    for request in requests:
        request.admitted_at = now
        spent.append(f"access_request:{request.id}")

    if spent:
        db.flush()
        logger.info(
            "eligibility consumed on admission user=%s space=%s %s",
            user.id, space.id, ", ".join(spent),
        )
    return spent


def joining_eligibility_refusal(
    db: Session, *, user: User, space: Space,
) -> Refusal | None:
    """The free door's admission rules, asked on the paid door too.

    The gap this closes: ``join_space`` refuses a private Collective, a
    frozen one and a full one, and the membership checkout refused none
    of the three. A signed-in stranger who could reach the About page of
    a ``link``-visible paid Collective could buy their way in, and
    nothing rechecked it at fulfilment. Production testing on
    15 December surfaced it as a contradiction on the page — an
    "Invitation required" label beside a working purchase button.

    Deliberately **not** folded into ``join_policy``: that column says
    whether membership comes with a purchase, which is a different
    question and must keep its own answer.
    """
    from app.community_care.shared import is_space_closed, is_space_frozen
    from app.creator.plan_guards import guard_member_allowance

    if is_space_closed(space) or is_space_frozen(space):
        return COLLECTIVE_UNAVAILABLE

    if not has_joining_eligibility(db, user=user, space=space):
        logger.info(
            "membership checkout refused: no joining eligibility user=%s "
            "space=%s", user.id, space.id,
        )
        return NOT_INVITED

    # The owning creator's plan cap — and **only** for somebody who
    # would be taking a new place. ``guard_member_allowance`` states the
    # contract in its own docstring: *callers must invoke this only for
    # genuinely new active learners, so an existing member is never
    # locked out of their own Collective.* Calling it unconditionally
    # would do exactly that — an active free member of a Collective that
    # has reached its cap and then started charging could not pay to
    # stay, which is the opposite of what a cap is for.
    #
    # ``count_space_members`` counts active learners, so a paused member
    # is not currently occupying a counted place; they are still not
    # capped here, because resuming a paused membership has never been
    # capped elsewhere either and this is not the place to introduce a
    # new policy.
    if not occupies_a_place(db, user=user, space=space):
        try:
            guard_member_allowance(space, db)
        except HTTPException:
            logger.info(
                "membership checkout refused: collective full user=%s "
                "space=%s", user.id, space.id,
            )
            return COLLECTIVE_FULL

    return None
