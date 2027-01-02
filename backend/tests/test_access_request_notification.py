"""Stage 1 §2 and §3 — the two other silences.

§2 — somebody asked to join, and nobody was told
------------------------------------------------
A private Collective's entire joining journey runs through an access
request. The request landed in the "Access requests" section of Creator
Studio → People (``PeopleClient.tsx:3612``) and waited there to be
noticed. No notification of any kind existed.

This is the same silence as the missing join notification and a worse
consequence: a join nobody hears about has at least happened, and the
person is inside. A request nobody hears about leaves somebody blocked,
waiting on a leader who has not been asked to act.

§3 — the booking notification skipped the owner
-----------------------------------------------
``trigger_event_booking_creator`` read ``SpaceMembership`` rows and
never ``Space.creator_id``. For a Collective whose owner holds no
membership row of their own it notified **nobody at all** — a silent
total failure, not a partial one. Owner membership is auto-created
today, but it is not a guarantee: the access check has always read
``Space.creator_id`` first, and the notification did not.

The fix widens the recipients and removes none. A moderator received
this notification before and still does: correcting a missing recipient
must not quietly drop a working one, which is a product decision rather
than a defect.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_access_request_notification.py
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import app.models.community_care  # noqa: F401 — relationship bootstrap
import app.main  # noqa: F401 — bootstraps registries + providers
from app.comms.categories import CHANNEL_EMAIL_TRANSACTIONAL, CHANNEL_IN_APP
from app.comms.models import CommunicationEvent, CommunicationIntent
from app.comms.recipients import collective_caretakers
from app.comms.rollout import _route_event_bg, is_event_live
from app.models.platform import (
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)
from app.services.collective_access_request_emit import (
    EVENT_TYPE,
    dedupe_key_for,
    emit_access_request_received,
)

EVENT = EVENT_TYPE


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _membership(db, *, user, space, role, status=None):
    row = SpaceMembership(
        id=_uid("sm"), user_id=user.id, space_id=space.id, role=role,
        status=status or SpaceMembershipStatus.active,
    )
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------------------
# Routing harness — see test_member_joined_notification.py
# ---------------------------------------------------------------------------


class _NoClose:
    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def close(self):
        pass


def _route(db, event_id: str) -> None:
    from app.comms.providers import get as _get_provider

    inapp = _get_provider("in_app")
    original = inapp._session_factory
    inapp._session_factory = lambda: _NoClose(db)
    patcher = patch("app.comms.rollout.SessionLocal", return_value=_NoClose(db))
    patcher.start()
    try:
        _route_event_bg(event_id, "live")
    finally:
        patcher.stop()
        inapp._session_factory = original


def _intents(db, event_id: str) -> list[CommunicationIntent]:
    return (
        db.query(CommunicationIntent)
        .filter(CommunicationIntent.event_id == event_id)
        .all()
    )


@pytest.fixture(autouse=True)
def _no_real_email():
    with patch("resend.Emails.send", new_callable=MagicMock), \
         patch("resend.api_key", create=True), \
         patch(
             "app.services.email_service.email_service.send",
             new_callable=MagicMock,
         ):
        yield


@pytest.fixture
def shape(db, make_space, make_user):
    owner = make_user(role="creator", name="Ada Owner")
    space = make_space(creator=owner, name="EMBODY", is_public=False)
    _membership(db, user=owner, space=space, role=SpaceRole.creator)
    asker = make_user(name="Rosalind Asking")
    return SimpleNamespace(space=space, owner=owner, asker=asker)


# ---------------------------------------------------------------------------
# §2
# ---------------------------------------------------------------------------


class TestTheRequestIsDeliverable:
    def test_the_event_is_live(self):
        assert is_event_live(EVENT) is True

    def test_a_resolver_is_registered(self):
        from app.comms.routing.resolver import get_resolver_for

        assert get_resolver_for(EVENT) is not None

    @pytest.mark.parametrize(
        "channel", [CHANNEL_EMAIL_TRANSACTIONAL, CHANNEL_IN_APP],
    )
    def test_a_template_is_registered_on_each_channel(self, channel):
        from app.comms.templates.registry import get_template_for

        assert get_template_for(EVENT, channel) is not None


class TestTheLeaderIsActuallyNotified:
    def test_an_intent_reaches_the_owner(self, db, shape):
        event = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=datetime.utcnow(),
        )
        assert event is not None
        db.flush()
        _route(db, event.id)

        intents = _intents(db, event.id)
        assert intents, "the request was written and nobody was told"
        assert {i.recipient_user_id for i in intents} == {shape.owner.id}

    def test_both_channels_are_produced(self, db, shape):
        event = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=datetime.utcnow(),
        )
        db.flush()
        _route(db, event.id)

        channels = {i.channel for i in _intents(db, event.id)}
        assert CHANNEL_EMAIL_TRANSACTIONAL in channels
        assert CHANNEL_IN_APP in channels

    def test_the_notification_says_who_and_where(self, db, shape):
        event = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=datetime.utcnow(),
        )
        db.flush()
        _route(db, event.id)

        emails = [
            i for i in _intents(db, event.id)
            if i.channel == CHANNEL_EMAIL_TRANSACTIONAL
        ]
        assert emails
        subject = emails[0].payload_subject or ""
        assert "Rosalind Asking" in subject
        assert "EMBODY" in subject

    def test_it_links_to_the_queue_it_is_about(self, db, shape):
        """The approve and decline controls live on the same People
        page as the request list, so the link reaches the surface where
        the leader can actually answer."""
        event = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=datetime.utcnow(),
        )
        assert "/creator-studio/people" in event.payload["people_url"]

    def test_the_requester_is_never_a_recipient(self, db, shape):
        event = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=datetime.utcnow(),
        )
        db.flush()
        _route(db, event.id)

        assert shape.asker.id not in {
            i.recipient_user_id for i in _intents(db, event.id)
        }


class TestDuplicateRequests:
    def test_the_same_request_notifies_once(self, db, shape):
        at = datetime.utcnow()
        first = emit_access_request_received(
            db, space=shape.space, requester=shape.asker, requested_at=at,
        )
        db.flush()
        second = emit_access_request_received(
            db, space=shape.space, requester=shape.asker, requested_at=at,
        )
        db.flush()

        assert first is not None
        assert second is None or second.id == first.id
        rows = (
            db.query(CommunicationEvent)
            .filter(
                CommunicationEvent.event_type == EVENT,
                CommunicationEvent.dedupe_key == dedupe_key_for(
                    shape.space.id, shape.asker.id, at,
                ),
            )
            .all()
        )
        assert len(rows) == 1

    def test_a_genuine_re_request_notifies_again(self, db, shape):
        """The difference from a join, and deliberate. A declined
        request may be made again, and after an approval has been spent
        on an admission the person has since left, asking again is how
        they come back. Both are new requests. The key carries the
        request's ``created_at``, which the re-request path rewrites."""
        first_at = datetime.utcnow()
        later_at = first_at + timedelta(days=30)

        a = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=first_at,
        )
        db.flush()
        b = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=later_at,
        )
        db.flush()

        assert a is not None and b is not None
        assert a.id != b.id


class TestWhatIsNotDisclosed:
    def test_the_requesters_own_words_are_not_emailed(self, db, shape):
        """Carried on the payload so a later stage can use it, and
        deliberately not rendered: member-authored text of unbounded
        length bound for an email, which the leader reads on the queue
        where they are about to act on it anyway."""
        event = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=datetime.utcnow(),
            message="please let me in, I am a bot " * 200,
        )
        db.flush()
        _route(db, event.id)

        assert event.payload["requester_message"].startswith("please let me in")
        for intent in _intents(db, event.id):
            blob = (
                (intent.payload_subject or "")
                + (intent.payload_body_text or "")
                + (intent.payload_body_html or "")
            )
            assert "I am a bot" not in blob

    def test_no_email_address_is_disclosed(self, db, shape):
        """A leader has not yet agreed to admit this person. Nothing
        about them travels beyond the name they chose to show."""
        event = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=datetime.utcnow(),
        )
        db.flush()
        _route(db, event.id)

        for intent in _intents(db, event.id):
            blob = (
                (intent.payload_subject or "")
                + (intent.payload_body_text or "")
                + (intent.payload_body_html or "")
            )
            assert shape.asker.email not in blob


class TestWhenNobodyIsTold:
    def test_the_owner_asking_about_their_own_collective(self, db, shape):
        assert emit_access_request_received(
            db, space=shape.space, requester=shape.owner,
            requested_at=datetime.utcnow(),
        ) is None

    def test_a_collective_with_no_reachable_leader(
        self, db, make_space, make_user,
    ):
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        space.creator_id = None
        db.flush()

        assert emit_access_request_received(
            db, space=space, requester=make_user(),
            requested_at=datetime.utcnow(),
        ) is None

    def test_an_additional_creator_also_hears(self, db, shape, make_user):
        """The people who can approve or decline — not the owner alone.
        An access request is community work, and a co-creator is
        expected to act on it."""
        second = make_user(role="creator", name="Second Leader")
        _membership(db, user=second, space=shape.space, role=SpaceRole.creator)

        event = emit_access_request_received(
            db, space=shape.space, requester=shape.asker,
            requested_at=datetime.utcnow(),
        )
        db.flush()
        _route(db, event.id)

        assert {i.recipient_user_id for i in _intents(db, event.id)} == {
            shape.owner.id, second.id,
        }


# ---------------------------------------------------------------------------
# §3 — the booking trigger
# ---------------------------------------------------------------------------


class TestTheBookingNotificationReachesTheOwner:
    def test_an_owner_with_no_membership_row_is_still_notified(
        self, db, make_space, make_user,
    ):
        """The defect, stated as behaviour. Reading ``SpaceMembership``
        alone returned nothing here, so the Collective's owner was told
        nothing about a booking on their own Gathering."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)   # no membership row at all
        booker = make_user()

        assert collective_caretakers(
            db, space.id, exclude_user_id=booker.id,
        ) == [owner.id]

    def test_a_moderator_still_receives_it(
        self, db, make_space, make_user,
    ):
        """Unchanged, and deliberately so. A moderator received this
        notification before the fix. Widening a broken recipient rule
        is a correction; narrowing a working one is a product decision,
        and this change does not make it."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        mod = make_user()
        _membership(db, user=mod, space=space, role=SpaceRole.moderator)
        booker = make_user()

        recipients = collective_caretakers(
            db, space.id, exclude_user_id=booker.id,
        )
        assert set(recipients) == {owner.id, mod.id}

    def test_the_booker_is_excluded_even_when_they_are_a_leader(
        self, db, make_space, make_user,
    ):
        """A creator booking onto their own Gathering does not need
        telling they did."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        _membership(db, user=owner, space=space, role=SpaceRole.creator)

        assert collective_caretakers(
            db, space.id, exclude_user_id=owner.id,
        ) == []

    def test_the_owner_is_not_notified_twice(self, db, make_space, make_user):
        """Owner-by-``creator_id`` and owner-by-membership are the same
        person. The shared helper deduplicates, so the ordinary
        auto-created owner membership does not double the notification."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        _membership(db, user=owner, space=space, role=SpaceRole.creator)

        assert collective_caretakers(db, space.id) == [owner.id]

    def test_a_removed_caretaker_is_not_notified(
        self, db, make_space, make_user,
    ):
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        former = make_user()
        _membership(
            db, user=former, space=space, role=SpaceRole.moderator,
            status=SpaceMembershipStatus.removed,
        )

        assert former.id not in collective_caretakers(db, space.id)

    def test_a_learner_is_never_notified(self, db, make_space, make_user):
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        learner = make_user()
        _membership(db, user=learner, space=space, role=SpaceRole.learner)

        assert learner.id not in collective_caretakers(db, space.id)


# ---------------------------------------------------------------------------
# §1 (Stage 1 review) — recipients match the permission model, not role names
# ---------------------------------------------------------------------------


class TestBookingRecipientsMatchWhoCanManageBookings:
    """The review asked for the permission model to be verified rather
    than role names trusted. So this asserts the two agree directly.

    All four booking-management endpoints in Creator Studio guard with
    ``_get_managed_space``:

        GET    /spaces/{slug}/events/{id}/bookings
        POST   /spaces/{slug}/events/{id}/bookings/manual
        POST   /spaces/{slug}/events/{id}/bookings/{bid}/cancel
        PATCH  /spaces/{slug}/events/{id}/bookings/{bid}/attendance

    ``collective_caretakers`` must resolve to exactly the people that
    predicate admits — no narrower (a legitimate Gathering manager
    would stop being told about bookings they can act on) and no wider
    (a notification is not a grant, but a recipient list that exceeds
    the permission is how one starts looking like one).

    Asserted by *running* ``_get_managed_space`` against each person
    rather than by re-reading its role list, so a change to the
    predicate fails this file.
    """

    def _may_manage(self, db, space, user) -> bool:
        from fastapi import HTTPException

        from app.creator.routes import _get_managed_space

        try:
            _get_managed_space(space.slug, user, db)
            return True
        except HTTPException:
            return False

    @pytest.fixture
    def cast(self, db, make_space, make_user):
        owner = make_user(role="creator", name="Ada Owner")
        space = make_space(creator=owner)
        people = {"owner": owner}
        for name, role in (
            ("co_creator", SpaceRole.creator),
            ("moderator", SpaceRole.moderator),
            ("learner", SpaceRole.learner),
        ):
            person = make_user(name=name)
            _membership(db, user=person, space=space, role=role)
            people[name] = person
        people["stranger"] = make_user(name="stranger")
        db.flush()
        return SimpleNamespace(space=space, **people)

    def test_the_two_sets_are_identical(self, db, cast):
        everybody = [
            cast.owner, cast.co_creator, cast.moderator,
            cast.learner, cast.stranger,
        ]
        may_manage = {
            p.id for p in everybody if self._may_manage(db, cast.space, p)
        }
        notified = set(collective_caretakers(db, cast.space.id))

        assert notified == may_manage, (
            "the booking notification and the booking management "
            "permission disagree"
        )

    def test_a_moderator_is_in_both(self, db, cast):
        """Preserved deliberately. A moderator can open the bookings
        list, take a manual booking, cancel one and mark attendance —
        so a moderator is a Gathering manager on the existing model,
        and removing their notification would leave them managing
        bookings they are no longer told about.

        This is preservation, not a grant: the permission already
        existed and is unchanged by this workstream."""
        assert self._may_manage(db, cast.space, cast.moderator)
        assert cast.moderator.id in collective_caretakers(db, cast.space.id)

    def test_the_owner_is_in_both_without_a_membership_row(
        self, db, make_space, make_user,
    ):
        """``_get_managed_space`` tests ``Space.creator_id`` before it
        looks at membership at all. The notification did not, which is
        the whole defect."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)   # no membership row
        db.flush()

        assert self._may_manage(db, space, owner)
        assert collective_caretakers(db, space.id) == [owner.id]

    def test_nobody_gains_access_from_being_notified(self, db, cast):
        """The other direction of the same rule, stated as a test: a
        learner and a stranger are in neither set. Widening the
        notification must not widen the permission, and the only way to
        be sure is to check the permission afterwards."""
        for person in (cast.learner, cast.stranger):
            assert not self._may_manage(db, cast.space, person)
            assert person.id not in collective_caretakers(db, cast.space.id)
