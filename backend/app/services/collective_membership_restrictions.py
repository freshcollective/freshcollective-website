"""Community Care restrictions, asked at the checkout door and at the till.

Stage 5A.4e. A freeze or a closure is a safety restriction, and the
rule it has to express here is narrow: **nobody new is admitted while it
holds, and nobody already here loses anything because of it.**

Three places ask:

* the **door** — ``collective_membership_eligibility`` already refuses a
  new checkout on a frozen or closed Collective. Unchanged by this
  module, and the reason this one is not about preventing checkouts;
* **outstanding payment pages** — a checkout opened before the
  restriction is still live at Stripe, and a page that can still be paid
  is a page that can still admit somebody. :func:`expire_outstanding_checkouts`
  closes the ones that nothing has been paid for;
* **fulfilment** — money that arrives anyway. :func:`admission_blocked`
  is what stops it becoming access.

Four states, told apart rather than averaged
--------------------------------------------
The brief asked for these to be distinguished, and they genuinely
behave differently:

1. **Paid before the restriction.** Treated exactly as an established
   member is: the payment stands and the membership activates. A freeze
   stops posting, not belonging, and somebody whose money arrived before
   the freeze is not somebody the freeze was about. This is why
   :func:`admission_blocked` compares the **payment's own instant**
   against the restriction's start rather than asking what time it is
   now.
2. **Paid after the restriction.** The payment is recorded in full and
   the membership is withheld. No new state carries that: the agreement
   stays ``pending`` and the activation path's existing
   ``needs_attention`` channel logs it, so the reconciler finds it and
   reports it as paid-but-blocked.
3. **A delayed webhook for an earlier payment.** Indistinguishable from
   (1) *if* you look at the payment instant, and indistinguishable from
   (2) if you look at the clock. So this module never looks at the
   clock.
4. **Unreadable or uncertain.** Blocks, and says it was uncertain. The
   two mistakes are not equal: withholding access from a payment that
   should have been granted is an operator's afternoon, and granting
   access into a frozen Collective is the thing the freeze exists to
   prevent. Reversible beats irreversible.

What this module deliberately does not do
-----------------------------------------
It moves no money. Stopping charges and refunding a membership FC
cannot deliver is a financial policy, proposed separately and not
implemented here — so nothing in this file cancels a subscription,
issues a refund, or touches an established member's agreement.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.platform import Space

logger = logging.getLogger(__name__)

#: Returned by :func:`admission_blocked`. Strings rather than an enum so
#: they travel through the activation path's existing ``membership``
#: channel, which is already a string of reasons.
BLOCKED_FROZEN = "community_care_frozen"
BLOCKED_CLOSED = "community_care_closed"
BLOCKED_UNCERTAIN = "community_care_restricted_payment_time_unknown"


def restriction_started_at(space: Space) -> datetime | None:
    """When the active restriction began, or ``None`` if there is none.

    A closure is terminal and a freeze may have lapsed, so this asks the
    Community Care predicates rather than reading the columns directly —
    ``frozen_at`` with a past ``frozen_until`` is not a restriction, and
    reading the column alone would say it was.

    Where both hold, the **earlier** instant wins: a payment made before
    either of them arrived is a payment made before the Collective was
    restricted at all.
    """
    from app.community_care.shared import is_space_closed, is_space_frozen

    instants: list[datetime] = []
    if is_space_frozen(space):
        started = getattr(space, "frozen_at", None)
        # A freeze with no start recorded is still a freeze; treat it as
        # having always been in force rather than as absent.
        instants.append(started if started is not None else datetime.min)
    if is_space_closed(space):
        closed = getattr(space, "closed_at", None)
        instants.append(closed if closed is not None else datetime.min)
    return min(instants) if instants else None


def admission_blocked(
    db: Session, *, space: Space, user_id: str, paid_at: datetime | None,
) -> str | None:
    """May this payment admit this person? A reason when it may not.

    ``None`` means "go ahead" and is the answer in every ordinary case:
    no restriction, or a payment that predates one, or somebody who is
    already a member.

    **Established members are never blocked by this.** A renewal, a
    recovery and a reactivation all reach the same activation path, and
    a member who already holds a place here is not being *admitted* —
    the freeze is not about them, and taking their access for a payment
    they made correctly would be the opposite of what Community Care
    protects. ``occupies_a_place`` is the same predicate the member cap
    and the eligibility service ask, so the three cannot drift.
    """
    started = restriction_started_at(space)
    if started is None:
        return None

    from app.models.user import User
    from app.services import collective_membership_eligibility as elig

    user = db.query(User).filter(User.id == user_id).first()
    if user is not None and elig.occupies_a_place(db, user=user, space=space):
        return None

    if paid_at is None:
        logger.error(
            "collective membership: restricted admission with no payment "
            "instant space=%s user=%s — withholding access and flagging",
            space.id, user_id,
        )
        return BLOCKED_UNCERTAIN

    if paid_at < started:
        logger.info(
            "collective membership: payment at %s predates the restriction "
            "at %s space=%s user=%s — admitting as normal",
            paid_at, started, space.id, user_id,
        )
        return None

    from app.community_care.shared import is_space_closed

    return BLOCKED_CLOSED if is_space_closed(space) else BLOCKED_FROZEN


@dataclass
class ExpiryReport:
    """What :func:`expire_outstanding_checkouts` did, one line per cause."""

    #: Nothing was taken; the page is now dead.
    expired: int = 0
    #: Already paid. Left alone deliberately — see the module docstring.
    paid_already: int = 0
    #: Stripe refused, or could not be read. Left alone, and named.
    uncertain: int = 0
    #: No payment page to close.
    no_session: int = 0
    details: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "expired": self.expired,
            "paid_already": self.paid_already,
            "uncertain": self.uncertain,
            "no_session": self.no_session,
            "details": self.details,
        }


def expire_outstanding_checkouts(
    db: Session, *, space: Space, reason: str,
) -> ExpiryReport:
    """Close the payment pages that could still admit somebody.

    Called when a freeze or a closure is applied. The door is already
    shut for new checkouts; this is about the ones already open.

    **Only a Session Stripe reports ``open`` is expired.** That is the
    same discipline the discount reservations follow — a slot is freed
    only on positive knowledge, never on a clock — and for the same
    reason: a Session that reports ``complete`` has been paid for, and
    expiring it would be FC discarding a payment page after the money
    moved. An unreadable Session is treated as possibly paid and left
    alone.

    Never raises. A Community Care resolution must not fail because
    Stripe was unreachable; the rows it could not close are named in the
    report and the fulfilment guard still refuses to admit them.
    """
    report = ExpiryReport()
    rows = (
        db.query(CollectiveMembership)
        .filter(
            CollectiveMembership.space_id == space.id,
            CollectiveMembership.status
            == CollectiveMembershipStatus.pending.value,
        )
        .all()
    )
    if not rows:
        return report

    from app.services import discount_stripe_sessions as sessions

    for row in rows:
        session_id = row.stripe_checkout_session_id
        if not session_id:
            report.no_session += 1
            continue
        try:
            status = sessions.session_status(session_id)
        except Exception as exc:
            report.uncertain += 1
            report.details.append(f"{row.id}: unreadable ({type(exc).__name__})")
            logger.warning(
                "collective membership: could not read Session=%s for "
                "sub=%s during %s — left open", session_id, row.id, reason,
            )
            continue

        if status != "open":
            # ``complete`` is paid and ``expired`` is already dead.
            # Neither is ours to close.
            if status == "complete":
                report.paid_already += 1
                report.details.append(f"{row.id}: already paid")
                logger.warning(
                    "collective membership: Session=%s for sub=%s was "
                    "already paid when %s was applied — the payment stands "
                    "and admission is decided at fulfilment",
                    session_id, row.id, reason,
                )
            continue

        try:
            sessions.expire_session(session_id)
        except Exception as exc:
            report.uncertain += 1
            report.details.append(f"{row.id}: expire refused ({type(exc).__name__})")
            logger.warning(
                "collective membership: Stripe refused to expire "
                "Session=%s for sub=%s during %s", session_id, row.id, reason,
            )
            continue

        report.expired += 1
        logger.info(
            "collective membership: expired unpaid Session=%s for sub=%s "
            "because %s", session_id, row.id, reason,
        )

    logger.info(
        "collective membership: checkout expiry for space=%s (%s): %s",
        space.id, reason, report.as_dict(),
    )
    return report
