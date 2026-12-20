"""§1 — a private paid Collective's invited and approved can reach a door.

A Collective with ``visibility='private'`` answers 404 from
``get_space`` to anybody without an active membership, and the public
About fallback is allowlisted to World Builders alone. So on a private
**paid** Collective the invited and the approved had nowhere to pay: the
402 from invite acceptance and the approval notification both pointed at
an About page that does not render for them.

The fix is not a relaxation of that boundary. It is a separate, thin,
eligibility-gated payload — and these tests exist mostly to hold the
"thin" and the "eligibility-gated" parts, because those are what a
future field or a future caller would quietly undo.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import (
    get_current_user, get_optional_user, get_verified_current_user,
)
from app.main import app
from app.models.platform import (
    SpaceAccessRequest, SpaceInvitation, SpaceMembership,
    SpaceMembershipStatus, SpaceRole,
)


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def private_paid_space(db, make_space, make_user):
    creator = make_user(role="creator")
    s = make_space(creator=creator)
    s.pricing_type = "paid_monthly"
    s.pricing_amount_cents = 2_900
    s.pricing_currency = "AUD"
    s.timezone = "Australia/Melbourne"
    s.is_public = False
    s.visibility = "private"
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


@pytest.fixture(autouse=True)
def _enable_billing(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "paid_collective_membership_enabled", True)


def _as(user):
    for dep in (get_current_user, get_optional_user, get_verified_current_user):
        app.dependency_overrides[dep] = lambda u=user: u
    return user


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


def _get(client, space):
    return client.get(f"/api/spaces/{space.slug}/joining-offer")


class TestOnlyEligibilityOpensIt:
    def test_a_stranger_gets_404(self, db, client, private_paid_space, visitor):
        """404 rather than 403, matching ``get_space``: a refusal must
        not confirm that a private Collective exists."""
        _as(visitor)
        assert _get(client, private_paid_space).status_code == 404

    def test_a_pending_request_is_not_eligibility(
        self, db, client, private_paid_space, visitor,
    ):
        _request(db, private_paid_space, visitor, status="pending")
        _as(visitor)
        assert _get(client, private_paid_space).status_code == 404

    def test_a_declined_request_is_not_eligibility(
        self, db, client, private_paid_space, visitor,
    ):
        _request(db, private_paid_space, visitor, status="declined")
        _as(visitor)
        assert _get(client, private_paid_space).status_code == 404

    def test_an_invitation_opens_it(
        self, db, client, private_paid_space, visitor,
    ):
        _invitation(
            db, private_paid_space, visitor.email,
            inviter_id=private_paid_space.creator_id,
        )
        _as(visitor)
        res = _get(client, private_paid_space)
        assert res.status_code == 200
        assert res.json()["eligibility"] == "invitation"

    def test_an_invitation_is_matched_case_insensitively(
        self, db, client, private_paid_space, visitor,
    ):
        """Agreeing with ``accept_invite``, which lowercases too. A
        mismatch here would be an invited person refused their own
        door."""
        _invitation(
            db, private_paid_space, visitor.email.upper(),
            inviter_id=private_paid_space.creator_id,
        )
        _as(visitor)
        assert _get(client, private_paid_space).status_code == 200

    def test_an_approval_opens_it(
        self, db, client, private_paid_space, visitor,
    ):
        _request(db, private_paid_space, visitor, status="approved")
        _as(visitor)
        res = _get(client, private_paid_space)
        assert res.status_code == 200
        assert res.json()["eligibility"] == "approval"

    def test_an_existing_member_is_not_served(
        self, db, client, private_paid_space, visitor,
    ):
        """They have the Collective itself. Reachable in practice: a
        pending invitation survives on a paid Collective by design, so
        somebody invited and then added by hand matches the lookup."""
        _invitation(
            db, private_paid_space, visitor.email,
            inviter_id=private_paid_space.creator_id,
        )
        _member(db, private_paid_space, visitor)
        _as(visitor)
        assert _get(client, private_paid_space).status_code == 404

    def test_a_paused_member_is_not_served_either(
        self, db, client, private_paid_space, visitor,
    ):
        _invitation(
            db, private_paid_space, visitor.email,
            inviter_id=private_paid_space.creator_id,
        )
        _member(db, private_paid_space, visitor,
                status=SpaceMembershipStatus.paused)
        _as(visitor)
        assert _get(client, private_paid_space).status_code == 404

    def test_a_removed_member_still_gets_the_door(
        self, db, client, private_paid_space, visitor,
    ):
        """A ``removed`` row is not a place. Whether they may actually
        return is ``refusal_for``'s question, reported through
        ``can_subscribe`` rather than by hiding the page."""
        _invitation(
            db, private_paid_space, visitor.email,
            inviter_id=private_paid_space.creator_id,
        )
        _member(db, private_paid_space, visitor,
                status=SpaceMembershipStatus.removed)
        _as(visitor)
        assert _get(client, private_paid_space).status_code == 200

    def test_eligibility_for_one_collective_does_not_open_another(
        self, db, client, private_paid_space, visitor, make_space, make_user,
    ):
        other = make_space(creator=make_user(role="creator"))
        other.pricing_type = "paid_monthly"
        other.is_public = False
        other.visibility = "private"
        db.flush()
        _invitation(
            db, private_paid_space, visitor.email,
            inviter_id=private_paid_space.creator_id,
        )
        _as(visitor)
        assert _get(client, other).status_code == 404


class TestItExposesOnlyWhatABuyerNeeds:
    @pytest.fixture
    def payload(self, db, client, private_paid_space, visitor):
        _request(db, private_paid_space, visitor, status="approved")
        _as(visitor)
        res = _get(client, private_paid_space)
        assert res.status_code == 200
        return res.json()

    def test_it_names_the_collective_and_its_price(self, payload):
        assert payload["space"]["name"]
        assert payload["terms"]["amount_cents"] == 2_900
        assert payload["terms"]["currency"] == "AUD"
        assert payload["terms"]["pricing_type"] == "paid_monthly"
        assert payload["terms"]["fee_applies"] is True

    def test_it_carries_nothing_from_inside_the_collective(self, payload):
        """The allowlist, held as an allowlist. A new private field on
        ``SpaceResponse`` must not appear here by default, and the only
        way to notice is to check for the whole class of them."""
        flat = str(payload)
        for leaked in (
            "about_content", "guidance_start_body", "guidance_focus_body",
            "guidance_links_body", "welcome_message", "home_tiles",
            "pathways", "gatherings", "conversations", "members",
            "member_count", "learner_count", "joining_options",
        ):
            assert leaked not in flat, f"joining offer leaks {leaked}"

    def test_the_top_level_keys_are_exactly_these(self, payload):
        assert set(payload) == {
            "space", "terms", "eligibility", "can_subscribe",
            "subscribe_refusal",
        }

    def test_about_is_not_offered_for_a_private_collective(self, payload):
        """The page must not link somewhere that 404s for this viewer."""
        assert payload["space"]["about_readable"] is False

    def test_about_is_offered_when_it_would_render(
        self, db, client, private_paid_space, visitor,
    ):
        private_paid_space.visibility = "link"
        db.flush()
        _request(db, private_paid_space, visitor, status="approved")
        _as(visitor)
        assert _get(client, private_paid_space).json(
        )["space"]["about_readable"] is True


class TestTheButtonCannotLeadToARefusal:
    def test_can_subscribe_mirrors_the_checkout_authority(
        self, db, client, private_paid_space, visitor,
    ):
        from app.services import collective_membership_eligibility as elig
        _request(db, private_paid_space, visitor, status="approved")
        _as(visitor)
        body = _get(client, private_paid_space).json()
        refusal = elig.refusal_for(db, user=visitor, space=private_paid_space)
        assert body["can_subscribe"] is (refusal is None)
        assert body["subscribe_refusal"] == (
            None if refusal is None else refusal.code
        )

    def test_a_frozen_collective_refuses_rather_than_hides(
        self, db, client, private_paid_space, visitor, monkeypatch,
    ):
        """Community Care closes the door, and the page says so instead
        of disappearing — the person is still eligible, just not now."""
        from app.community_care import shared as cc
        monkeypatch.setattr(cc, "is_space_frozen", lambda s: True)
        _request(db, private_paid_space, visitor, status="approved")
        _as(visitor)
        body = _get(client, private_paid_space).json()
        assert body["can_subscribe"] is False
        assert body["subscribe_refusal"] == "membership_collective_unavailable"


class TestWhenTheFeeStops:
    def test_fee_applies_turns_off_when_membership_becomes_free(
        self, db, client, private_paid_space, visitor,
    ):
        """The case that would otherwise strand somebody: approved while
        the Collective charged, then the creator made it free."""
        _request(db, private_paid_space, visitor, status="approved")
        private_paid_space.pricing_type = "free"
        db.flush()
        _as(visitor)
        body = _get(client, private_paid_space).json()
        assert body["terms"]["fee_applies"] is False

    def test_they_can_then_join_through_the_ordinary_door(
        self, db, client, private_paid_space, visitor,
    ):
        """``approve`` refuses a non-pending request and ``join`` used
        to refuse every private Collective, so this person had no way
        in at all. Now eligibility opens the join door — but only
        because no fee applies."""
        _request(db, private_paid_space, visitor, status="approved")
        private_paid_space.pricing_type = "free"
        db.flush()
        _as(visitor)
        res = client.post(f"/api/spaces/{private_paid_space.slug}/join")
        assert res.status_code == 201, res.text
        assert (
            db.query(SpaceMembership)
            .filter(
                SpaceMembership.space_id == private_paid_space.id,
                SpaceMembership.user_id == visitor.id,
            )
            .count()
        ) == 1

    def test_the_join_door_still_refuses_while_a_fee_applies(
        self, db, client, private_paid_space, visitor,
    ):
        """The important half. If this inverts, eligibility becomes a
        way to join a paid Collective without paying."""
        _request(db, private_paid_space, visitor, status="approved")
        _as(visitor)
        res = client.post(f"/api/spaces/{private_paid_space.slug}/join")
        assert res.status_code in (402, 403)
        assert (
            db.query(SpaceMembership)
            .filter(
                SpaceMembership.space_id == private_paid_space.id,
                SpaceMembership.user_id == visitor.id,
            )
            .count()
        ) == 0

    def test_a_stranger_still_cannot_join_a_free_private_collective(
        self, db, client, private_paid_space, visitor,
    ):
        private_paid_space.pricing_type = "free"
        db.flush()
        _as(visitor)
        assert client.post(
            f"/api/spaces/{private_paid_space.slug}/join"
        ).status_code == 403


class TestRevokingAnUnusedApproval:
    def _as_creator(self, db, space):
        from app.auth.dependencies import (
            get_creator_user, get_verified_creator_user,
        )
        from app.models.user import User
        owner = db.query(User).filter(User.id == space.creator_id).one()
        for dep in (
            get_current_user, get_optional_user, get_verified_current_user,
            get_creator_user, get_verified_creator_user,
        ):
            app.dependency_overrides[dep] = lambda u=owner: u
        return owner

    def test_an_unused_approval_can_be_revoked(
        self, db, client, private_paid_space, visitor,
    ):
        req = _request(db, private_paid_space, visitor, status="approved")
        self._as_creator(db, private_paid_space)
        res = client.post(
            f"/api/creator/spaces/{private_paid_space.slug}"
            f"/access-requests/{req.id}/decline",
        )
        assert res.status_code == 200
        db.refresh(req)
        assert req.status == "declined"

    def test_revoking_closes_the_joining_door(
        self, db, client, private_paid_space, visitor,
    ):
        req = _request(db, private_paid_space, visitor, status="approved")
        self._as_creator(db, private_paid_space)
        client.post(
            f"/api/creator/spaces/{private_paid_space.slug}"
            f"/access-requests/{req.id}/decline",
        )
        _as(visitor)
        assert _get(client, private_paid_space).status_code == 404

    def test_a_member_is_removed_not_revoked(
        self, db, client, private_paid_space, visitor,
    ):
        """Taking a membership away is removal, with its own rules and
        its own record. Revoking the eligibility behind it would leave
        the membership standing — the worst of both."""
        req = _request(db, private_paid_space, visitor, status="approved")
        _member(db, private_paid_space, visitor)
        self._as_creator(db, private_paid_space)
        res = client.post(
            f"/api/creator/spaces/{private_paid_space.slug}"
            f"/access-requests/{req.id}/decline",
        )
        assert res.status_code == 409
        db.refresh(req)
        assert req.status == "approved"

    def test_re_approving_after_a_revocation_notifies_them_again(
        self, db, client, private_paid_space, visitor,
    ):
        """Revocation made "approved twice" a real workflow.

        Keyed on the person alone, the second approval would have been
        deduped into silence — the creator would see it succeed and the
        person would never hear. The key carries the approval occasion
        for exactly this.
        """
        from app.comms.models import CommunicationEvent
        req = _request(db, private_paid_space, visitor, status="pending")
        self._as_creator(db, private_paid_space)
        base = f"/api/creator/spaces/{private_paid_space.slug}/access-requests"

        assert client.post(f"{base}/{req.id}/approve").status_code == 200
        assert client.post(f"{base}/{req.id}/decline").status_code == 200

        # They ask again, and are approved again.
        _as(visitor)
        client.post(f"/api/spaces/{private_paid_space.slug}/request-access")
        self._as_creator(db, private_paid_space)
        assert client.post(f"{base}/{req.id}/approve").status_code == 200

        events = (
            db.query(CommunicationEvent)
            .filter(
                CommunicationEvent.event_type
                == "collective.membership.join_approved_awaiting_payment",
                CommunicationEvent.actor_user_id == visitor.id,
            )
            .all()
        )
        assert len(events) == 2, "the second approval notified nobody"
