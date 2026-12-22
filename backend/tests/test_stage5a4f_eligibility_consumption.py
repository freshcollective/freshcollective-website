"""§1 — an invitation or an approval authorises one admission.

Before this, the two records disagreed about what they were. An
invitation was **deleted** on acceptance, which consumed it and
destroyed the record of it together; an approved access request was
left ``approved`` forever, which kept the record and consumed nothing —
so one approval was a standing right to rejoin however many times the
person left.

Migration 192 separates the two jobs. ``accepted_at`` and
``admitted_at`` make a record spent; the row itself survives as the
Collective's history.

The rule these hold:

* consumption happens at **admission**, never when a checkout opens or
  a payment begins — somebody who abandons a payment page keeps their
  eligibility;
* leaving a restricted Collective voluntarily means needing **fresh**
  eligibility to come back;
* none of it applies to a Collective anybody may join.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import (
    get_creator_user, get_current_user, get_optional_user,
    get_verified_creator_user, get_verified_current_user,
)
from app.main import app
from app.models.platform import (
    SpaceAccessRequest, SpaceInvitation, SpaceMembership,
    SpaceMembershipStatus, SpaceRole,
)
from app.services import collective_membership_eligibility as elig

NOW = datetime(2026, 12, 20, 9, 0, 0)


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def private_space(db, make_space, make_user):
    creator = make_user(role="creator")
    s = make_space(creator=creator)
    s.is_public = False
    s.visibility = "link"
    s.pricing_type = "free"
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


def _as_creator(db, space):
    from app.models.user import User
    owner = db.query(User).filter(User.id == space.creator_id).one()
    for dep in (
        get_current_user, get_optional_user, get_verified_current_user,
        get_creator_user, get_verified_creator_user,
    ):
        app.dependency_overrides[dep] = lambda u=owner: u
    return owner


def _invitation(db, sp, email, *, inviter_id):
    row = SpaceInvitation(
        id=_uid("inv"), space_id=sp.id, email=email, role=SpaceRole.learner,
        invited_by_id=inviter_id, token=uuid.uuid4().hex,
    )
    db.add(row); db.flush()
    return row


def _request(db, sp, user, status="approved"):
    row = SpaceAccessRequest(
        id=_uid("req"), space_id=sp.id, user_id=user.id, status=status,
    )
    db.add(row); db.flush()
    return row


def _member(db, sp, user, status=SpaceMembershipStatus.active):
    row = SpaceMembership(
        id=_uid("sm"), space_id=sp.id, user_id=user.id, role="learner",
        status=status, source="joined",
    )
    db.add(row); db.flush()
    return row


class TestConsumptionHappensAtAdmission:
    def test_accepting_an_invitation_spends_it_without_deleting_it(
        self, db, client, private_space, visitor,
    ):
        """The record survives; the eligibility does not."""
        inv = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        _as(visitor)
        assert client.post(f"/api/invites/{inv.token}/accept").status_code in (200, 201)
        db.refresh(inv)
        assert inv.accepted_at is not None
        assert db.query(SpaceInvitation).filter(
            SpaceInvitation.id == inv.id,
        ).count() == 1, "the invitation record was destroyed"

    def test_a_spent_invitation_cannot_be_used_again(
        self, db, client, private_space, visitor,
    ):
        inv = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        token = inv.token
        _as(visitor)
        client.post(f"/api/invites/{token}/accept")
        assert client.get(f"/api/invites/{token}").status_code == 404
        assert client.post(f"/api/invites/{token}/accept").status_code == 404

    def test_approval_on_a_free_collective_admits_and_spends(
        self, db, client, private_space, visitor,
    ):
        req = _request(db, private_space, visitor, status="pending")
        _as_creator(db, private_space)
        res = client.post(
            f"/api/creator/spaces/{private_space.slug}"
            f"/access-requests/{req.id}/approve",
        )
        assert res.status_code == 200
        db.refresh(req)
        assert req.status == "approved"
        assert req.admitted_at is not None

    def test_joining_spends_an_invitation_used_by_another_door(
        self, db, client, private_space, visitor,
    ):
        """Somebody invited who gets in another way has still been
        admitted once. Leaving the invitation live would be leaving the
        lifetime pass behind."""
        private_space.is_public = True
        db.flush()
        inv = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        _as(visitor)
        assert client.post(
            f"/api/spaces/{private_space.slug}/join",
        ).status_code == 201
        db.refresh(inv)
        assert inv.accepted_at is not None

    def test_being_admitted_once_spends_both_records(
        self, db, private_space, visitor,
    ):
        inv = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        req = _request(db, private_space, visitor, status="approved")
        elig.consume_eligibility(
            db, user=visitor, space=private_space, now=NOW,
        )
        db.refresh(inv); db.refresh(req)
        assert inv.accepted_at == NOW
        assert req.admitted_at == NOW

    def test_consuming_twice_does_not_rewrite_history(
        self, db, private_space, visitor,
    ):
        """A replayed webhook must not move the date somebody joined."""
        inv = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        elig.consume_eligibility(
            db, user=visitor, space=private_space, now=NOW,
        )
        later = datetime(2027, 1, 1, 0, 0, 0)
        spent = elig.consume_eligibility(
            db, user=visitor, space=private_space, now=later,
        )
        db.refresh(inv)
        assert inv.accepted_at == NOW
        assert spent == []

    def test_consuming_nothing_is_safe(self, db, private_space, visitor):
        assert elig.consume_eligibility(
            db, user=visitor, space=private_space, now=NOW,
        ) == []


class TestOpeningACheckoutSpendsNothing:
    @pytest.fixture(autouse=True)
    def _paid(self, db, private_space, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )
        private_space.pricing_type = "paid_monthly"
        private_space.pricing_amount_cents = 2_900
        private_space.pricing_currency = "AUD"
        db.flush()

    def test_a_402_from_invite_acceptance_leaves_the_invitation_live(
        self, db, client, private_space, visitor,
    ):
        """The refusal that sends an invited person to checkout must
        not spend the very thing the checkout will read."""
        inv = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        _as(visitor)
        res = client.post(f"/api/invites/{inv.token}/accept")
        assert res.status_code == 402
        db.refresh(inv)
        assert inv.accepted_at is None
        assert elig.has_joining_eligibility(
            db, user=visitor, space=private_space,
        ) is True

    def test_an_abandoned_checkout_keeps_their_eligibility(
        self, db, private_space, visitor,
    ):
        """Consumption is at admission, not at payment. Somebody who
        closes the tab comes back to the same door."""
        _request(db, private_space, visitor, status="approved")
        # No admission has happened, so nothing is spent.
        assert elig.has_joining_eligibility(
            db, user=visitor, space=private_space,
        ) is True


class TestRejoiningNeedsFreshEligibility:
    def test_leaving_voluntarily_does_not_restore_the_old_invitation(
        self, db, client, private_space, visitor,
    ):
        inv = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        _as(visitor)
        client.post(f"/api/invites/{inv.token}/accept")
        # They leave.
        row = (
            db.query(SpaceMembership)
            .filter(
                SpaceMembership.space_id == private_space.id,
                SpaceMembership.user_id == visitor.id,
            )
            .one()
        )
        row.status = SpaceMembershipStatus.removed
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=private_space,
        ) is False

    def test_a_spent_approval_does_not_let_them_back_in(
        self, db, private_space, visitor,
    ):
        req = _request(db, private_space, visitor, status="approved")
        req.admitted_at = NOW
        _member(db, private_space, visitor,
                status=SpaceMembershipStatus.removed)
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=private_space,
        ) is False

    def test_a_fresh_invitation_lets_them_back_in(
        self, db, private_space, visitor,
    ):
        """Revocation of the old pass is not a ban. The creator can
        always ask them back."""
        old = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        old.accepted_at = NOW
        _member(db, private_space, visitor,
                status=SpaceMembershipStatus.removed)
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=private_space,
        ) is False

        fresh = _invitation(
            db, private_space, visitor.email,
            inviter_id=private_space.creator_id,
        )
        assert fresh.accepted_at is None
        assert elig.has_joining_eligibility(
            db, user=visitor, space=private_space,
        ) is True

    def test_a_re_request_after_leaving_still_works(
        self, db, client, private_space, visitor,
    ):
        """The other way back: ask again. A spent approval is not a
        declined one, so the request endpoint must not treat it as an
        approval still standing."""
        req = _request(db, private_space, visitor, status="approved")
        req.admitted_at = NOW
        _member(db, private_space, visitor,
                status=SpaceMembershipStatus.removed)
        db.flush()
        _as(visitor)
        res = client.post(f"/api/spaces/{private_space.slug}/request-access")
        assert res.status_code == 201
        db.refresh(req)
        assert req.status == "pending"
        assert req.admitted_at is None


class TestAnOpenCollectiveIsUnaffected:
    def test_joining_a_public_collective_needs_no_eligibility(
        self, db, client, private_space, visitor,
    ):
        private_space.is_public = True
        private_space.visibility = "public"
        db.flush()
        _as(visitor)
        assert client.post(
            f"/api/spaces/{private_space.slug}/join",
        ).status_code == 201

    def test_rejoining_a_public_collective_needs_no_eligibility(
        self, db, client, private_space, visitor,
    ):
        """The rule is about restricted Collectives. Somebody who left
        an open one walks back in, exactly as before."""
        private_space.is_public = True
        private_space.visibility = "public"
        _member(db, private_space, visitor,
                status=SpaceMembershipStatus.removed)
        db.flush()
        assert elig.has_joining_eligibility(
            db, user=visitor, space=private_space,
        ) is True


class TestTheCreatorKeepsSeeingThemWhenTheFeeStops:
    def test_an_unadmitted_approval_is_listed_on_a_free_collective(
        self, db, client, private_space, visitor,
    ):
        """The strand this closes: the fee used to be the only signal,
        so turning it off removed the person from the list."""
        _request(db, private_space, visitor, status="approved")
        _as_creator(db, private_space)
        rows = client.get(
            f"/api/creator/spaces/{private_space.slug}/access-requests",
        ).json()
        assert len(rows) == 1
        assert rows[0]["awaiting_admission"] is True
        assert rows[0]["awaiting_payment"] is False

    def test_a_spent_approval_is_not_listed(
        self, db, client, private_space, visitor,
    ):
        """Historical approvals — every pre-migration one — stay out of
        the queue. Migration 192 marked them admitted."""
        req = _request(db, private_space, visitor, status="approved")
        req.admitted_at = NOW
        db.flush()
        _as_creator(db, private_space)
        assert client.get(
            f"/api/creator/spaces/{private_space.slug}/access-requests",
        ).json() == []


# ---------------------------------------------------------------------------
# Paid fulfilment — the half consumption coverage was missing
# ---------------------------------------------------------------------------


class TestPaidFulfilmentSpendsTheEligibility:
    """Consumption on the paid path, through both doors.

    Everything above tests the *free* doors, where admission and
    consumption happen in the same request. On a paid Collective they
    are separated by Stripe: acceptance or approval 402s, the person
    pays, and the eligibility is spent later by
    ``collective_membership_lifecycle`` at activation — guarded on the
    membership having actually been created, reactivated or unpaused.

    Nothing asserted that last step for either door. It matters
    because it is what stops a paid member keeping a standing
    invitation after buying their way in, and because the consumption
    reads rows back inside a transaction that has just written a
    membership.

    These run with ``autoflush`` off, which is how ``SessionLocal``
    behaves in production — the suite's own sessionmaker defaults it
    on, and that difference has already hidden one defect of exactly
    this shape.
    """

    @pytest.fixture(autouse=True)
    def _enable_billing(self, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )

    @pytest.fixture
    def production_session(self, db):
        previous = db.autoflush
        db.autoflush = False
        yield db
        db.autoflush = previous

    @pytest.fixture
    def paid_space(self, db, private_space):
        private_space.pricing_type = "paid_monthly"
        db.flush()
        return private_space

    def _agreement(self, db, space, user):
        from app.models.collective_membership import CollectiveMembership
        row = CollectiveMembership(
            id=_uid("cm"), user_id=user.id, space_id=space.id,
            status="pending", interval="month", interval_count=1,
            amount_cents=599, currency="AUD",
            platform_fee_basis_points=800, stripe_mode="test",
        )
        db.add(row)
        db.flush()
        return row

    def _activate(self, db, agreement, *, invoice_id):
        from app.services import collective_membership_lifecycle as lifecycle
        return lifecycle.activate_from_first_invoice(
            db, subscription=agreement, invoice_id=invoice_id,
            invoice_amount_cents=599, invoice_currency="AUD",
            stripe_subscription_id="sub_cov", charge_id=None,
            payment_intent_id=None, period_start=None, period_end=None,
            now=NOW, paid_at=NOW,
        )

    def test_paying_after_an_invitation_spends_the_invitation(
        self, production_session, paid_space, visitor,
    ):
        db = production_session
        db.add(SpaceInvitation(
            id=_uid("inv"), space_id=paid_space.id,
            email=visitor.email.lower(), name=visitor.name or visitor.email,
            role=SpaceRole.learner, invited_by_id=paid_space.creator_id,
            token=_uid("tok"), sent_at=NOW,
        ))
        db.flush()

        outcome = self._activate(
            db, self._agreement(db, paid_space, visitor),
            invoice_id="in_cov_invite",
        )
        assert outcome.membership in ("created", "reactivated", "unpaused"), (
            f"precondition: admission must succeed, got {outcome.membership}"
        )

        row = (
            db.query(SpaceInvitation)
            .filter(SpaceInvitation.space_id == paid_space.id)
            .one()
        )
        assert row.accepted_at is not None, (
            "paid their way in and kept a standing invitation"
        )

    def test_paying_after_an_approval_spends_the_approval(
        self, production_session, paid_space, visitor,
    ):
        db = production_session
        req = SpaceAccessRequest(
            id=_uid("ar"), space_id=paid_space.id, user_id=visitor.id,
            status="approved", admitted_at=None,
        )
        db.add(req)
        db.flush()

        outcome = self._activate(
            db, self._agreement(db, paid_space, visitor),
            invoice_id="in_cov_approve",
        )
        assert outcome.membership in ("created", "reactivated", "unpaused"), (
            f"precondition: admission must succeed, got {outcome.membership}"
        )

        db.refresh(req)
        assert req.admitted_at is not None, (
            "paid their way in and kept a standing approval"
        )

    def test_holding_both_spends_both(
        self, production_session, paid_space, visitor,
    ):
        """One admission, so neither record may be left standing."""
        db = production_session
        db.add(SpaceInvitation(
            id=_uid("inv"), space_id=paid_space.id,
            email=visitor.email.lower(), name="both",
            role=SpaceRole.learner, invited_by_id=paid_space.creator_id,
            token=_uid("tok"), sent_at=NOW,
        ))
        req = SpaceAccessRequest(
            id=_uid("ar"), space_id=paid_space.id, user_id=visitor.id,
            status="approved", admitted_at=None,
        )
        db.add(req)
        db.flush()

        self._activate(
            db, self._agreement(db, paid_space, visitor),
            invoice_id="in_cov_both",
        )

        inv = (
            db.query(SpaceInvitation)
            .filter(SpaceInvitation.space_id == paid_space.id)
            .one()
        )
        db.refresh(req)
        assert inv.accepted_at is not None
        assert req.admitted_at is not None

    def test_a_withheld_admission_spends_nothing(
        self, production_session, paid_space, visitor,
    ):
        """A payment recorded while admission was refused — a
        Community Care freeze — must leave the eligibility intact, so
        the person can still be admitted once it lifts."""
        db = production_session
        paid_space.frozen_at = NOW
        paid_space.frozen_until = None
        db.flush()
        req = SpaceAccessRequest(
            id=_uid("ar"), space_id=paid_space.id, user_id=visitor.id,
            status="approved", admitted_at=None,
        )
        db.add(req)
        db.flush()

        outcome = self._activate(
            db, self._agreement(db, paid_space, visitor),
            invoice_id="in_cov_frozen",
        )
        assert outcome.membership not in ("created", "reactivated", "unpaused")

        db.refresh(req)
        assert req.admitted_at is None, (
            "eligibility spent on an admission that never happened"
        )
