"""Stage 1 — the notifications fire from the real doors.

Why this file exists separately
-------------------------------
``test_member_joined_notification.py`` and
``test_access_request_notification.py`` drive the emitters directly.
They prove the event, the resolver, the templates, the topic and the
intents all work — and they would pass in full with the emitter wired
into nothing at all.

That is not a hypothetical gap. The EMBODY failure had four independent
causes and a *fifth* near miss of the same shape is recorded in
``test_creator_purchase_notification_routing.py``: an event emitted and
its return value discarded, so nothing was ever routed. An emitter
nobody calls and an event nobody routes fail identically and silently.

So this file asserts the wiring: every door a person can become a
member through, driven as an HTTP request, producing (or correctly not
producing) a ``communication_events`` row.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_member_joined_wiring.py
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.auth.dependencies import (
    get_current_user,
    get_optional_user,
    get_verified_creator_user,
    get_verified_current_user,
)
from app.comms.models import CommunicationEvent
from app.main import app
from app.models.platform import (
    SpaceAccessRequest,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)

JOINED = "collective.membership.joined"
REQUESTED = "collective.access_request.received"


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def client(db):
    from app.core.database import get_db
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


def _as(user):
    for dep in (
        get_current_user, get_optional_user, get_verified_current_user,
        get_verified_creator_user,
    ):
        app.dependency_overrides[dep] = lambda u=user: u
    return user


@pytest.fixture(autouse=True)
def _no_delivery():
    """Routing is asserted by the other two files. Here the question is
    only whether the event was written at all, so the delivery layer is
    stubbed out entirely — including ``schedule_routing_if_needed``,
    which would otherwise open a session that cannot see these rows."""
    with patch("resend.Emails.send", new_callable=MagicMock), \
         patch("resend.api_key", create=True), \
         patch(
             "app.comms.rollout.schedule_routing_if_needed",
             new_callable=MagicMock,
         ), \
         patch(
             "app.services.email_service.email_service.send",
             new_callable=MagicMock,
         ):
        yield


@pytest.fixture
def owner(make_user):
    return make_user(role="creator", name="Ada Owner")


@pytest.fixture
def public_space(db, make_space, owner):
    space = make_space(creator=owner, name="Open Collective", is_public=True)
    db.add(SpaceMembership(
        id=_uid("sm"), user_id=owner.id, space_id=space.id,
        role=SpaceRole.creator, status=SpaceMembershipStatus.active,
    ))
    db.flush()
    return space


@pytest.fixture
def private_space(db, make_space, owner):
    space = make_space(creator=owner, name="Closed Collective", is_public=False)
    db.add(SpaceMembership(
        id=_uid("sm"), user_id=owner.id, space_id=space.id,
        role=SpaceRole.creator, status=SpaceMembershipStatus.active,
    ))
    db.flush()
    return space


def _events(db, event_type: str, space_id: str) -> list[CommunicationEvent]:
    return (
        db.query(CommunicationEvent)
        .filter(
            CommunicationEvent.event_type == event_type,
            CommunicationEvent.source_id == space_id,
        )
        .all()
    )


# ---------------------------------------------------------------------------
# The open door
# ---------------------------------------------------------------------------


class TestJoiningAnOpenCollective:
    def test_the_join_endpoint_emits(self, db, client, public_space, make_user):
        joiner = _as(make_user(name="Rosalind Newcomer"))

        res = client.post(f"/api/spaces/{public_space.slug}/join")
        assert res.status_code == 201, res.text
        assert res.json()["joined"] is True

        events = _events(db, JOINED, public_space.id)
        assert len(events) == 1, (
            "the member joined and the creator's notification was never "
            "emitted — the EMBODY failure at the call site"
        )
        assert events[0].payload["member_name"] == "Rosalind Newcomer"
        assert events[0].actor_user_id == joiner.id

    def test_pressing_join_twice_emits_once(
        self, db, client, public_space, make_user,
    ):
        _as(make_user())
        client.post(f"/api/spaces/{public_space.slug}/join")
        client.post(f"/api/spaces/{public_space.slug}/join")

        assert len(_events(db, JOINED, public_space.id)) == 1

    def test_two_members_are_two_notifications(
        self, db, client, public_space, make_user,
    ):
        _as(make_user(name="First"))
        client.post(f"/api/spaces/{public_space.slug}/join")
        _as(make_user(name="Second"))
        client.post(f"/api/spaces/{public_space.slug}/join")

        assert len(_events(db, JOINED, public_space.id)) == 2


# ---------------------------------------------------------------------------
# The private doors
# ---------------------------------------------------------------------------


class TestAskingToJoin:
    def test_the_request_endpoint_emits(
        self, db, client, private_space, make_user,
    ):
        asker = _as(make_user(name="Rosalind Asking"))

        res = client.post(f"/api/spaces/{private_space.slug}/request-access")
        assert res.status_code == 201, res.text
        assert res.json()["requested"] is True

        events = _events(db, REQUESTED, private_space.id)
        assert len(events) == 1
        assert events[0].payload["requester_name"] == "Rosalind Asking"
        assert events[0].actor_user_id == asker.id

    def test_asking_twice_emits_once(
        self, db, client, private_space, make_user,
    ):
        """The endpoint returns ``already_pending`` without touching the
        row, so a repeat press cannot reach the emitter — and the
        unchanged ``created_at`` in the dedupe key would refuse it if it
        did."""
        _as(make_user())
        first = client.post(f"/api/spaces/{private_space.slug}/request-access")
        second = client.post(f"/api/spaces/{private_space.slug}/request-access")

        assert first.status_code == 201
        assert second.json()["already_pending"] is True
        assert len(_events(db, REQUESTED, private_space.id)) == 1

    def test_asking_again_after_a_decline_emits_again(
        self, db, client, private_space, make_user,
    ):
        """A declined person asking again is a new request and deserves
        a new answer. The dedupe key carries the request's
        ``created_at``, which the re-request path rewrites for exactly
        this reason."""
        asker = _as(make_user())
        client.post(f"/api/spaces/{private_space.slug}/request-access")

        row = (
            db.query(SpaceAccessRequest)
            .filter(
                SpaceAccessRequest.space_id == private_space.id,
                SpaceAccessRequest.user_id == asker.id,
            )
            .one()
        )
        row.status = "declined"
        db.flush()

        res = client.post(f"/api/spaces/{private_space.slug}/request-access")
        assert res.json()["requested"] is True
        assert len(_events(db, REQUESTED, private_space.id)) == 2


class TestApprovingARequest:
    def test_approval_emits_the_join(
        self, db, client, private_space, owner, make_user,
    ):
        asker = _as(make_user(name="Rosalind Approved"))
        client.post(f"/api/spaces/{private_space.slug}/request-access")
        request_id = (
            db.query(SpaceAccessRequest)
            .filter(SpaceAccessRequest.user_id == asker.id)
            .one()
            .id
        )

        _as(owner)
        res = client.post(
            f"/api/creator/spaces/{private_space.slug}"
            f"/access-requests/{request_id}/approve",
        )
        assert res.status_code in (200, 201), res.text

        events = _events(db, JOINED, private_space.id)
        assert len(events) == 1
        assert events[0].payload["member_name"] == "Rosalind Approved"

    def test_the_approving_creator_is_the_actor_not_the_member(
        self, db, client, private_space, owner, make_user,
    ):
        """So the resolver excludes them — they just did it — while the
        member it is about is excluded separately. At this door the two
        are different people, which is the case a single exclusion got
        wrong."""
        asker = _as(make_user())
        client.post(f"/api/spaces/{private_space.slug}/request-access")
        request_id = (
            db.query(SpaceAccessRequest)
            .filter(SpaceAccessRequest.user_id == asker.id)
            .one()
            .id
        )

        _as(owner)
        client.post(
            f"/api/creator/spaces/{private_space.slug}"
            f"/access-requests/{request_id}/approve",
        )

        event = _events(db, JOINED, private_space.id)[0]
        assert event.actor_user_id == owner.id
        assert event.payload["member_id"] == asker.id


class TestAcceptingAnInvitation:
    def test_accepting_emits_the_join(
        self, db, client, private_space, owner, make_user,
    ):
        """Accepting is the moment somebody becomes a member. Issuing
        the invitation is not, and must notify nobody."""
        from app.models.platform import SpaceInvitation

        invitee = make_user(name="Rosalind Invited")
        token = _uid("tok")
        db.add(SpaceInvitation(
            id=_uid("inv"), space_id=private_space.id, email=invitee.email,
            role=SpaceRole.learner.value, invited_by_id=owner.id, token=token,
        ))
        db.flush()

        assert _events(db, JOINED, private_space.id) == [], (
            "issuing an invitation notified somebody"
        )

        _as(invitee)
        res = client.post(f"/api/invites/{token}/accept")
        assert res.status_code == 201, res.text

        events = _events(db, JOINED, private_space.id)
        assert len(events) == 1
        assert events[0].payload["member_name"] == "Rosalind Invited"

    def test_an_already_member_consuming_a_stray_invite_emits_nothing(
        self, db, client, private_space, owner, make_user,
    ):
        """Inside the ``if not existing`` branch, so somebody who is
        already a member and merely spends a leftover invite produces
        no arrival. ``_joined`` defaults to ``None`` for exactly this
        path."""
        from app.models.platform import SpaceInvitation

        member = make_user(name="Already Here")
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=member.id, space_id=private_space.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
        ))
        token = _uid("tok")
        db.add(SpaceInvitation(
            id=_uid("inv"), space_id=private_space.id, email=member.email,
            role=SpaceRole.learner.value, invited_by_id=owner.id, token=token,
        ))
        db.flush()

        _as(member)
        res = client.post(f"/api/invites/{token}/accept")
        assert res.status_code == 201, res.text

        assert _events(db, JOINED, private_space.id) == []
