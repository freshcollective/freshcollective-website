"""§5A.4c — the paid door respects the same joining rules as the free one.

Stage 5A's agreed design has two independent axes: **membership pricing**
says what belonging costs, **joining eligibility** says who is permitted
to belong. Neither satisfies the other. An invitation does not waive a
fee, and a fee does not waive an invitation.

The second half of that was not enforced. ``join_space`` refuses a
private Collective, a Community-Care-frozen one and a full one;
``POST /api/spaces/{slug}/membership/checkout`` refused none of the
three, and nothing rechecked them at fulfilment. A signed-in stranger
who could read the About page of a ``link``-visible paid Collective
could buy their way in. Production testing on 15 December surfaced it as
a contradiction on the page: an "Invitation required" label beside a
working purchase button.

Both surfaces are asserted here, because the brief was explicit that
hiding a button is not enforcement. They share one authority —
``collective_membership_eligibility.refusal_for`` — which is what makes
``can_subscribe`` and the endpoint agree by construction rather than by
being kept in step.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import (
    get_current_user,
    get_optional_user,
    get_verified_current_user,
)
from app.main import app
from app.models.platform import (
    Space,
    SpaceInvitation,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)
from app.services import collective_membership_eligibility as elig


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def paid_space(db, make_space, make_user):
    creator = make_user(role="creator")
    s = make_space(creator=creator)
    s.pricing_type = "paid_monthly"
    s.pricing_amount_cents = 2_900
    s.pricing_currency = "AUD"
    s.timezone = "Australia/Melbourne"
    s.is_public = True
    db.flush()
    return s


@pytest.fixture
def client(db):
    from app.core.database import get_db
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def visitor(make_user):
    return make_user()


def _as(user):
    for dep in (get_current_user, get_optional_user, get_verified_current_user):
        app.dependency_overrides[dep] = lambda u=user: u
    return user


def _member_row(db, sp, user, status=SpaceMembershipStatus.active):
    row = SpaceMembership(
        id=_uid("sm"), space_id=sp.id, user_id=user.id, role="learner",
        status=status, source="join",
    )
    db.add(row)
    db.flush()
    return row


def _invitation(db, sp, email, *, inviter_id):
    row = SpaceInvitation(
        id=_uid("inv"), space_id=sp.id, email=email, role=SpaceRole.learner,
        invited_by_id=inviter_id, token=uuid.uuid4().hex,
    )
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------------------
# The matrix
# ---------------------------------------------------------------------------


class TestWhoMayBuyAMembership:
    """``has_joining_eligibility`` is the predicate; this is its table."""

    def test_open_collective_admits_anyone(self, db, paid_space, visitor):
        # The case that must keep working: an open paid Collective
        # supports direct purchase by a stranger.
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_private_collective_refuses_a_stranger(
        self, db, paid_space, visitor,
    ):
        paid_space.is_public = False
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is False

    def test_private_collective_admits_an_existing_member(
        self, db, paid_space, visitor,
    ):
        # An active free member of a Collective that has started
        # charging is exactly who the paid door is for.
        paid_space.is_public = False
        _member_row(db, paid_space, visitor)
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_private_collective_admits_a_paused_member(
        self, db, paid_space, visitor,
    ):
        # Paused means the transition sweep did this and paying is the
        # cure. Refusing here would make the cure unreachable.
        paid_space.is_public = False
        _member_row(db, paid_space, visitor, SpaceMembershipStatus.paused)
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_a_removed_row_is_not_eligibility(
        self, db, paid_space, visitor,
    ):
        # Whether *that* person may come back is ``may_rejoin``, asked
        # separately through the readmission block. A removed row must
        # not answer "yes" here and quietly skip that question.
        paid_space.is_public = False
        _member_row(db, paid_space, visitor, SpaceMembershipStatus.removed)
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is False

    def test_a_pending_invitation_is_eligibility(
        self, db, paid_space, visitor,
    ):
        """The case that keeps a paid private Collective joinable.

        Without this the invitee is deadlocked: they cannot accept for
        free once the fee applies, and could not pay either.
        """
        paid_space.is_public = False
        _invitation(
            db, paid_space, visitor.email, inviter_id=paid_space.creator_id,
        )
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_an_invitation_is_matched_case_insensitively(
        self, db, paid_space, visitor,
    ):
        # ``accept_invite`` lowercases both sides; this must agree or an
        # invitation would be honoured by one door and not the other.
        paid_space.is_public = False
        _invitation(
            db, paid_space, visitor.email.upper(),
            inviter_id=paid_space.creator_id,
        )
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_somebody_elses_invitation_is_not_eligibility(
        self, db, paid_space, visitor,
    ):
        paid_space.is_public = False
        _invitation(
            db, paid_space, "someone.else@example.test",
            inviter_id=paid_space.creator_id,
        )
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is False

    def test_an_invitation_to_another_collective_does_not_carry(
        self, db, paid_space, visitor, make_space, make_user,
    ):
        paid_space.is_public = False
        other = make_space(creator=make_user(role="creator"))
        _invitation(
            db, other, visitor.email, inviter_id=other.creator_id,
        )
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is False


class TestReadingAnAboutPageIsNotEligibility:
    """Visibility and joining are separate axes, and the correction must
    not quietly merge them: a ``link``-visible Collective is readable by
    any signed-in visitor, which is not permission to join it."""

    def test_eligibility_never_consults_visibility(self, db, paid_space, visitor):
        paid_space.is_public = False
        for level in ("link", "private"):
            if hasattr(paid_space, "visibility"):
                paid_space.visibility = level
            db.flush()
            assert elig.has_joining_eligibility(
                db, user=visitor, space=paid_space,
            ) is False, level

    def test_the_predicate_reads_no_visibility_column(self):
        # Source contract: if a future change starts reading
        # ``visibility`` here, the two axes have been merged.
        import inspect
        src = inspect.getsource(elig.has_joining_eligibility)
        body = src[src.index('"""', src.index('"""') + 3):]
        assert "visibility" not in body


class TestTheCollectiveItselfCanRefuse:
    def test_a_frozen_collective_sells_nothing(self, db, paid_space, visitor):
        from app.community_care import shared as cc
        original = cc.is_space_frozen
        try:
            cc.is_space_frozen = lambda s: True
            r = elig.joining_eligibility_refusal(
                db, user=visitor, space=paid_space,
            )
        finally:
            cc.is_space_frozen = original
        assert r is not None
        assert r.code == "membership_collective_unavailable"

    def test_a_closed_collective_sells_nothing(self, db, paid_space, visitor):
        from app.community_care import shared as cc
        original = cc.is_space_closed
        try:
            cc.is_space_closed = lambda s: True
            r = elig.joining_eligibility_refusal(
                db, user=visitor, space=paid_space,
            )
        finally:
            cc.is_space_closed = original
        assert r is not None
        assert r.code == "membership_collective_unavailable"

    def test_a_full_collective_sells_nothing(self, db, paid_space, visitor):
        """Selling into a Collective at its plan's member cap would take
        money for access the plan does not permit."""
        from fastapi import HTTPException
        from app.creator import plan_guards
        original = plan_guards.guard_member_allowance
        try:
            def _full(space, db_, **kw):
                raise HTTPException(status_code=402, detail="full")
            plan_guards.guard_member_allowance = _full
            r = elig.joining_eligibility_refusal(
                db, user=visitor, space=paid_space,
            )
        finally:
            plan_guards.guard_member_allowance = original
        assert r is not None
        assert r.code == "membership_collective_full"

    def test_an_open_collective_with_room_refuses_nothing(
        self, db, paid_space, visitor,
    ):
        assert elig.joining_eligibility_refusal(
            db, user=visitor, space=paid_space,
        ) is None


class TestPayingIsNotAWayAroundAnInvitation:
    """Enforcement, not presentation. The endpoint is the boundary."""

    @pytest.fixture(autouse=True)
    def _enable_billing(self, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )

    def test_the_state_endpoint_withdraws_the_button(
        self, db, client, paid_space, visitor,
    ):
        paid_space.is_public = False
        db.flush()
        _as(visitor)
        body = client.get(
            f"/api/spaces/{paid_space.slug}/membership/state",
        ).json()
        assert body["actions"]["can_subscribe"] is False
        assert body["actions"]["subscribe_refusal"] == (
            "membership_join_not_permitted"
        )

    def test_a_direct_checkout_request_is_refused(
        self, db, client, paid_space, visitor,
    ):
        """The case a hidden button would not cover."""
        paid_space.is_public = False
        db.flush()
        _as(visitor)
        res = client.post(
            f"/api/spaces/{paid_space.slug}/membership/checkout",
            json={"success_url": "https://fc.test/ok",
                  "cancel_url": "https://fc.test/no"},
        )
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "membership_join_not_permitted"

    def test_an_invited_visitor_may_still_buy(
        self, db, client, paid_space, visitor,
    ):
        """The fee is not waived by the invitation, and the invitation is
        not waived by the fee: the invitee pays, and may."""
        paid_space.is_public = False
        _invitation(
            db, paid_space, visitor.email, inviter_id=paid_space.creator_id,
        )
        db.flush()
        _as(visitor)
        body = client.get(
            f"/api/spaces/{paid_space.slug}/membership/state",
        ).json()
        assert body["actions"]["can_subscribe"] is True

    def test_an_open_paid_collective_still_sells_directly(
        self, db, client, paid_space, visitor,
    ):
        _as(visitor)
        body = client.get(
            f"/api/spaces/{paid_space.slug}/membership/state",
        ).json()
        assert body["actions"]["can_subscribe"] is True


class TestTheTwoDoorsAgree:
    def test_every_free_door_refusal_has_a_paid_door_answer(self):
        """Anti-drift. ``join_space`` refuses on four conditions beyond
        pricing; the paid door must consult all four."""
        import inspect
        src = inspect.getsource(elig.joining_eligibility_refusal)
        for needed in (
            "is_space_closed", "is_space_frozen",
            "has_joining_eligibility", "guard_member_allowance",
        ):
            assert needed in src, needed

    def test_purchase_required_keeps_its_own_answer(self):
        """``join_policy`` says membership comes with a purchase, which
        is a different question. Folding it in here would collapse two
        arrangements into one."""
        import inspect
        src = inspect.getsource(elig.joining_eligibility_refusal)
        # Read past the docstring: it *explains* why join_policy stays
        # out, so a blunt substring check trips on the explanation.
        body = src[src.index('"""', src.index('"""') + 3) + 3:]
        assert "join_policy" not in body
        assert "allows_free_join" not in body


class TestEligibilityChangingMidCheckout:
    """The brief's payment-handling question, answered by not changing
    the answer.

    The gate is at the door. Fulfilment deliberately does **not** repeat
    it: ``ensure_membership_for_purchase`` asks about auto-managed
    Collectives, the existing row's status and ``may_rejoin``, and
    nothing about ``is_public``, the member cap or Community Care. So a
    Collective that goes private, fills up or is frozen *while a buyer
    is inside checkout* admits that one buyer rather than taking their
    money and withholding the membership.

    That is the lesser of the two failures and it is the one the brief
    chose. Adding a fulfilment-time refusal would create exactly the
    silent paid-no-access case it forbids — see the ERROR-logged
    ``may_rejoin`` branch in ``membership_grant`` for what that costs
    when it is unavoidable.
    """

    def test_fulfilment_does_not_apply_ordinary_joining_gates(self):
        """Only the **creator-controlled** gates are banned here.

        A creator who makes their Collective private, raises their
        price or fills their last place while somebody is mid-checkout
        has changed their mind, not raised an alarm — honouring the
        checkout that was legitimately begun is the kinder answer and
        the one that avoids an unresolved payment.

        Community Care is deliberately **not** on this list. A freeze or
        closure is a safety restriction designed to stop purchases, and
        a future safeguard that declines to activate access during one
        would be legitimate. This test must not be the reason it cannot
        be added — see ``TestCommunityCareDuringCheckout``.
        """
        import inspect
        from app.services import membership_grant
        src = inspect.getsource(membership_grant.ensure_membership_for_purchase)
        for gate in (
            "has_joining_eligibility", "joining_eligibility_refusal",
            "is_public", "guard_member_allowance",
        ):
            assert gate not in src, (
                f"fulfilment now refuses on {gate}, which means an ordinary "
                "creator settings change can take a payment and withhold "
                "the membership"
            )

    def test_a_buyer_already_through_the_door_still_becomes_a_member(
        self, db, paid_space, visitor,
    ):
        """Eligibility is checked when checkout opens. If it changes
        before the webhook lands, the purchase still completes."""
        from datetime import datetime
        from app.services import membership_grant
        # They qualified when checkout opened...
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True
        # ...and the Collective went private while they were paying.
        paid_space.is_public = False
        db.flush()
        outcome = membership_grant.ensure_membership_for_purchase(
            db, user_id=visitor.id, space_id=paid_space.id,
            now=datetime.utcnow(),
        )
        assert outcome.created is True, (
            "the buyer paid and did not become a member"
        )


def _access_request(db, sp, user, status="approved"):
    from app.models.platform import SpaceAccessRequest
    row = SpaceAccessRequest(
        id=_uid("req"), space_id=sp.id, user_id=user.id, status=status,
    )
    db.add(row)
    db.flush()
    return row


class TestAdmissionEstablishesEligibilityNotMembership:
    """§1 of the 19 December brief. An invitation or an approval says
    *you may belong here*; on a paid Collective it does not say *and it
    is free*. Both doors must leave a durable record the checkout can
    read, without activating anything."""

    @pytest.fixture(autouse=True)
    def _enable_billing(self, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )

    def test_an_approved_request_is_eligibility(
        self, db, paid_space, visitor,
    ):
        paid_space.is_public = False
        _access_request(db, paid_space, visitor, status="approved")
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_a_pending_request_is_not(self, db, paid_space, visitor):
        paid_space.is_public = False
        _access_request(db, paid_space, visitor, status="pending")
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is False

    def test_a_declined_request_is_not(self, db, paid_space, visitor):
        paid_space.is_public = False
        _access_request(db, paid_space, visitor, status="declined")
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is False

    def test_accepting_an_invitation_to_a_paid_collective_charges(
        self, db, client, paid_space, visitor,
    ):
        """It must not admit, and — the part that matters — it must not
        consume the invitation on the way out."""
        from app.models.platform import SpaceInvitation
        inv = _invitation(
            db, paid_space, visitor.email, inviter_id=paid_space.creator_id,
        )
        token = inv.token
        _as(visitor)
        res = client.post(f"/api/invites/{token}/accept")
        assert res.status_code == 402
        assert res.json()["detail"]["code"] == "membership_payment_required"

        # No membership was created...
        assert db.query(SpaceMembership).filter(
            SpaceMembership.space_id == paid_space.id,
            SpaceMembership.user_id == visitor.id,
        ).first() is None
        # ...and the invitation survives as the eligibility record.
        assert db.query(SpaceInvitation).filter(
            SpaceInvitation.token == token,
        ).first() is not None
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_a_free_collective_invitation_is_unchanged(
        self, db, client, paid_space, visitor,
    ):
        """The brief was explicit that free behaviour must not move."""
        paid_space.pricing_type = "free"
        paid_space.pricing_amount_cents = None
        inv = _invitation(
            db, paid_space, visitor.email, inviter_id=paid_space.creator_id,
        )
        db.flush()
        _as(visitor)
        res = client.post(f"/api/invites/{inv.token}/accept")
        assert res.status_code == 201
        assert res.json()["accepted"] is True
        assert db.query(SpaceMembership).filter(
            SpaceMembership.space_id == paid_space.id,
            SpaceMembership.user_id == visitor.id,
        ).first() is not None

    def test_an_invited_buyer_can_reach_checkout_and_is_not_yet_a_member(
        self, db, client, paid_space, visitor,
    ):
        """End to end: admitted, refused free entry, allowed to pay."""
        paid_space.is_public = False
        _invitation(
            db, paid_space, visitor.email, inviter_id=paid_space.creator_id,
        )
        db.flush()
        _as(visitor)
        body = client.get(
            f"/api/spaces/{paid_space.slug}/membership/state",
        ).json()
        assert body["actions"]["can_subscribe"] is True
        assert db.query(SpaceMembership).filter(
            SpaceMembership.space_id == paid_space.id,
            SpaceMembership.user_id == visitor.id,
        ).first() is None, "eligibility must not be membership"

    def test_abandoning_that_checkout_activates_nothing(
        self, db, paid_space, visitor,
    ):
        """Eligibility persists; membership does not appear."""
        paid_space.is_public = False
        _invitation(
            db, paid_space, visitor.email, inviter_id=paid_space.creator_id,
        )
        db.flush()
        # No fulfilment has run.
        assert db.query(SpaceMembership).filter(
            SpaceMembership.space_id == paid_space.id,
            SpaceMembership.user_id == visitor.id,
        ).first() is None
        # ...and they can still try again later.
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_successful_payment_activates_through_the_existing_path(
        self, db, paid_space, visitor,
    ):
        from datetime import datetime
        from app.services import membership_grant
        paid_space.is_public = False
        _invitation(
            db, paid_space, visitor.email, inviter_id=paid_space.creator_id,
        )
        db.flush()
        outcome = membership_grant.ensure_membership_for_purchase(
            db, user_id=visitor.id, space_id=paid_space.id,
            now=datetime.utcnow(),
        )
        assert outcome.created is True


class TestTheMemberCapCountsPlacesNotPeople:
    """§2. A cap stops a Collective growing; it must not stop somebody
    who already has a place from paying to keep it."""

    @pytest.fixture
    def _full(self, monkeypatch):
        from fastapi import HTTPException
        from app.creator import plan_guards

        def _refuse(space, db_, **kw):
            raise HTTPException(status_code=402, detail="full")
        monkeypatch.setattr(plan_guards, "guard_member_allowance", _refuse)

    def test_a_new_prospective_member_is_refused(
        self, db, paid_space, visitor, _full,
    ):
        r = elig.joining_eligibility_refusal(
            db, user=visitor, space=paid_space,
        )
        assert r is not None and r.code == "membership_collective_full"

    def test_an_existing_free_member_may_still_subscribe(
        self, db, paid_space, visitor, _full,
    ):
        """The regression this guard exists to prevent: a Collective that
        hits its cap and *then* starts charging would otherwise lock its
        own members out of paying to stay."""
        _member_row(db, paid_space, visitor)
        assert elig.joining_eligibility_refusal(
            db, user=visitor, space=paid_space,
        ) is None

    def test_a_paused_member_may_resolve_their_payment(
        self, db, paid_space, visitor, _full,
    ):
        _member_row(db, paid_space, visitor, SpaceMembershipStatus.paused)
        assert elig.joining_eligibility_refusal(
            db, user=visitor, space=paid_space,
        ) is None

    def test_a_removed_member_is_a_new_member_again(
        self, db, paid_space, visitor, _full,
    ):
        _member_row(db, paid_space, visitor, SpaceMembershipStatus.removed)
        r = elig.joining_eligibility_refusal(
            db, user=visitor, space=paid_space,
        )
        assert r is not None and r.code == "membership_collective_full"

    def test_an_invitation_does_not_bypass_the_cap(
        self, db, paid_space, visitor, _full,
    ):
        paid_space.is_public = False
        _invitation(
            db, paid_space, visitor.email, inviter_id=paid_space.creator_id,
        )
        db.flush()
        r = elig.joining_eligibility_refusal(
            db, user=visitor, space=paid_space,
        )
        assert r is not None and r.code == "membership_collective_full"

    def test_an_approval_does_not_bypass_the_cap(
        self, db, paid_space, visitor, _full,
    ):
        paid_space.is_public = False
        _access_request(db, paid_space, visitor, status="approved")
        r = elig.joining_eligibility_refusal(
            db, user=visitor, space=paid_space,
        )
        assert r is not None and r.code == "membership_collective_full"


class TestCommunityCareDuringCheckout:
    """§3. A freeze is a safety restriction, not a settings change.

    What is implemented: the **door** refuses during a freeze, so no
    new checkout can be opened. What is *not* implemented, and is
    reported rather than guessed at: a checkout opened before the
    freeze still fulfils, because fulfilment applies no Community Care
    check. Adding one would withhold access from a completed payment,
    which needs a decision about the money first.

    This class deliberately pins only the door. Pinning fulfilment's
    current permissiveness would be the very thing that stops a
    legitimate safeguard being added later.
    """

    def test_a_freeze_closes_the_door(self, db, paid_space, visitor):
        from app.community_care import shared as cc
        original = cc.is_space_frozen
        try:
            cc.is_space_frozen = lambda s: True
            r = elig.joining_eligibility_refusal(
                db, user=visitor, space=paid_space,
            )
        finally:
            cc.is_space_frozen = original
        assert r is not None
        assert r.code == "membership_collective_unavailable"


class TestTheManualAddWorkflowIsUntouched:
    """Reviewed at the brief's request, and the answer is that the two
    never meet.

    A creator who takes payment off-platform records it on the
    invitation: ``payment_option_id`` plus ``payment_status``
    ("paid"/"unpaid"). That metadata belongs to **membership comes with
    a purchase**, which stores ``pricing_type = 'free'`` and
    ``join_policy = 'purchase_required'`` — see
    ``frontend/src/lib/membershipArrangement.ts``. A membership *fee*
    is a different arrangement (``paid_monthly`` / ``paid_annual`` /
    ``paid_one_time``), and ``membership_fee_is_unsellable`` already
    refuses the pair.

    So ``free_join_blocked_by_payment`` is false for every Collective
    using the off-platform workflow, and the new gate never fires on
    it. Nothing was changed; this records why nothing needed to be.
    """

    @pytest.fixture(autouse=True)
    def _enable_billing(self, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )

    def test_purchase_required_does_not_trip_the_fee_gate(self, db, paid_space):
        from app.spaces import membership_pricing as mp
        paid_space.pricing_type = "free"
        paid_space.join_policy = "purchase_required"
        db.flush()
        assert mp.free_join_blocked_by_payment(paid_space.pricing_type) is False

    def test_a_manual_add_invitation_still_admits(
        self, db, client, paid_space, visitor,
    ):
        """The creator recorded an off-platform payment and added them.
        Acceptance must still work."""
        from app.models.platform import SpaceInvitation
        paid_space.pricing_type = "free"
        paid_space.join_policy = "purchase_required"
        inv = SpaceInvitation(
            id=_uid("inv"), space_id=paid_space.id, email=visitor.email,
            role=SpaceRole.learner, invited_by_id=paid_space.creator_id,
            token=uuid.uuid4().hex, payment_status="paid",
        )
        db.add(inv)
        db.flush()
        _as(visitor)
        res = client.post(f"/api/invites/{inv.token}/accept")
        assert res.status_code == 201
        assert db.query(SpaceMembership).filter(
            SpaceMembership.space_id == paid_space.id,
            SpaceMembership.user_id == visitor.id,
        ).first() is not None

    def test_the_two_arrangements_cannot_coexist(self, db, paid_space):
        """Which is what makes the above safe rather than lucky."""
        from app.spaces import membership_pricing as mp
        assert mp.membership_fee_is_unsellable(
            "paid_monthly", "purchase_required",
        ) is True
