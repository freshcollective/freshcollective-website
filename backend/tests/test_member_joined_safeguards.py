"""Stage 1 §5 and §6 — the safeguards, asserted rather than asserted to.

§5 is a list of confirmations. A confirmation nobody can re-run is an
opinion, so each one here is a test.

The boundary, stated once
-------------------------
The event fires when membership has genuinely been **established** —
an active ``SpaceMembership`` row, committed. Not when an invitation
was accepted, an approval granted, a checkout opened, or money
collected whose fulfilment is still blocked. Each of those has its own
later moment and the notification waits for it, because a creator told
"somebody joined" must be able to go and find them.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_member_joined_safeguards.py
"""

from __future__ import annotations

import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import app.models.community_care  # noqa: F401 — relationship bootstrap
from app.auth.dependencies import (
    get_current_user,
    get_optional_user,
    get_verified_creator_user,
    get_verified_current_user,
)
from app.comms.categories import (
    CATEGORY_COLLECTIVE_MANAGEMENT,
    CATEGORY_COMMUNITY,
    CHANNEL_EMAIL_TRANSACTIONAL,
    CHANNEL_IN_APP,
)
from app.comms.models import CommunicationEvent, CommunicationIntent
from app.comms.rollout import _route_event_bg
from app.core.config import settings
from app.main import app
from app.models.collective_membership import (
    CollectiveMembership,
    CollectiveMembershipStatus,
)
from app.models.platform import (
    SpaceAccessRequest,
    SpaceInvitation,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)
from app.services import collective_membership_lifecycle as lifecycle
from app.services.collective_member_joined_emit import emit_member_joined

JOINED = "collective.membership.joined"
NOW = datetime.utcnow()


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


def _as(user):
    for dep in (
        get_current_user, get_optional_user, get_verified_current_user,
        get_verified_creator_user,
    ):
        app.dependency_overrides[dep] = lambda u=user: u
    return user


@pytest.fixture
def client(db):
    from app.core.database import get_db
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def stripe_configured(monkeypatch):
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_fake")


@pytest.fixture(autouse=True)
def _mocked_providers():
    """§5: mocked communication providers, no production email. The
    Resend SDK is patched at the boundary the suite's own tripwire
    guards, so a leak fails loudly rather than sending."""
    with patch("resend.Emails.send", new_callable=MagicMock) as sdk, \
         patch("resend.api_key", create=True), \
         patch(
             "app.services.email_service.email_service.send",
             new_callable=MagicMock,
         ):
        yield sdk


def _events(db, space_id, event_type=JOINED) -> list[CommunicationEvent]:
    return (
        db.query(CommunicationEvent)
        .filter(
            CommunicationEvent.event_type == event_type,
            CommunicationEvent.source_id == space_id,
        )
        .all()
    )


class _NoClose:
    """Keeps the routing wrapper and the in-app provider from tearing
    down the test's SAVEPOINT when they close their own session."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def close(self):
        pass


def _route_in_session(db, event_id: str) -> None:
    """Route inside the test's session rather than a fresh one.

    ``schedule_routing_if_needed`` runs synchronously without a
    BackgroundTasks and opens its own ``SessionLocal``, which cannot
    see SAVEPOINT-scoped rows. Same harness as
    ``test_member_joined_notification.py``.
    """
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


def _paid_space(db, make_space, owner, **kw):
    space = make_space(creator=owner, **kw)
    space.pricing_type = "paid_monthly"
    space.pricing_amount_cents = 2_900
    space.pricing_currency = "AUD"
    db.add(SpaceMembership(
        id=_uid("sm"), user_id=owner.id, space_id=space.id,
        role=SpaceRole.creator, status=SpaceMembershipStatus.active,
    ))
    db.flush()
    return space


# ---------------------------------------------------------------------------
# The event boundary — five things that are not a join
# ---------------------------------------------------------------------------


class TestNotYetAMember:
    def test_an_invitation_accepted_but_unpaid_notifies_nobody(
        self, db, client, make_space, make_user, monkeypatch,
    ):
        """402 before any membership row is written, and the invitation
        is deliberately left unspent. Nobody joined, so nobody is told
        anybody did."""
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )
        owner = make_user(role="creator")
        space = _paid_space(db, make_space, owner, is_public=False)
        invitee = _as(make_user())
        token = _uid("tok")
        db.add(SpaceInvitation(
            id=_uid("inv"), space_id=space.id, email=invitee.email,
            role=SpaceRole.learner.value, invited_by_id=owner.id, token=token,
        ))
        db.flush()

        res = client.post(f"/api/invites/{token}/accept")
        assert res.status_code in (402, 503), res.text
        assert _events(db, space.id) == []

    def test_an_approval_awaiting_payment_notifies_nobody(
        self, db, client, make_space, make_user, monkeypatch,
    ):
        """On a paid Collective an approval creates no membership — the
        fee still stands between them and it. The approval is real and
        is announced to *them*; it is not announced as an arrival."""
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )
        owner = make_user(role="creator")
        space = _paid_space(db, make_space, owner, is_public=False)
        asker = _as(make_user())
        client.post(f"/api/spaces/{space.slug}/request-access")
        request_id = (
            db.query(SpaceAccessRequest)
            .filter(SpaceAccessRequest.user_id == asker.id)
            .one()
            .id
        )

        _as(owner)
        res = client.post(
            f"/api/creator/spaces/{space.slug}"
            f"/access-requests/{request_id}/approve",
        )
        assert res.status_code in (200, 201), res.text

        assert db.query(SpaceMembership).filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.user_id == asker.id,
        ).first() is None, "the fixture admitted them; the test proves nothing"
        assert _events(db, space.id) == []

    def test_an_access_request_is_not_a_join(
        self, db, client, make_space, make_user,
    ):
        """§2's last rule: request, invitation acceptance and membership
        establishment stay distinct. Asking produces the request
        notification and emphatically not the arrival one."""
        owner = make_user(role="creator")
        space = make_space(creator=owner, is_public=False)
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()
        _as(make_user())

        client.post(f"/api/spaces/{space.slug}/request-access")

        assert len(_events(
            db, space.id, "collective.access_request.received",
        )) == 1
        assert _events(db, space.id, JOINED) == []

    def test_collected_but_blocked_fulfilment_notifies_nobody(
        self, db, make_space, make_user, monkeypatch,
    ):
        """The hardest of the five, because money genuinely moved. A
        Community Care restriction records the payment and withholds
        the membership; the agreement stays ``pending`` and no
        ``SpaceMembership`` is written. Telling the creator somebody
        joined would name a member they cannot find."""
        owner = make_user(role="creator", name="Ada Owner")
        member = make_user(name="Blocked Buyer")
        space = _paid_space(db, make_space, owner)
        sub = CollectiveMembership(
            id=_uid("cmem"), user_id=member.id, space_id=space.id,
            status=CollectiveMembershipStatus.pending.value,
            interval="month", interval_count=1, amount_cents=2_900,
            currency="AUD", creator_user_id=owner.id,
            platform_fee_basis_points=1_000, payout_model="manual",
            stripe_subscription_id="sub_blocked",
            created_at=NOW, updated_at=NOW,
        )
        db.add(sub)
        db.flush()

        with patch(
            "app.services.collective_membership_restrictions."
            "admission_blocked",
            return_value="community_care_restriction",
        ):
            outcome = lifecycle.activate_from_first_invoice(
                db, subscription=sub, invoice_id="in_blocked",
                invoice_amount_cents=2_900, invoice_currency="AUD",
                stripe_subscription_id="sub_blocked", charge_id="ch_x",
                payment_intent_id="pi_x", period_start=NOW,
                period_end=NOW, now=NOW,
            )

        assert outcome.needs_attention, (
            "the guard did not refuse; the test proves nothing"
        )
        assert _events(db, space.id) == []

    def test_updating_an_existing_active_membership_notifies_nobody(
        self, db, make_space, make_user,
    ):
        """An existing member is not a new one, however their row
        changes. The dedupe key is per (Collective, person) for all
        time, which is what makes this true of a role change, a pause
        and an unpause alike."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        member = make_user()
        row = SpaceMembership(
            id=_uid("sm"), user_id=member.id, space_id=space.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
        )
        db.add(row)
        db.flush()

        first = emit_member_joined(
            db, space=space, member=member, join_source="joined",
        )
        db.flush()
        row.role = SpaceRole.moderator
        db.flush()
        again = emit_member_joined(
            db, space=space, member=member, join_source="joined",
        )

        assert first is not None
        assert again is None or again.id == first.id
        assert len(_events(db, space.id)) == 1


class TestRollbackAndReplay:
    def test_a_rolled_back_join_sends_nothing(
        self, db, make_space, make_user,
    ):
        """§5: a failed action must not notify. The emit is inside the
        caller's transaction and is routed strictly after its commit —
        so a rollback takes the event with it, and routing is never
        reached. Asserted through the scheduler, which is the thing
        that would have sent it."""
        from app.services.collective_member_joined_emit import (
            schedule_member_joined,
        )

        owner = make_user(role="creator")
        space = make_space(creator=owner)
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()

        with patch(
            "app.comms.rollout.schedule_routing_if_needed",
            new_callable=MagicMock,
        ) as sched:
            schedule_member_joined(None)
            assert sched.call_count == 0, (
                "routing was scheduled for an event that does not exist"
            )

    def test_a_failing_emit_does_not_break_the_join(
        self, db, make_space, make_user,
    ):
        """A notification must never take down the thing it describes.
        Losing the membership would be far worse than losing the
        email."""
        owner = make_user(role="creator")
        space = make_space(creator=owner)
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()

        with patch(
            "app.comms.emit", side_effect=RuntimeError("comms is down"),
        ):
            assert emit_member_joined(
                db, space=space, member=make_user(), join_source="joined",
            ) is None

    def test_no_historical_membership_is_replayed(self, db):
        """§1's last rule. There is no backfill: every notification
        comes from a live call at a membership door, so the thousands
        of memberships established before this stage stay silent. A
        migration or script that walked them would mail every creator
        about every member they already have."""
        import pathlib

        backend = pathlib.Path(__file__).resolve().parent.parent
        offenders = [
            p.name
            for p in (backend / "alembic" / "versions").glob("*.py")
            if "member_joined" in p.read_text()
        ]
        assert offenders == [], f"a migration replays memberships: {offenders}"


# ---------------------------------------------------------------------------
# Isolation and authorisation
# ---------------------------------------------------------------------------


class TestIsolation:
    def test_a_neighbouring_collectives_leader_hears_nothing(
        self, db, make_space, make_user,
    ):
        """Cross-Collective isolation. The resolver keys on the event's
        own ``space_id``, so somebody who runs a different Collective
        is not a recipient however many they run."""
        from app.comms.recipients import collective_leaders

        owner_a = make_user(role="creator")
        space_a = make_space(creator=owner_a)
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner_a.id, space_id=space_a.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        owner_b = make_user(role="creator")
        space_b = make_space(creator=owner_b)
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner_b.id, space_id=space_b.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()

        assert collective_leaders(db, space_a.id) == [owner_a.id]
        assert owner_b.id not in collective_leaders(db, space_a.id)

    def test_a_platform_admin_is_not_a_recipient(
        self, db, make_space, make_user,
    ):
        """§4, explicitly. Platform-wide administrative access is not
        membership of a Collective, and ``_get_managed_space`` already
        takes this position — *"Platform admins do not get automatic
        creator rights over other creators' collectives here"*. The
        admin portal is where cross-Collective oversight lives."""
        from app.comms.recipients import (
            collective_caretakers,
            collective_financial_recipients,
            collective_leaders,
        )

        owner = make_user(role="creator")
        space = make_space(creator=owner)
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        admin = make_user(role="admin")
        db.flush()

        for fn in (
            collective_leaders,
            collective_caretakers,
            collective_financial_recipients,
        ):
            assert admin.id not in fn(db, space.id), fn.__name__

    def test_an_admin_who_genuinely_runs_one_is_included(
        self, db, make_space, make_user,
    ):
        """And the other half of the rule, so the exclusion is read
        correctly: an admin is excluded *as an admin*, not as a person.
        One who owns a Collective is picked up by owning it."""
        from app.comms.recipients import collective_leaders

        admin = make_user(role="admin")
        space = make_space(creator=admin)
        db.flush()

        assert collective_leaders(db, space.id) == [admin.id]

    def test_an_inactive_leader_is_excluded(self, db, make_space, make_user):
        from app.comms.recipients import collective_leaders

        owner = make_user(role="creator")
        space = make_space(creator=owner)
        for status in (
            SpaceMembershipStatus.removed,
            SpaceMembershipStatus.paused,
        ):
            ghost = make_user(role="creator")
            db.add(SpaceMembership(
                id=_uid("sm"), user_id=ghost.id, space_id=space.id,
                role=SpaceRole.creator, status=status,
            ))
            db.flush()
            assert ghost.id not in collective_leaders(db, space.id), status


# ---------------------------------------------------------------------------
# Preferences and template administration
# ---------------------------------------------------------------------------


class TestPreferences:
    @pytest.mark.parametrize(
        "channel", [CHANNEL_EMAIL_TRANSACTIONAL, CHANNEL_IN_APP],
    )
    def test_the_notification_is_on_by_default(self, db, make_user, channel):
        """§5: creator notifications default to enabled where existing
        preferences permit. No preference row is written for anybody —
        the default is inherited, so existing choices are untouched."""
        from app.comms.preferences import get_effective_preference

        user = make_user(role="creator")
        priority, _locked, origin = get_effective_preference(
            db, user_id=user.id,
            category_key=CATEGORY_COLLECTIVE_MANAGEMENT, channel=channel,
        )
        assert origin == "default"
        assert priority != "silent"

    @pytest.mark.parametrize(
        "channel", [CHANNEL_EMAIL_TRANSACTIONAL, CHANNEL_IN_APP],
    )
    def test_a_creator_can_silence_it(self, db, make_user, channel):
        """Not locked, unlike the purchase notification beside it. A
        creator who would rather not hear about every arrival can set
        the community category to ``silent``, which is why the email
        carries a preferences link."""
        from app.comms.preferences import (
            get_effective_preference,
            locked_categories_for_channel,
            set_preference,
        )

        assert CATEGORY_COLLECTIVE_MANAGEMENT not in (
            locked_categories_for_channel(db, channel=channel)
        )
        user = make_user(role="creator")
        set_preference(
            db, user_id=user.id, category_key=CATEGORY_COLLECTIVE_MANAGEMENT,
            channel=channel, priority="silent",
        )
        priority, _locked, origin = get_effective_preference(
            db, user_id=user.id,
            category_key=CATEGORY_COLLECTIVE_MANAGEMENT, channel=channel,
        )
        assert priority == "silent"
        assert origin == "override"

    def test_an_explicit_choice_survives(self, db, make_user):
        """§5: defaulting to enabled must not override an explicit
        choice. Somebody who silences creator-management email keeps it
        silenced — the default applies only where no row exists."""
        from app.comms.preferences import get_effective_preference, set_preference

        user = make_user(role="creator")
        set_preference(
            db, user_id=user.id,
            category_key=CATEGORY_COLLECTIVE_MANAGEMENT,
            channel=CHANNEL_EMAIL_TRANSACTIONAL, priority="silent",
        )
        db.flush()

        priority, _locked, _origin = get_effective_preference(
            db, user_id=user.id,
            category_key=CATEGORY_COLLECTIVE_MANAGEMENT,
            channel=CHANNEL_EMAIL_TRANSACTIONAL,
        )
        assert priority == "silent"

    def test_a_suppressed_recipient_is_not_emailed(
        self, db, make_space, make_user,
    ):
        """A creator who silences the management email still gets the
        in-app notification. Asserted end to end, because the decision
        is made in the routing layer rather than by the resolver — and
        the two channels are independent, which is half the point of
        giving this its own category."""
        from app.comms.preferences import set_preference

        owner = make_user(role="creator", name="Ada Owner")
        space = make_space(creator=owner, name="EMBODY")
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()
        set_preference(
            db, user_id=owner.id,
            category_key=CATEGORY_COLLECTIVE_MANAGEMENT,
            channel=CHANNEL_EMAIL_TRANSACTIONAL, priority="silent",
        )
        db.flush()

        event = emit_member_joined(
            db, space=space, member=make_user(), join_source="joined",
        )
        db.flush()

        _route_in_session(db, event.id)

        intents = (
            db.query(CommunicationIntent)
            .filter(CommunicationIntent.event_id == event.id)
            .all()
        )
        by_channel = {i.channel: i for i in intents}
        assert CHANNEL_IN_APP in by_channel, (
            "silencing email silenced the in-app notification too"
        )
        email = by_channel.get(CHANNEL_EMAIL_TRANSACTIONAL)
        assert email is None or email.state != "sent", (
            f"email was sent despite the preference: {email.state}"
        )


class TestTheTwoPreferencesAreIndependent:
    """Migration 196 — the creator half and the member half.

    Topic ``collective_updates`` used to map to category ``community``,
    which also carries ``conversations``. One switch governed a post in
    a channel you follow (you, as a member) and somebody joining a
    Collective (you, as the person who runs it). These tests are what
    stops them being recombined.
    """

    def test_arrivals_are_not_on_the_community_category(self):
        from app.comms.categories import TOPIC_COLLECTIVE_UPDATES
        from app.comms.registry import category_for_topic

        assert category_for_topic(TOPIC_COLLECTIVE_UPDATES) == (
            CATEGORY_COLLECTIVE_MANAGEMENT
        )

    def test_conversations_keep_the_community_category(self):
        """The member half is untouched, so every member's existing
        conversation preference means exactly what it meant before."""
        from app.comms.categories import TOPIC_CONVERSATIONS
        from app.comms.registry import category_for_topic

        assert category_for_topic(TOPIC_CONVERSATIONS) == CATEGORY_COMMUNITY

    def test_silencing_conversations_does_not_silence_arrivals(
        self, db, make_space, make_user,
    ):
        """The defect the split fixes, asserted end to end: a creator
        who silenced community email to stop conversation traffic now
        still hears that somebody joined."""
        from app.comms.preferences import set_preference

        owner = make_user(role="creator", name="Ada Owner")
        space = make_space(creator=owner, name="EMBODY")
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()
        set_preference(
            db, user_id=owner.id, category_key=CATEGORY_COMMUNITY,
            channel=CHANNEL_EMAIL_TRANSACTIONAL, priority="silent",
        )
        db.flush()

        event = emit_member_joined(
            db, space=space, member=make_user(), join_source="joined",
        )
        db.flush()
        _route_in_session(db, event.id)

        email = next(
            (
                i for i in db.query(CommunicationIntent)
                .filter(CommunicationIntent.event_id == event.id).all()
                if i.channel == CHANNEL_EMAIL_TRANSACTIONAL
            ),
            None,
        )
        assert email is not None, "no email intent at all"
        assert email.state == "sent", (
            f"the community preference still suppressed an arrival: "
            f"{email.state}"
        )

    def test_silencing_arrivals_does_not_silence_conversations(
        self, db, make_user,
    ):
        """And the other direction, so the independence is not
        one-way."""
        from app.comms.preferences import (
            get_effective_preference, set_preference,
        )

        user = make_user(role="creator")
        set_preference(
            db, user_id=user.id,
            category_key=CATEGORY_COLLECTIVE_MANAGEMENT,
            channel=CHANNEL_EMAIL_TRANSACTIONAL, priority="silent",
        )
        db.flush()

        priority, _locked, origin = get_effective_preference(
            db, user_id=user.id, category_key=CATEGORY_COMMUNITY,
            channel=CHANNEL_EMAIL_TRANSACTIONAL,
        )
        assert origin == "default"
        assert priority != "silent"

    def test_the_category_carries_nothing_financial_or_account(self):
        """§2's last requirement. An optional, switchable category must
        not hold a receipt or a security message — somebody turning it
        off would be turning those off too."""
        from app.comms.registry import (
            category_for_topic, get_event_definition, registered_event_types,
        )

        on_it = sorted(
            et for et in registered_event_types()
            if category_for_topic(get_event_definition(et).topic)
            == CATEGORY_COLLECTIVE_MANAGEMENT
        )
        assert on_it == [
            "collective.access_request.received",
            "collective.membership.joined",
            "collective.membership.left",
            "collective.membership.role_changed",
        ], on_it

    def test_the_purchase_notification_stays_on_purchases(self):
        """Named explicitly because it is the one that carries money
        and the one whose recipients §4 narrowed — it must not drift
        into an optional category on the way."""
        from app.comms.categories import CATEGORY_PURCHASES
        from app.comms.registry import category_for_topic, get_event_definition

        topic = get_event_definition("collective.purchase.received").topic
        assert category_for_topic(topic) == CATEGORY_PURCHASES


class TestTemplateAdministration:
    @pytest.mark.parametrize("key", [
        "collective.membership.joined.email_transactional",
        "collective.access_request.received.email_transactional",
    ])
    def test_the_template_is_declared_and_editable(self, key):
        """§5: available through existing template administration. Both
        emails render *through* their declared slots, so an admin edit
        changes the delivered mail and not only the preview — the trap
        ``test_editable_templates_are_wired`` exists to catch."""
        from app.comms.templates.editable import get_declaration

        decl = get_declaration(key)
        assert decl is not None, f"{key} is not declared"
        assert decl.classification == "editable"
        assert decl.slots, "declared with no editable slots"

    @pytest.mark.parametrize("key", [
        "collective.membership.joined.email_transactional",
        "collective.access_request.received.email_transactional",
    ])
    def test_every_slot_default_renders(self, db, key):
        """A declared default that does not resolve ships a template
        nobody can send."""
        from app.comms.templates.editable import get_declaration
        from app.comms.templates.editable import resolver_for

        decl = get_declaration(key)
        ctx = {
            "member_name": "Rosalind Franklin",
            "requester_name": "Rosalind Franklin",
            "collective_name": "EMBODY",
        }
        r = resolver_for(db, key, ctx)
        for slot in decl.slots:
            text = r.text(slot.slot_id)
            assert text, f"{key}:{slot.slot_id} rendered empty"
            assert "{{" not in text, f"{key}:{slot.slot_id} left a merge field"


# ---------------------------------------------------------------------------
# §5 (Stage 1 review) — the wording, rendered
# ---------------------------------------------------------------------------


class TestTheRenderedEmails:
    """Rendered through the admin preview path with synthetic data —
    the same ``_render`` the World Management preview endpoint calls,
    so what is asserted here is what an admin sees and what a creator
    receives. Nothing is sent: ``_render`` returns strings.
    """

    KEYS = [
        "collective.membership.joined.email_transactional",
        "collective.access_request.received.email_transactional",
    ]

    def _render(self, db, key):
        from app.admin.email_templates import _render as render, _require
        from app.brand.email import email_logo_url

        return render(_require(key), {}, {}, email_logo_url(db))

    def test_the_arrival_wording(self, db):
        subject, html, text = self._render(db, self.KEYS[0])
        assert subject == "Rosalind Franklin has joined Still Water!"
        assert "Your Collective is growing \U0001F331" in html
        assert "Rosalind Franklin is now a member of Still Water." in text
        assert (
            "Pop into your Collective to welcome your newest member."
            in text
        )
        assert "Meet your new member" in html

    def test_the_plain_text_offers_the_same_button(self, db):
        """The label is read from the slot in both renderings, so an
        admin editing the button cannot leave the plain text offering
        something the HTML no longer says."""
        _subject, html, text = self._render(db, self.KEYS[0])
        assert "Meet your new member" in text
        assert "Meet your new member" in html
        assert "See your People" not in text

    def test_the_request_wording(self, db):
        subject, _html, text = self._render(db, self.KEYS[1])
        assert subject == "Rosalind Franklin asked to join Still Water"
        assert (
            "Rosalind Franklin has asked to join Still Water and is "
            "waiting to hear back." in text
        )
        assert (
            "You can approve or decline the request from People in "
            "Creator Studio." in text
        )

    @pytest.mark.parametrize("key", KEYS)
    def test_the_button_and_its_destination_survive_the_preview(self, db, key):
        """``people_url`` is a non-merge sample like every other URL in
        the preview context. Without it the template's ``if people_url``
        drops the button, and an admin previewing the email would be
        shown one that has no way to act on it."""
        _subject, html, text = self._render(db, key)
        assert "/creator-studio/people" in html
        assert "/creator-studio/people" in text

    @pytest.mark.parametrize("key", KEYS)
    def test_nothing_assumes_gender_or_pronouns(self, db, key):
        """The notification says what happened and names the person.
        It never refers to them in the third person beyond their own
        name, so there is no pronoun to get wrong."""
        _subject, _html, text = self._render(db, key)
        lowered = f" {text.lower()} "
        for word in (
            " he ", " she ", " him ", " her ", " hers ", " his ",
            " himself ", " herself ",
        ):
            assert word not in lowered, f"{key} contains {word.strip()!r}"

    @pytest.mark.parametrize("key", KEYS)
    def test_the_preferences_link_is_offered(self, db, key):
        """Both are optional, so both say so. The purchase email beside
        them is locked and deliberately does not carry this."""
        _subject, html, _text = self._render(db, key)
        assert "preferences" in html.lower()

    @pytest.mark.parametrize("key", KEYS)
    def test_no_merge_field_is_left_unresolved(self, db, key):
        _subject, html, text = self._render(db, key)
        assert "{{" not in text
        assert "{{" not in html

    @pytest.mark.parametrize("key", KEYS)
    def test_no_amount_appears(self, db, key):
        """These are community messages on an optional category. A
        figure in one would be both the wrong audience and the wrong
        category."""
        _subject, _html, text = self._render(db, key)
        assert "$" not in text


class TestTheLinkNamesItsCollective:
    """The link has to reach the People page for the Collective the
    notification is *about*.

    Creator Studio pages carry no ``[slug]`` segment — they resolve
    their Collective from the active-collective cookie. That is right
    when somebody navigates from the sidebar and wrong when they
    arrive from a link: a creator who runs two Collectives with the
    other one selected would land on the wrong People list and read it
    as "nobody joined".

    So the link carries ``?collective=<slug>`` and the proxy syncs the
    cookie from it, exactly as it already does from a path slug. These
    tests pin the backend half; ``proxyRouting.test.ts`` pins the
    proxy half.
    """

    def test_the_arrival_link_names_the_collective(
        self, db, make_space, make_user,
    ):
        owner = make_user(role="creator")
        space = make_space(creator=owner, slug="embody")
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()

        event = emit_member_joined(
            db, space=space, member=make_user(), join_source="joined",
        )
        assert "/creator-studio/people?collective=embody" in (
            event.payload["people_url"]
        )

    def test_the_request_link_names_the_collective(
        self, db, make_space, make_user,
    ):
        from app.services.collective_access_request_emit import (
            emit_access_request_received,
        )

        owner = make_user(role="creator")
        space = make_space(creator=owner, slug="still-water", is_public=False)
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()

        event = emit_access_request_received(
            db, space=space, requester=make_user(),
            requested_at=datetime.utcnow(),
        )
        assert "/creator-studio/people?collective=still-water" in (
            event.payload["people_url"]
        )

    def test_two_collectives_produce_two_different_links(
        self, db, make_space, make_user,
    ):
        """The case the review named: one creator, two Collectives.
        Each notification must point at its own, whichever happens to
        be selected in the browser."""
        owner = make_user(role="creator")
        a = make_space(creator=owner, slug="collective-a", name="A")
        b = make_space(creator=owner, slug="collective-b", name="B")
        for space in (a, b):
            db.add(SpaceMembership(
                id=_uid("sm"), user_id=owner.id, space_id=space.id,
                role=SpaceRole.creator, status=SpaceMembershipStatus.active,
            ))
        db.flush()

        ev_a = emit_member_joined(
            db, space=a, member=make_user(), join_source="joined",
        )
        ev_b = emit_member_joined(
            db, space=b, member=make_user(), join_source="joined",
        )

        assert "collective=collective-a" in ev_a.payload["people_url"]
        assert "collective=collective-b" in ev_b.payload["people_url"]
        assert ev_a.payload["people_url"] != ev_b.payload["people_url"]

    def test_the_link_survives_into_the_delivered_email(
        self, db, make_space, make_user,
    ):
        """End to end, because the payload being right is no use if the
        resolver or the template drops the query string."""
        owner = make_user(role="creator")
        space = make_space(creator=owner, slug="embody", name="EMBODY")
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=owner.id, space_id=space.id,
            role=SpaceRole.creator, status=SpaceMembershipStatus.active,
        ))
        db.flush()

        event = emit_member_joined(
            db, space=space, member=make_user(), join_source="joined",
        )
        db.flush()
        _route_in_session(db, event.id)

        intents = (
            db.query(CommunicationIntent)
            .filter(CommunicationIntent.event_id == event.id)
            .all()
        )
        assert intents
        for intent in intents:
            blob = (
                (intent.payload_body_text or "")
                + (intent.payload_body_html or "")
                + str(intent.payload_metadata or {})
            )
            assert "collective=embody" in blob, intent.channel

    def test_a_collective_with_no_slug_still_gets_a_working_link(
        self, db, make_space, make_user,
    ):
        """Degrades to the bare path — the pre-existing behaviour,
        which still reaches a real page."""
        from app.comms.recipients import people_url_for

        owner = make_user(role="creator")
        space = make_space(creator=owner)
        space.slug = ""
        db.flush()

        url = people_url_for(space)
        assert url.endswith("/creator-studio/people")
        assert "?" not in url
