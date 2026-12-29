"""Does belonging to this Collective have to be paid for?

Why this module exists
----------------------
``Space.pricing_type`` advertises a membership price.
``Space.join_policy`` decides whether the free Join button works. They
are independent columns, and ``POST /api/spaces/{slug}/join`` has only
ever read the second — so a Collective set to ``paid_monthly`` with the
default ``join_policy = 'open'`` advertises A$29/month and then admits
people for nothing. The model comment says as much: the pricing columns
are "display/config only; payment processing is separate."

Stage 5A closes that. This module is the question itself, kept in one
place and pure, so the join door, the About page and the eventual
checkout cannot hold different opinions about whether a Collective is
paid.

Pricing and joining stay distinct
---------------------------------
Deliberately **not** done here: rewriting ``join_policy``. The two
answer different questions — *what does it cost* and *who may ask* — and
a Collective may legitimately require both a fee and an invitation.
``paid_membership_required`` is therefore an additional condition on
joining, never a replacement for the policy, and never written to the
database. See ``join_policy`` for the other half.

One pair of them cannot both hold, though, and that is checked at the
boundary rather than here: a paid ``pricing_type`` on a
``purchase_required`` Collective names a fee with no door to pay it
through. :func:`membership_fee_is_unsellable` is the question and
``creator.routes._refuse_unsellable_membership_price`` is the refusal.
The columns stay independent; only that one combination is refused, and
only where both are written.

Which of the two a creator picks is now a single choice — Creator
Studio's Pricing tab offers the arrangements rather than the columns,
so the contradictory pair is unreachable from the form as well as
refused by the API. See ``frontend/src/lib/membershipArrangement.ts``.

Why the fee no longer depends on the billing flag
-------------------------------------------------
It used to. :func:`free_join_blocked_by_payment` was *paid pricing*
**and** ``paid_collective_membership_enabled``, so one flag governed
both this refusal and the checkout — the gate could never be live
without a way to pay, and with the flag off every Collective joined
exactly as it had before.

That was right while nothing was paid yet. It is wrong the moment a
Collective is genuinely configured as paid, because switching the flag
off then removes **the fee, not the door**: the checkout goes away by
the same flag, and what is left is a paid Collective admitting people
for nothing, through every admission route at once. A rollback is
precisely when that would happen, and precisely when nobody is
watching for it.

So the question splits in two, and this module answers both:

* :func:`free_join_blocked_by_payment` — *is a fee owed?* The
  Collective's own pricing, and nothing else. No deployment switch
  makes an owed fee stop being owed.
* :func:`membership_payment_unavailable` — *can it be paid right
  now?* Which is where the flag belongs, and the only thing it
  decides.

Turning billing off therefore makes a paid Collective temporarily
**unjoinable by anyone who owes the fee** — recoverable, honest and
visible — rather than temporarily free. Free Collectives are
unaffected either way, and so is every agreement that already exists:
nothing that services one reads this flag at all.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import Final

from app.core.config import settings

#: Pricing types that mean "membership costs money, on an ongoing or
#: one-off basis". ``invite_only`` is absent on purpose: it restricts who
#: may join, not what joining costs, and the invitation flow already
#: enforces it. ``coming_soon`` is absent too — it is retired, and it
#: never meant a price was collectable.
PAID_MEMBERSHIP_PRICING_TYPES: Final[frozenset[str]] = frozenset({
    "paid_monthly",
    "paid_annual",
    "paid_one_time",
})

#: Returned to the client when free joining is refused because
#: membership is paid. A stable string the UI can branch on without
#: parsing prose, matching ``join_policy.REASON_PURCHASE_REQUIRED``'s
#: convention.
REASON_MEMBERSHIP_PAYMENT_REQUIRED: Final = "join_membership_payment_required"

#: Returned when a fee is owed and this deployment cannot collect it.
#: A *different* code from the one above on purpose: the first means
#: "pay, and you are in", and a client may reasonably route to checkout
#: on it. This one means there is no checkout to route to, and the only
#: honest instruction is to come back later.
REASON_MEMBERSHIP_PAYMENT_UNAVAILABLE: Final = "membership_payment_unavailable"


def is_paid_membership(pricing_type: object) -> bool:
    """Does this pricing type mean membership has to be paid for?

    Takes the raw stored value, so a legacy or unexpected string answers
    ``False`` rather than raising — this is read on a public page, and a
    surprise value should not break it.
    """
    return isinstance(pricing_type, str) and (
        pricing_type.strip() in PAID_MEMBERSHIP_PRICING_TYPES
    )


def transition_supported(pricing_type: object) -> bool:
    """Can a member of this Collective hold an agreement that satisfies
    a transition date?

    True for every arrangement a member can actually buy.

    It was narrower in 5A.3a: ``paid_one_time`` was excluded, because
    joining cost money but no checkout existed to pay it, so a
    transition date would have paused everybody with nothing they
    could buy to stop it — the same fault as a date on a free
    Collective. 5A.3c built that checkout, which is the condition the
    exclusion was waiting on, so it is lifted here and in no other
    place: the settings route and the transition sweep both ask this
    one predicate.

    Free and ``invite_only`` remain outside. Neither charges for
    membership, so neither has anything for a date to require.
    """
    return isinstance(pricing_type, str) and pricing_type.strip() in {
        "paid_monthly", "paid_annual", "paid_one_time",
    }


def billing_enabled() -> bool:
    """Is paid Collective membership switched on for this deployment?

    Read through a function rather than inlined at each call site so
    tests can monkeypatch one place, and so the flag's name appears once.
    """
    return bool(settings.paid_collective_membership_enabled)


def free_join_blocked_by_payment(pricing_type: object) -> bool:
    """Is a membership fee owed here, so that free joining is refused?

    The Collective's own pricing, and nothing else.

    This used to read ``is_paid_membership(...) and billing_enabled()``,
    on the reasoning that answering True with no checkout in existence
    would make a paid Collective unjoinable by any route — worse, then,
    than the gap it closed. That reasoning held only while no
    Collective was really paid.

    Once one is, the conjunction inverts the safety: turning the flag
    off takes the fee away rather than the door, through all four
    admission routes simultaneously, while the checkout disappears by
    the same switch. Unjoinable is the *recoverable* failure; free is
    not. So the flag no longer appears here — see
    :func:`membership_payment_unavailable`, which is where it went, and
    the module docstring for the whole argument.
    """
    return is_paid_membership(pricing_type)


def membership_payment_unavailable(pricing_type: object) -> bool:
    """A fee is owed here and there is no way to pay it right now.

    True when the Collective charges for membership and billing is
    switched off for this deployment. The person is not being refused
    for anything they did: the platform cannot take their money, so it
    will not take their place either.

    Every admission door asks this *after*
    :func:`free_join_blocked_by_payment` and refuses differently on it —
    "choose a membership" is the wrong thing to say when there is no
    membership to choose. What it must never do is admit them.
    """
    return is_paid_membership(pricing_type) and not billing_enabled()


def payment_unavailable_detail() -> dict[str, str]:
    """The refusal body every admission door shares.

    One wording, in one place, because four doors saying four things
    about the same outage is how they drift. Deliberately mentions no
    single door — it is raised by direct joining, invitation
    acceptance and the private joining surface alike, so it has to be
    true at all of them.

    Says the three things the person needs: no money moved, nothing
    they hold was spent, and this is temporary.
    """
    return {
        "code": REASON_MEMBERSHIP_PAYMENT_UNAVAILABLE,
        "message": (
            "Membership of this collective is paid, and membership "
            "payments are temporarily unavailable. Nothing has been "
            "charged, and any invitation or access request you hold is "
            "still valid. Please try again shortly."
        ),
    }


def membership_fee_is_unsellable(
    pricing_type: object, stored_join_policy: object,
) -> bool:
    """Would a paid membership price here be impossible to pay?

    True for the one combination these two columns can make that no
    member can satisfy: a paid ``pricing_type`` on a Collective whose
    ``join_policy`` is ``purchase_required``.

    ``POST /api/spaces/{slug}/membership/checkout`` refuses a
    purchase-required Collective outright — the policy is asked first,
    because a paid door must never be a way around an invitation — so
    the advertised fee has no checkout to reach. The free door is shut
    by that same policy. What is left is a price the About page shows
    and nobody can pay, which was saveable from Creator Studio with no
    warning.

    Not a judgement about which setting is right. Both are legitimate
    arrangements on their own; they simply cannot both be in force, and
    the one endpoint that writes them is where that has to be said.
    See ``creator.routes._refuse_unsellable_membership_price``.

    Deliberately independent of :func:`billing_enabled`. The pair is
    incoherent whether or not this deployment can take money, and a
    creator should not be able to store it today and discover it the
    day the flag turns on.
    """
    from app.spaces import join_policy

    return (
        is_paid_membership(pricing_type)
        and not join_policy.allows_free_join(stored_join_policy)
    )


# ---------------------------------------------------------------------------
# The transition date
# ---------------------------------------------------------------------------
#
# ``Space.paid_membership_effective_at`` is the moment belonging here
# starts having to be paid for. A creator chooses a *day*; the sweep
# needs an *instant*; the two are connected by the Collective's own
# timezone, exactly as a discount code's expiry is
# (``discount_pricing.resolve_expiry_instant``, whose shape these
# mirror deliberately).
#
# The difference from an expiry is which end of the day is meant. An
# expiry runs to the end of the chosen day — a code picked for the 31st
# works all of the 31st. A transition *begins* on the chosen day: "from
# 1 January, membership costs A$29" means members have through the 31st
# of December and the new rule holds the moment the 1st starts. So this
# resolves to the START of the local day where the expiry resolves to
# the start of the following one.


def transition_instant(
    effective_on: date | None, timezone_name: str | None,
) -> datetime | None:
    """The UTC instant a transition chosen for ``effective_on`` begins.

    Midnight at the start of that local day, returned UTC-naive to
    match the ``DateTime(timezone=False)`` storage convention.

    Melbourne, 1 Jan 2027 (AEDT, UTC+11):
        → 1 Jan 2027 00:00 +11:00
        → 2026-12-31 13:00 UTC

    So existing members have through the whole of 31 December where
    they live, and the requirement holds the moment the 1st begins
    there — not when the 1st begins in UTC, thirteen hours later.
    """
    if effective_on is None:
        return None
    from app.services.discount_pricing import collective_timezone

    tz = collective_timezone(timezone_name)
    start_of_day_local = datetime.combine(effective_on, time.min, tzinfo=tz)
    return start_of_day_local.astimezone(UTC).replace(tzinfo=None)


def transition_date_in_timezone(
    effective_at: datetime | None, timezone_name: str | None,
) -> date | None:
    """The calendar day a stored transition instant represents.

    The inverse of :func:`transition_instant`, so a creator is shown
    back the date they chose rather than whatever the instant looks
    like in the reader's timezone. Exact rather than approximate: the
    stored instant *is* the start of the chosen local day, so reading
    it back in that timezone lands on the day itself whatever the
    offset — no stepping back a microsecond, which an expiry needs and
    this does not.
    """
    if effective_at is None:
        return None
    from app.services.discount_pricing import collective_timezone

    tz = collective_timezone(timezone_name)
    return effective_at.replace(tzinfo=UTC).astimezone(tz).date()
