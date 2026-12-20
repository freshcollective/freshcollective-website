"""§5A.4d — approved to join a paid Collective, and the fee still owed.

Stage 5A.4c made approval stop being admission: on a paid Collective
``approve_access_request`` records the decision and creates no
membership, because an approval grants eligibility to join and has
never granted a free membership of something priced.

That left the state real but invisible. The approved person was in
neither the pending queue nor the Members list, so the creator pressed
Approve and watched the row disappear into nothing; and nobody told the
person they had been approved, so they waited on a creator who had
already acted. This stage completes the experience at both ends.

Three things are asserted here, and the third is a defect 5A.4c
introduced rather than a feature:

* the creator keeps seeing them, as **awaiting payment**, filtered on
  live facts so the row leaves the list the moment they pay;
* the person is **told**, with the price and a route to pay;
* asking to join again does **not** reset their own approval. That
  branch was written when approval created a membership immediately, so
  the only row that could reach it was a declined one. With no
  membership row until the fee is paid, an approved person reaches it
  too — and resetting their row would delete the very eligibility the
  checkout reads.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import (
    get_creator_user,
    get_current_user,
    get_optional_user,
    get_verified_creator_user,
    get_verified_current_user,
)
from app.main import app
from app.models.platform import (
    SpaceAccessRequest,
    SpaceMembership,
    SpaceMembershipStatus,
)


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
    # Approval only applies where joining is restricted.
    s.is_public = False
    s.visibility = "link"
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


def _as_creator(db, space):
    from app.models.user import User
    owner = db.query(User).filter(User.id == space.creator_id).one()
    for dep in (
        get_current_user, get_optional_user, get_verified_current_user,
        get_creator_user, get_verified_creator_user,
    ):
        app.dependency_overrides[dep] = lambda u=owner: u
    return owner


def _request(db, sp, user, status="pending"):
    row = SpaceAccessRequest(
        id=_uid("req"), space_id=sp.id, user_id=user.id, status=status,
    )
    db.add(row)
    db.flush()
    return row


def _member_row(db, sp, user, status=SpaceMembershipStatus.active):
    row = SpaceMembership(
        id=_uid("sm"), space_id=sp.id, user_id=user.id, role="learner",
        status=status, source="joined",
    )
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------------------
# The creator can see that approval happened and payment is outstanding
# ---------------------------------------------------------------------------


class TestTheCreatorStillSeesThem:
    def test_an_approved_unpaid_request_is_listed_as_awaiting_payment(
        self, db, client, paid_space, visitor,
    ):
        _request(db, paid_space, visitor, status="approved")
        _as_creator(db, paid_space)
        res = client.get(
            f"/api/creator/spaces/{paid_space.slug}/access-requests",
        )
        assert res.status_code == 200
        rows = res.json()
        assert len(rows) == 1
        assert rows[0]["status"] == "approved"
        assert rows[0]["awaiting_payment"] is True

    def test_a_pending_request_is_not_marked_awaiting_payment(
        self, db, client, paid_space, visitor,
    ):
        """The flag means "approved and unpaid", not "unpaid"."""
        _request(db, paid_space, visitor, status="pending")
        _as_creator(db, paid_space)
        rows = client.get(
            f"/api/creator/spaces/{paid_space.slug}/access-requests",
        ).json()
        assert [r["awaiting_payment"] for r in rows] == [False]

    def test_it_disappears_once_they_hold_a_place(
        self, db, client, paid_space, visitor,
    ):
        """Paying is not the only way out of this list, and the filter
        does not test for payment — it tests for a place. Being added by
        hand clears it too, which is the point of reading live facts
        rather than storing a flag."""
        _request(db, paid_space, visitor, status="approved")
        _member_row(db, paid_space, visitor)
        _as_creator(db, paid_space)
        rows = client.get(
            f"/api/creator/spaces/{paid_space.slug}/access-requests",
        ).json()
        assert rows == []

    def test_a_paused_member_also_counts_as_holding_a_place(
        self, db, client, paid_space, visitor,
    ):
        """``occupies_a_place`` is the shared predicate, and it counts
        any row that is not ``removed``. A paused member is somebody
        the Collective already has, not somebody it is waiting on."""
        _request(db, paid_space, visitor, status="approved")
        _member_row(db, paid_space, visitor, status=SpaceMembershipStatus.paused)
        _as_creator(db, paid_space)
        assert client.get(
            f"/api/creator/spaces/{paid_space.slug}/access-requests",
        ).json() == []

    def test_a_removed_member_is_still_awaiting_payment(
        self, db, client, paid_space, visitor,
    ):
        """A ``removed`` row is not a place. Whether that person may
        return is ``may_rejoin``'s question, asked at the checkout door
        rather than re-answered here."""
        _request(db, paid_space, visitor, status="approved")
        _member_row(db, paid_space, visitor, status=SpaceMembershipStatus.removed)
        _as_creator(db, paid_space)
        rows = client.get(
            f"/api/creator/spaces/{paid_space.slug}/access-requests",
        ).json()
        assert len(rows) == 1
        assert rows[0]["awaiting_payment"] is True

    def test_a_spent_approval_on_a_free_collective_stays_invisible(
        self, db, client, paid_space, visitor,
    ):
        """Historical approvals stay out of the queue — but the signal
        is now ``admitted_at``, not the price.

        This test used to assert that a free Collective listed only
        pending requests, which was right while the fee was the only
        way to tell a live approval from a spent one. Migration 192
        gave approvals their own consumption mark and backfilled every
        historical row as admitted, so the queue can stay correct on a
        free Collective instead of emptying itself — which is what used
        to strand somebody approved just before the creator stopped
        charging.
        """
        paid_space.pricing_type = "free"
        req = _request(db, paid_space, visitor, status="approved")
        req.admitted_at = datetime(2026, 1, 1)
        db.flush()
        _as_creator(db, paid_space)
        assert client.get(
            f"/api/creator/spaces/{paid_space.slug}/access-requests",
        ).json() == []

    def test_an_unspent_approval_on_a_free_collective_is_still_listed(
        self, db, client, paid_space, visitor,
    ):
        paid_space.pricing_type = "free"
        _request(db, paid_space, visitor, status="approved")
        db.flush()
        _as_creator(db, paid_space)
        rows = client.get(
            f"/api/creator/spaces/{paid_space.slug}/access-requests",
        ).json()
        assert len(rows) == 1
        assert rows[0]["awaiting_admission"] is True
        assert rows[0]["awaiting_payment"] is False

    def test_declined_requests_are_never_listed(
        self, db, client, paid_space, visitor,
    ):
        _request(db, paid_space, visitor, status="declined")
        _as_creator(db, paid_space)
        assert client.get(
            f"/api/creator/spaces/{paid_space.slug}/access-requests",
        ).json() == []


# ---------------------------------------------------------------------------
# The approved person is told, and told the truth
# ---------------------------------------------------------------------------


class TestTheyAreNotified:
    def _approve(self, db, client, space, user):
        req = _request(db, space, user, status="pending")
        _as_creator(db, space)
        return client.post(
            f"/api/creator/spaces/{space.slug}/access-requests/"
            f"{req.id}/approve",
        )

    def _events(self, db, user):
        from app.comms.models import CommunicationEvent
        return (
            db.query(CommunicationEvent)
            .filter(
                CommunicationEvent.event_type
                == "collective.membership.join_approved_awaiting_payment",
                CommunicationEvent.actor_user_id == user.id,
            )
            .all()
        )

    def test_approval_tells_them_the_fee_is_outstanding(
        self, db, client, paid_space, visitor,
    ):
        res = self._approve(db, client, paid_space, visitor)
        assert res.status_code == 200
        assert res.json()["awaiting_payment"] is True
        events = self._events(db, visitor)
        assert len(events) == 1

    def test_the_message_routes_them_to_the_joining_surface(
        self, db, client, paid_space, visitor,
    ):
        """Not ``/spaces/<slug>`` and not About.

        The members' area is not theirs yet, and About 404s for a
        private Collective — so About would be a dead end on exactly
        the Collectives most likely to be approval-only.
        """
        self._approve(db, client, paid_space, visitor)
        payload = self._events(db, visitor)[0].payload
        assert payload["collective_url"].endswith(
            f"/spaces/{paid_space.slug}/join"
        )

    def test_the_message_quotes_the_collectives_own_offer(
        self, db, client, paid_space, visitor,
    ):
        """Priced by the same resolver checkout uses, so the figure in
        the message cannot drift from the figure on the button."""
        self._approve(db, client, paid_space, visitor)
        payload = self._events(db, visitor)[0].payload
        assert payload["amount_label"] == "A$29"
        assert payload["interval_label"] == "per month"
        assert payload["one_time"] is False

    def test_a_one_time_fee_is_not_described_as_recurring(
        self, db, client, paid_space, visitor,
    ):
        paid_space.pricing_type = "paid_one_time"
        db.flush()
        self._approve(db, client, paid_space, visitor)
        payload = self._events(db, visitor)[0].payload
        assert payload["one_time"] is True

    def test_a_free_collective_sends_no_such_message(
        self, db, client, paid_space, visitor,
    ):
        """It welcomes them instead, because there they have joined."""
        paid_space.pricing_type = "free"
        db.flush()
        res = self._approve(db, client, paid_space, visitor)
        assert res.json()["awaiting_payment"] is False
        assert self._events(db, visitor) == []

    def test_re_approving_an_existing_member_sends_nothing(
        self, db, client, paid_space, visitor,
    ):
        """Same condition that withholds the membership, so the notice
        and the withholding cannot disagree."""
        _member_row(db, paid_space, visitor)
        res = self._approve(db, client, paid_space, visitor)
        assert res.json()["awaiting_payment"] is False
        assert self._events(db, visitor) == []

    def test_no_welcome_is_sent_with_it(
        self, db, client, paid_space, visitor,
    ):
        """A welcome would announce a belonging they have not got —
        the complimentary membership the design refuses."""
        from app.comms.models import CommunicationEvent
        self._approve(db, client, paid_space, visitor)
        welcomes = (
            db.query(CommunicationEvent)
            .filter(
                CommunicationEvent.actor_user_id == visitor.id,
                CommunicationEvent.event_type.like("%welcome%"),
            )
            .all()
        )
        assert welcomes == []

    def test_an_approval_does_not_create_a_membership(
        self, db, client, paid_space, visitor,
    ):
        self._approve(db, client, paid_space, visitor)
        assert (
            db.query(SpaceMembership)
            .filter(
                SpaceMembership.space_id == paid_space.id,
                SpaceMembership.user_id == visitor.id,
            )
            .first()
        ) is None


# ---------------------------------------------------------------------------
# Asking again must not undo the approval
# ---------------------------------------------------------------------------


class TestReRequestingCannotDestroyAnApproval:
    def test_an_approved_request_is_not_reset_to_pending(
        self, db, client, paid_space, visitor,
    ):
        """The defect 5A.4c introduced. Before paid membership there was
        always a membership row by this point, so the guard above this
        branch caught them; now there is not, and resetting the row
        would send an approved buyer back to the queue — silently, and
        by their own click."""
        req = _request(db, paid_space, visitor, status="approved")
        _as(visitor)
        res = client.post(f"/api/spaces/{paid_space.slug}/request-access")
        assert res.status_code == 201
        body = res.json()
        assert body["already_approved"] is True
        assert body["requested"] is False
        assert body["awaiting_payment"] is True
        db.refresh(req)
        assert req.status == "approved"

    def test_their_eligibility_survives_it(
        self, db, client, paid_space, visitor,
    ):
        """The point of the guard: the checkout door must still open."""
        from app.services import collective_membership_eligibility as elig
        _request(db, paid_space, visitor, status="approved")
        _as(visitor)
        client.post(f"/api/spaces/{paid_space.slug}/request-access")
        assert elig.has_joining_eligibility(
            db, user=visitor, space=paid_space,
        ) is True

    def test_a_declined_request_can_still_be_re_lodged(
        self, db, client, paid_space, visitor,
    ):
        """The behaviour the branch was written for is unchanged."""
        req = _request(db, paid_space, visitor, status="declined")
        _as(visitor)
        res = client.post(f"/api/spaces/{paid_space.slug}/request-access")
        assert res.json()["requested"] is True
        db.refresh(req)
        assert req.status == "pending"

    def test_a_pending_request_still_reports_itself_pending(
        self, db, client, paid_space, visitor,
    ):
        _request(db, paid_space, visitor, status="pending")
        _as(visitor)
        res = client.post(f"/api/spaces/{paid_space.slug}/request-access")
        assert res.json() == {"requested": True, "already_pending": True}
