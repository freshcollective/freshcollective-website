"""One question, one control: how does membership of this Collective work?

The conflict
------------
``Space.pricing_type`` and ``Space.join_policy`` are two columns that
each answered half of that question, written independently by one
endpoint with no cross-validation, and exposed on two different tabs of
Creator Studio — "Pricing" and "Access & Visibility → How people join".
Both read as *is joining free or paid*, so a creator could answer twice.

Tom's Test Collective held the mild version: free to join **and**
A$5.99/month. That is confusing but inert — the free door and the
advertised price are both honest about themselves, and
``free_join_blocked_by_payment`` closes the door the moment billing goes
live.

The severe version was saveable too, and nobody had named it:
``purchase_required`` **and** a paid ``pricing_type``.
``POST /api/spaces/{slug}/membership/checkout`` refuses a
purchase-required Collective outright — the policy is asked first,
because a paid door must never be a way around an invitation — so the
fee has no checkout to reach, while the policy keeps the free door shut.
A creator could store a membership price that no member could ever pay,
with no warning anywhere.

What this file pins
-------------------
The pair is now refused where it is written, and only there. Both
settings keep every behaviour they had alone: ``purchase_required``
still closes the free door and still sells nominated Payment Options as
admission; paid pricing still gates free joining behind the billing
flag. Neither column was collapsed into the other and no migration ran
— the correction is that one choice now writes both.

The escape hatch matters as much as the refusal. A Collective already
storing the pair (it was saveable before this guard existed) must still
be able to save its other settings, and must be able to save its way
out. So the rule is *adopt* versus *keep*, exactly as
``_refuse_retired_pricing_change`` draws it.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_collective_membership_arrangement.py
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from app.creator.routes import (
    UNSELLABLE_MEMBERSHIP_PRICE_CODE, update_space,
)
from app.creator.schemas import SpaceUpdateRequest
from app.models.platform import (
    SpaceMembership, SpaceMembershipStatus, SpaceRole,
)
from app.spaces import join_policy
from app.spaces import membership_pricing as mp

PAID = ("paid_monthly", "paid_annual", "paid_one_time")
#: Pricing types that name no collectable membership fee.
UNPRICED = ("free", "invite_only", "coming_soon")


@pytest.fixture
def owner(make_user):
    """An admin, so ``guard_paid_offers_enabled`` is not what is being
    tested here. ``is_platform_owner`` exempts the account from plan
    guards, which keeps these tests about the arrangement rather than
    about which plan may choose it."""
    return make_user(role="admin")


@pytest.fixture
def collective(make_space, owner):
    return make_space(creator=owner, is_public=True)


def _save(db, space, owner, **fields):
    """One PATCH, the way the settings form sends it."""
    return update_space(
        slug=space.slug, body=SpaceUpdateRequest(**fields),
        db=db, current_user=owner,
    )


def _refusal(exc_info):
    detail = exc_info.value.detail
    return detail if isinstance(detail, dict) else {"message": detail}


def _add_member(db, space, user):
    row = SpaceMembership(
        id=str(uuid.uuid4()), user_id=user.id, space_id=space.id,
        role=SpaceRole.learner, status=SpaceMembershipStatus.active,
        source="joined",
    )
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------------------
# The predicate
# ---------------------------------------------------------------------------


class TestTheUnsellablePairPredicate:
    @pytest.mark.parametrize("pricing", PAID)
    def test_a_fee_behind_a_closed_door_is_unsellable(self, pricing):
        assert mp.membership_fee_is_unsellable(pricing, "purchase_required")

    @pytest.mark.parametrize("pricing", PAID)
    def test_a_fee_with_the_free_door_open_is_fine(self, pricing):
        """The mild combination — Tom's. Confusing to read, but the join
        gate and the checkout both work, so it is not this guard's
        business."""
        assert not mp.membership_fee_is_unsellable(pricing, "open")

    @pytest.mark.parametrize("pricing", UNPRICED)
    def test_purchase_required_without_a_fee_is_the_point_of_it(self, pricing):
        """Membership arrives attached to a Payment Option purchase.
        Nothing is wrong with that — it is the second admission model,
        and it is the only one that can express a term with instalments
        and a session allowance."""
        assert not mp.membership_fee_is_unsellable(pricing, "purchase_required")

    @pytest.mark.parametrize("stored", [None, "", "nonsense", 7])
    def test_an_unreadable_policy_reads_as_open(self, stored):
        """Same direction as ``join_policy.resolve``: a bad byte must not
        invent a refusal. ``allows_free_join`` answers True, so no pair
        built on it is unsellable."""
        assert not mp.membership_fee_is_unsellable("paid_monthly", stored)

    def test_it_does_not_consult_the_billing_flag(self, monkeypatch):
        """The pair is incoherent whether or not this deployment can take
        money. Gating the judgement on the flag would let a creator store
        it today and discover it the day the flag turns on."""
        for flag in (False, True):
            monkeypatch.setattr(mp, "billing_enabled", lambda f=flag: f)
            assert mp.membership_fee_is_unsellable(
                "paid_monthly", "purchase_required",
            )


# ---------------------------------------------------------------------------
# The refusal, at the one place both columns are written
# ---------------------------------------------------------------------------


class TestAdoptingThePairIsRefused:
    @pytest.mark.parametrize("pricing", PAID)
    def test_both_halves_sent_together(self, db, collective, owner, pricing):
        with pytest.raises(HTTPException) as e:
            _save(db, collective, owner,
                  pricing_type=pricing, pricing_amount_cents=599,
                  join_policy="purchase_required")
        assert e.value.status_code == 400
        assert _refusal(e)["code"] == UNSELLABLE_MEMBERSHIP_PRICE_CODE

    @pytest.mark.parametrize("pricing", PAID)
    def test_a_price_added_to_a_purchase_required_collective(
        self, db, collective, owner, pricing,
    ):
        """Half-changes are the reason the guard reads the *resulting*
        pair rather than the incoming fields."""
        collective.join_policy = "purchase_required"
        db.flush()
        with pytest.raises(HTTPException) as e:
            _save(db, collective, owner,
                  pricing_type=pricing, pricing_amount_cents=599)
        assert _refusal(e)["code"] == UNSELLABLE_MEMBERSHIP_PRICE_CODE

    @pytest.mark.parametrize("pricing", PAID)
    def test_the_door_closed_on_a_collective_that_already_charges(
        self, db, collective, owner, pricing,
    ):
        """The other half-change, and the more dangerous one: it takes a
        working paid Collective and makes its fee unpayable."""
        collective.pricing_type = pricing
        collective.pricing_amount_cents = 599
        db.flush()
        with pytest.raises(HTTPException) as e:
            _save(db, collective, owner, join_policy="purchase_required")
        assert _refusal(e)["code"] == UNSELLABLE_MEMBERSHIP_PRICE_CODE

    def test_the_refusal_says_what_to_do(self, db, collective, owner):
        """A creator reading this has to know it is a choice between two
        arrangements, not a validation riddle."""
        collective.join_policy = "purchase_required"
        db.flush()
        with pytest.raises(HTTPException) as e:
            _save(db, collective, owner, pricing_type="paid_monthly")
        assert "Choose one arrangement" in _refusal(e)["message"]

    def test_it_refuses_before_committing_anything(
        self, db, collective, owner, monkeypatch,
    ):
        """The guard runs inside the handler, before its one ``commit``.

        Asserted by watching for the commit rather than by reading the
        row back: the handler mutates the mapped object in the session
        before the guard is reached, so the object is not the witness —
        the transaction boundary is. Nothing reaches the database
        because the request's transaction is discarded, which is what
        makes the mutation harmless.
        """
        collective.join_policy = "purchase_required"
        db.flush()
        committed: list[bool] = []
        monkeypatch.setattr(
            db, "commit", lambda: committed.append(True), raising=False,
        )
        with pytest.raises(HTTPException) as e:
            _save(db, collective, owner,
                  pricing_type="paid_monthly", pricing_amount_cents=599,
                  tagline="A tagline that must not survive")
        assert _refusal(e)["code"] == UNSELLABLE_MEMBERSHIP_PRICE_CODE
        assert committed == [], "the refusal came after a commit"

    def test_it_is_refused_before_a_transition_date_is_demanded(
        self, db, collective, owner, make_user,
    ):
        """Ordering, and it is the reason the guard sits where it does.

        A paid Collective with members must name the day they subscribe
        by. Asked first, that rule would answer a creator choosing an
        incoherent pair with "choose the date your members must subscribe
        by" — for an arrangement that can hold no subscription at all.
        """
        _add_member(db, collective, make_user())
        collective.join_policy = "purchase_required"
        db.flush()
        with pytest.raises(HTTPException) as e:
            _save(db, collective, owner,
                  pricing_type="paid_monthly", pricing_amount_cents=599)
        assert _refusal(e)["code"] == UNSELLABLE_MEMBERSHIP_PRICE_CODE


# ---------------------------------------------------------------------------
# Both arrangements still save, alone
# ---------------------------------------------------------------------------


class TestEachArrangementStillSaves:
    @pytest.mark.parametrize("pricing", PAID)
    def test_a_paid_membership_with_the_free_door(
        self, db, collective, owner, pricing,
    ):
        _save(db, collective, owner, pricing_type=pricing,
              pricing_amount_cents=599, join_policy="open")
        db.refresh(collective)
        assert collective.pricing_type == pricing
        assert collective.pricing_amount_cents == 599
        assert collective.join_policy == "open"

    def test_membership_that_comes_with_a_purchase(
        self, db, collective, owner,
    ):
        """The second admission model, saved the way the Pricing tab now
        sends it: the Payment Option carries the price, so membership
        itself carries none."""
        _save(db, collective, owner, pricing_type="free",
              join_policy="purchase_required")
        db.refresh(collective)
        assert collective.pricing_type == "free"
        assert collective.join_policy == "purchase_required"
        assert not join_policy.allows_free_join(collective.join_policy)

    @pytest.mark.parametrize("pricing", UNPRICED)
    def test_an_unpriced_type_beside_a_closed_door(
        self, db, collective, owner, pricing,
    ):
        collective.pricing_type = pricing   # ``coming_soon`` may be kept
        db.flush()
        _save(db, collective, owner, pricing_type=pricing,
              join_policy="purchase_required")
        db.refresh(collective)
        assert collective.join_policy == "purchase_required"

    def test_the_free_default_is_untouched(self, db, collective, owner):
        _save(db, collective, owner, tagline="Just a tagline")
        db.refresh(collective)
        assert join_policy.resolve(collective.join_policy) == "open"
        assert collective.tagline == "Just a tagline"


# ---------------------------------------------------------------------------
# A Collective that already stores the pair
# ---------------------------------------------------------------------------


class TestAStoredPairIsNotATrap:
    @pytest.fixture
    def already_broken(self, db, collective):
        """What was saveable before this guard existed."""
        collective.pricing_type = "paid_monthly"
        collective.pricing_amount_cents = 599
        collective.join_policy = "purchase_required"
        db.flush()
        return collective

    def test_its_other_settings_still_save(self, db, already_broken, owner):
        """A blanket refusal would lock the creator out of their own
        settings page — including the change that fixes it."""
        _save(db, already_broken, owner, tagline="Still editable")
        db.refresh(already_broken)
        assert already_broken.tagline == "Still editable"

    def test_resaving_what_it_already_holds_is_allowed(
        self, db, already_broken, owner,
    ):
        """The form sends both columns on every save. Refusing the pair
        it is already in would make every save fail."""
        _save(db, already_broken, owner, pricing_type="paid_monthly",
              join_policy="purchase_required")
        db.refresh(already_broken)
        assert already_broken.join_policy == "purchase_required"

    def test_it_can_save_its_way_out_by_dropping_the_price(
        self, db, already_broken, owner,
    ):
        """What the Pricing tab now does: the stored pair resolves to the
        purchase-required arrangement, and that arrangement writes a free
        pricing type — so opening the tab and saving repairs it."""
        _save(db, already_broken, owner, pricing_type="free",
              join_policy="purchase_required")
        db.refresh(already_broken)
        assert already_broken.pricing_type == "free"
        assert already_broken.pricing_amount_cents is None
        assert already_broken.join_policy == "purchase_required"

    def test_it_can_save_its_way_out_by_opening_the_door(
        self, db, already_broken, owner,
    ):
        _save(db, already_broken, owner, pricing_type="paid_monthly",
              pricing_amount_cents=599, join_policy="open")
        db.refresh(already_broken)
        assert already_broken.pricing_type == "paid_monthly"
        assert already_broken.join_policy == "open"

    def test_once_repaired_it_cannot_be_adopted_again(
        self, db, already_broken, owner,
    ):
        """The one-way door. Keeping is allowed because the row predates
        the rule; re-choosing it is not."""
        _save(db, already_broken, owner, pricing_type="free",
              join_policy="purchase_required")
        with pytest.raises(HTTPException) as e:
            _save(db, already_broken, owner, pricing_type="paid_monthly",
                  pricing_amount_cents=599)
        assert _refusal(e)["code"] == UNSELLABLE_MEMBERSHIP_PRICE_CODE

    def test_its_members_are_never_touched(
        self, db, already_broken, owner, make_user,
    ):
        """Repairing a setting is not a membership event."""
        member = _add_member(db, already_broken, make_user())
        _save(db, already_broken, owner, pricing_type="free",
              join_policy="purchase_required")
        db.refresh(member)
        assert member.status == SpaceMembershipStatus.active
        assert member.source == "joined"


# ---------------------------------------------------------------------------
# Moving between the two admission models
# ---------------------------------------------------------------------------


class TestSwitchingBetweenTheTwoModels:
    """A creator may change their mind, and neither direction may hurt
    the people already inside."""

    @pytest.fixture
    def paid_with_a_deadline(self, db, collective, owner, make_user):
        """A paid Collective mid-transition: members who have not
        subscribed, and a date by which they must."""
        _add_member(db, collective, make_user())
        _save(db, collective, owner, pricing_type="paid_monthly",
              pricing_amount_cents=2900,
              paid_membership_effective_on="2027-06-01")
        db.refresh(collective)
        assert collective.paid_membership_effective_at is not None
        return collective

    def test_switching_to_purchase_required_drops_the_deadline(
        self, db, paid_with_a_deadline, owner,
    ):
        """The sweep pauses members who hold no agreement when the date
        arrives. An arrangement with no subscription to hold must not
        leave that date armed behind it — it would pause everybody with
        nothing they could buy to stop it.

        Cleared by the existing rule rather than a new one: the helper
        already drops a date on any pricing type that supports no
        subscription, and ``purchase_required`` writes a free type.
        """
        _save(db, paid_with_a_deadline, owner, pricing_type="free",
              join_policy="purchase_required",
              paid_membership_effective_on=None)
        db.refresh(paid_with_a_deadline)
        assert paid_with_a_deadline.paid_membership_effective_at is None
        assert paid_with_a_deadline.join_policy == "purchase_required"

    def test_switching_to_purchase_required_keeps_the_members(
        self, db, paid_with_a_deadline, owner,
    ):
        members = (
            db.query(SpaceMembership)
            .filter(SpaceMembership.space_id == paid_with_a_deadline.id)
            .all()
        )
        assert members, "fixture should have left somebody to protect"
        _save(db, paid_with_a_deadline, owner, pricing_type="free",
              join_policy="purchase_required",
              paid_membership_effective_on=None)
        for row in members:
            db.refresh(row)
            assert row.status == SpaceMembershipStatus.active

    def test_switching_back_to_paid_reopens_the_free_door(
        self, db, collective, owner,
    ):
        """And it must, or the fee would be unpayable again. This is the
        half the form now always sends together."""
        _save(db, collective, owner, pricing_type="free",
              join_policy="purchase_required")
        _save(db, collective, owner, pricing_type="paid_monthly",
              pricing_amount_cents=2900, join_policy="open")
        db.refresh(collective)
        assert collective.pricing_type == "paid_monthly"
        assert join_policy.allows_free_join(collective.join_policy)

    def test_a_date_is_still_refused_on_purchase_required(
        self, db, collective, owner,
    ):
        """Asking for one is refused rather than silently dropped, so a
        creator is told why. Unchanged rule, newly reachable
        arrangement."""
        with pytest.raises(HTTPException) as e:
            _save(db, collective, owner, pricing_type="free",
                  join_policy="purchase_required",
                  paid_membership_effective_on="2027-06-01")
        assert e.value.status_code == 422
        assert _refusal(e)["code"] == "membership_transition_unsupported_pricing"
