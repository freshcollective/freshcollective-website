"""Stage 1 §1 — the creator hears that somebody joined.

The gap this closes
-------------------
A genuine EMBODY member joined on 1 January 2027 and the creator was
told nothing. ``collective.membership.joined`` existed in the registry
and was blocked four independent ways at once:

1. ``PRIORITY_SILENT`` — the registry's own note said it existed "for
   the activity record rather than for mail";
2. no recipient resolver — so even routed it resolved to nobody;
3. no template on any channel;
4. its topic, ``collective_updates``, was absent from
   ``comms_live_topics``, so ``schedule_routing_if_needed`` returned
   early.

Any one of the four would have been enough. Behind all four sat the
architectural assumption that a creator learns of new members through
sales — which is true of a paid Collective and says nothing at all
about a free-to-join one. EMBODY is free to join.

What is asserted here
---------------------
Behaviour through the real routing layer, to the
``communication_intents`` rows, using the SAVEPOINT-scoped harness
``test_creator_purchase_notification_routing.py`` established. A test
that stops at the ``communication_events`` row would have passed
throughout the period the notification did not exist — that is exactly
the mistake the purchase-notification file was written to correct, and
it is not repeated here.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_member_joined_notification.py
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import app.models.community_care  # noqa: F401 — relationship bootstrap
import app.main  # noqa: F401 — bootstraps registries + providers
from app.comms.categories import CHANNEL_EMAIL_TRANSACTIONAL, CHANNEL_IN_APP
from app.comms.models import CommunicationEvent, CommunicationIntent
from app.comms.recipients import (
    collective_financial_recipients,
    collective_leaders,
)
from app.comms.rollout import _route_event_bg, is_event_live
from app.models.platform import (
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)
from app.services.collective_member_joined_emit import (
    EVENT_TYPE,
    dedupe_key_for,
    emit_member_joined,
)

EVENT = EVENT_TYPE


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _membership(db, *, user, space, role, status=None):
    row = SpaceMembership(
        id=_uid("sm"),
        user_id=user.id,
        space_id=space.id,
        role=role,
        status=status or SpaceMembershipStatus.active,
    )
    db.add(row)
    db.flush()
    return row


# ---------------------------------------------------------------------------
# Routing harness — mirrors test_creator_purchase_notification_routing.py
# ---------------------------------------------------------------------------


class _NoClose:
    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def close(self):
        pass


def _routing_against_test_session(db):
    from app.comms.providers import get as _get_provider

    inapp = _get_provider("in_app")

    class _Ctx:
        def __enter__(self):
            self._original = inapp._session_factory
            inapp._session_factory = lambda: _NoClose(db)
            self._patch = patch(
                "app.comms.rollout.SessionLocal",
                return_value=_NoClose(db),
            )
            self._patch.start()
            return self

        def __exit__(self, *exc):
            self._patch.stop()
            inapp._session_factory = self._original
            return False

    return _Ctx()


def _route(db, event_id: str) -> None:
    with _routing_against_test_session(db):
        _route_event_bg(event_id, "live")


def _intents(db, event_id: str) -> list[CommunicationIntent]:
    return (
        db.query(CommunicationIntent)
        .filter(CommunicationIntent.event_id == event_id)
        .all()
    )


@pytest.fixture(autouse=True)
def _no_real_email():
    with patch("resend.Emails.send", new_callable=MagicMock) as sdk, \
         patch("resend.api_key", create=True), \
         patch(
             "app.services.email_service.email_service.send",
             new_callable=MagicMock,
         ):
        yield sdk


@pytest.fixture
def shape(db, make_space, make_user):
    """EMBODY's shape: an owner who joined their own Collective, and a
    learner who just arrived."""
    owner = make_user(role="creator", name="Ada Owner")
    space = make_space(creator=owner, name="EMBODY")
    _membership(db, user=owner, space=space, role=SpaceRole.creator)
    joiner = make_user(name="Rosalind Newcomer")
    return SimpleNamespace(space=space, owner=owner, joiner=joiner)


# ---------------------------------------------------------------------------
# The four blocks, each asserted as removed
# ---------------------------------------------------------------------------


class TestTheEventCanNowBeDelivered:
    def test_the_event_is_live(self):
        """Topic activation and priority together. ``is_event_live`` is
        the gate ``schedule_routing_if_needed`` consults, so this is the
        honest form of 'the topic was turned on' — not a string check
        against the settings value."""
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


# ---------------------------------------------------------------------------
# End to end — the assertion the earlier tests did not make
# ---------------------------------------------------------------------------


class TestTheCreatorIsActuallyNotified:
    def test_an_intent_reaches_the_owner(self, db, shape):
        event = emit_member_joined(
            db, space=shape.space, member=shape.joiner,
            join_source="joined",
        )
        assert event is not None, "no event was emitted"
        db.flush()
        _route(db, event.id)

        intents = _intents(db, event.id)
        assert intents, (
            "the event was written and nothing was ever sent — the exact "
            "shape of the EMBODY failure"
        )
        assert {i.recipient_user_id for i in intents} == {shape.owner.id}

    def test_both_channels_are_produced(self, db, shape):
        event = emit_member_joined(
            db, space=shape.space, member=shape.joiner,
            join_source="joined",
        )
        db.flush()
        _route(db, event.id)

        channels = {i.channel for i in _intents(db, event.id)}
        assert CHANNEL_EMAIL_TRANSACTIONAL in channels
        assert CHANNEL_IN_APP in channels

    def test_the_joining_member_is_never_a_recipient(self, db, shape):
        """They know. They did it."""
        event = emit_member_joined(
            db, space=shape.space, member=shape.joiner,
            join_source="joined",
        )
        db.flush()
        _route(db, event.id)

        assert shape.joiner.id not in {
            i.recipient_user_id for i in _intents(db, event.id)
        }

    def test_the_notification_names_the_member_and_the_collective(
        self, db, shape,
    ):
        event = emit_member_joined(
            db, space=shape.space, member=shape.joiner,
            join_source="joined",
        )
        db.flush()
        _route(db, event.id)

        emails = [
            i for i in _intents(db, event.id)
            if i.channel == CHANNEL_EMAIL_TRANSACTIONAL
        ]
        assert emails
        subject = emails[0].payload_subject or ""
        assert "Rosalind Newcomer" in subject
        assert "EMBODY" in subject

    def test_it_links_to_the_people_surface(self, db, shape):
        """A creator's first question is who arrived. The link has to
        reach the surface that answers it — and has to exist, because a
        notification whose link 404s is worse than none."""
        event = emit_member_joined(
            db, space=shape.space, member=shape.joiner,
            join_source="joined",
        )
        assert "/creator-studio/people" in event.payload["people_url"]


# ---------------------------------------------------------------------------
# Exactly once
# ---------------------------------------------------------------------------


class TestExactlyOnce:
    def test_a_second_join_produces_no_second_notification(self, db, shape):
        first = emit_member_joined(
            db, space=shape.space, member=shape.joiner, join_source="joined",
        )
        db.flush()
        second = emit_member_joined(
            db, space=shape.space, member=shape.joiner, join_source="joined",
        )
        db.flush()

        assert first is not None
        assert second is None or second.id == first.id
        rows = (
            db.query(CommunicationEvent)
            .filter(
                CommunicationEvent.event_type == EVENT,
                CommunicationEvent.dedupe_key == dedupe_key_for(
                    shape.space.id, shape.joiner.id,
                ),
            )
            .all()
        )
        assert len(rows) == 1

    def test_a_different_member_is_its_own_notification(self, db, shape, make_user):
        other = make_user(name="Second Newcomer")
        a = emit_member_joined(
            db, space=shape.space, member=shape.joiner, join_source="joined",
        )
        db.flush()
        b = emit_member_joined(
            db, space=shape.space, member=other, join_source="joined",
        )
        db.flush()

        assert a is not None and b is not None
        assert a.id != b.id


# ---------------------------------------------------------------------------
# What does not notify
# ---------------------------------------------------------------------------


class TestWhatDoesNotNotify:
    @pytest.mark.parametrize("source", ["creator_owner", "auto_role"])
    def test_a_membership_that_is_not_somebody_joining(self, db, shape, source):
        assert emit_member_joined(
            db, space=shape.space, member=shape.joiner, join_source=source,
        ) is None

    @pytest.mark.parametrize("source", ["purchase", "ticket_purchase"])
    def test_a_purchase_is_reported_by_the_purchase_notification(
        self, db, shape, source,
    ):
        """Not silence — ``collective.purchase.received`` covers it. The
        duplication is what is refused."""
        assert emit_member_joined(
            db, space=shape.space, member=shape.joiner, join_source=source,
        ) is None

    def test_the_owner_joining_their_own_collective(self, db, shape):
        assert emit_member_joined(
            db, space=shape.space, member=shape.owner, join_source="joined",
        ) is None

    def test_a_collective_with_no_reachable_leader(
        self, db, make_space, make_user,
    ):
        """An event nobody can receive is not written at all — a row with
        no intents reads as a delivery failure, which is a different and
        worse problem to debug."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        space.creator_id = None
        db.flush()
        joiner = make_user()

        assert emit_member_joined(
            db, space=space, member=joiner, join_source="joined",
        ) is None

    def test_a_paid_membership_is_not_suppressed_as_a_purchase(
        self, db, shape,
    ):
        """The one case the source cannot classify.
        ``ensure_membership_for_purchase`` writes ``source="purchase"``
        for paid Collective membership, which fires no leader
        notification at all — ``collective.membership.purchased``
        resolves to the member alone. The call site says so explicitly
        rather than the exclusion set being loosened for everybody."""
        event = emit_member_joined(
            db, space=shape.space, member=shape.joiner,
            join_source="purchase", announced_by_purchase=False,
        )
        assert event is not None

    @pytest.mark.parametrize("source", ["creator_owner", "auto_role"])
    def test_the_override_cannot_reach_a_non_join(self, db, shape, source):
        """``announced_by_purchase`` is about whether somebody else
        already said it, never about what the membership is. An owner is
        not a guest in their own Collective on any path."""
        assert emit_member_joined(
            db, space=shape.space, member=shape.joiner,
            join_source=source, announced_by_purchase=False,
        ) is None


# ---------------------------------------------------------------------------
# §3/§4 — the two recipient rules, asserted apart
# ---------------------------------------------------------------------------


class TestTheTwoAudiences:
    def test_community_awareness_includes_an_additional_creator(
        self, db, shape, make_user,
    ):
        second = make_user(role="creator", name="Second Leader")
        _membership(db, user=second, space=shape.space, role=SpaceRole.creator)

        leaders = collective_leaders(db, shape.space.id)
        assert set(leaders) == {shape.owner.id, second.id}

    def test_the_owner_comes_first(self, db, shape, make_user):
        """A single-recipient caller must get the person who runs the
        Collective, not whichever membership row the database returned
        first."""
        second = make_user(role="creator")
        _membership(db, user=second, space=shape.space, role=SpaceRole.creator)

        assert collective_leaders(db, shape.space.id)[0] == shape.owner.id

    def test_an_owner_who_never_joined_is_still_a_leader(
        self, db, make_space, make_user,
    ):
        """The legacy shape, and the defect behind §3: reading
        ``SpaceMembership`` alone notified nobody."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)   # no membership row at all

        assert collective_leaders(db, space.id) == [owner.id]

    def test_a_moderator_hears_community_news(self, db, shape, make_user):
        """Deliberately absent. A moderator moderates; they are not the
        Collective's leadership for awareness purposes, and the same
        predicate governs the financial audience below — where including
        them would disclose money."""
        mod = make_user(name="A Moderator")
        _membership(db, user=mod, space=shape.space, role=SpaceRole.moderator)

        assert mod.id not in collective_leaders(db, shape.space.id)

    def test_money_goes_to_the_owner_alone(self, db, shape, make_user):
        """§4. ``creator.routes._resolve_owned_space_ids`` scopes every
        financial surface to ``Space.creator_id``, and
        ``docs/permissions-matrix.md:142`` records moderators as
        excluded. A notification carrying an amount must agree with the
        page it links to."""
        second = make_user(role="creator")
        _membership(db, user=second, space=shape.space, role=SpaceRole.creator)
        mod = make_user()
        _membership(db, user=mod, space=shape.space, role=SpaceRole.moderator)

        assert collective_financial_recipients(db, shape.space.id) == [
            shape.owner.id,
        ]

    def test_an_unknown_collective_resolves_to_nobody(self, db):
        """Never raises. A notification is not worth failing the action
        it describes."""
        assert collective_leaders(db, "space_does_not_exist") == []
        assert collective_financial_recipients(db, "space_does_not_exist") == []

    def test_a_removed_leader_is_not_notified(self, db, shape, make_user):
        former = make_user(role="creator")
        _membership(
            db, user=former, space=shape.space, role=SpaceRole.creator,
            status=SpaceMembershipStatus.removed,
        )

        assert former.id not in collective_leaders(db, shape.space.id)
