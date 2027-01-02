"""Stage 1 §1 — the paid Collective's creator hears about a member too.

The case the exclusion set cannot classify
------------------------------------------
``collective_member_joined_emit`` skips ``source="purchase"``, because
when somebody buys access and becomes a member in one act the leaders
already hear ``collective.purchase.received``. Sending "new member
joined" beside "someone bought access" is duplication.

Paid **Collective membership** writes the same source — via
``membership_grant.ensure_membership_for_purchase``, whose default is
``PURCHASE_SOURCE`` — and fires **no leader notification at all**:
``collective.membership.purchased`` resolves to the member alone, and
no leader-facing membership event exists. So a paid Collective could
gain members in silence exactly as a free one did, and the source
cannot tell the two cases apart.

The activation call site states the fact explicitly instead, via
``announced_by_purchase=False``, rather than the exclusion set being
loosened for everybody.

Where this fires
----------------
``activate_from_first_invoice``, which is also where
``activate_from_one_time_payment`` delegates — so a monthly agreement
and a one-off joining fee both pass through the single emit, and
neither needed its own.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_paid_member_joined_notification.py
"""

from __future__ import annotations

import uuid
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

import app.models.community_care  # noqa: F401 — relationship bootstrap
import app.main  # noqa: F401 — bootstraps registries + providers
from app.comms.models import CommunicationEvent
from app.core.config import settings
from app.models.collective_membership import (
    CollectiveMembership,
    CollectiveMembershipStatus,
)
from app.models.platform import (
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)
from app.services import collective_membership_lifecycle as lifecycle

JOINED = "collective.membership.joined"
NOW = datetime.utcnow()


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture(autouse=True)
def stripe_configured(monkeypatch):
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_fake")


@pytest.fixture(autouse=True)
def _no_delivery():
    with patch("resend.Emails.send", new_callable=MagicMock), \
         patch("resend.api_key", create=True), \
         patch(
             "app.comms.rollout.schedule_routing_if_needed",
             new_callable=MagicMock,
         ):
        yield


@pytest.fixture
def world(db, make_user, make_space):
    creator = make_user(role="creator", name="Ada Owner")
    member = make_user(name="Rosalind Paying")
    space = make_space(creator=creator, name="EMBODY")
    space.pricing_type = "paid_monthly"
    space.pricing_amount_cents = 2_900
    space.pricing_currency = "AUD"
    db.add(SpaceMembership(
        id=_uid("sm"), user_id=creator.id, space_id=space.id,
        role=SpaceRole.creator, status=SpaceMembershipStatus.active,
    ))
    db.flush()
    return dict(creator=creator, member=member, space=space)


def _agreement(db, world, **kw):
    row = CollectiveMembership(
        id=_uid("cmem"),
        user_id=kw.pop("user", world["member"]).id,
        space_id=world["space"].id,
        status=kw.pop("status", CollectiveMembershipStatus.pending.value),
        interval="month", interval_count=1, amount_cents=2_900,
        currency="AUD", creator_user_id=world["creator"].id,
        platform_fee_basis_points=1_000, payout_model="manual",
        stripe_subscription_id=kw.pop("stripe_sub", "sub_test"),
        created_at=NOW, updated_at=NOW, **kw,
    )
    db.add(row)
    db.flush()
    return row


def _activate(db, world, sub, *, invoice_id="in_first"):
    return lifecycle.activate_from_first_invoice(
        db,
        subscription=sub,
        invoice_id=invoice_id,
        invoice_amount_cents=2_900,
        invoice_currency="AUD",
        stripe_subscription_id=sub.stripe_subscription_id,
        charge_id="ch_test",
        payment_intent_id="pi_test",
        period_start=NOW,
        period_end=NOW,
        now=NOW,
    )


def _events(db, space_id) -> list[CommunicationEvent]:
    return (
        db.query(CommunicationEvent)
        .filter(
            CommunicationEvent.event_type == JOINED,
            CommunicationEvent.source_id == space_id,
        )
        .all()
    )


class TestAPayingMemberIsAnnounced:
    def test_the_first_invoice_emits(self, db, world):
        sub = _agreement(db, world)
        outcome = _activate(db, world, sub)
        assert outcome.membership in ("created", "reactivated", "unpaused"), (
            f"the fixture did not admit anybody: {outcome.membership}"
        )

        events = _events(db, world["space"].id)
        assert len(events) == 1, (
            "a paying member joined and the creator was told nothing — "
            "collective.membership.purchased goes to the member alone"
        )
        assert events[0].payload["member_name"] == "Rosalind Paying"

    def test_it_is_queued_for_routing_after_the_commit(self, db, world):
        """Not scheduled inline. The webhook's ``_commits`` wrapper
        routes the session's queue strictly after ``db.commit()``,
        because routing opens its own session and would otherwise be
        handed a row no other session can see."""
        from app.services.collective_membership_emit import _PENDING_ROUTING

        sub = _agreement(db, world)
        _activate(db, world, sub)

        queued = db.info.get(_PENDING_ROUTING, [])
        assert any(e.event_type == JOINED for e in queued)

    def test_a_replayed_webhook_emits_once(self, db, world):
        """Both halves are replay-safe: the ledger is keyed on the
        invoice and an already-active agreement short-circuits. The
        dedupe key refuses a second notification regardless."""
        sub = _agreement(db, world)
        _activate(db, world, sub)
        _activate(db, world, sub)

        assert len(_events(db, world["space"].id)) == 1

    def test_a_renewal_is_not_an_arrival(self, db, world):
        """``already_active`` is outside the admitted branch. A renewal
        is somebody staying, not somebody arriving — and the creator
        hears about the money through the purchase notification."""
        sub = _agreement(
            db, world, status=CollectiveMembershipStatus.active.value,
        )
        db.add(SpaceMembership(
            id=_uid("sm"), user_id=world["member"].id,
            space_id=world["space"].id, role=SpaceRole.learner,
            status=SpaceMembershipStatus.active,
        ))
        db.flush()

        _activate(db, world, sub, invoice_id="in_renewal")

        assert _events(db, world["space"].id) == []

    def test_the_owner_is_the_recipient_not_the_payer(self, db, world):
        from app.comms.recipients import collective_leaders

        sub = _agreement(db, world)
        _activate(db, world, sub)
        event = _events(db, world["space"].id)[0]

        recipients = collective_leaders(
            db, world["space"].id,
            exclude_user_id=[event.actor_user_id,
                             event.payload.get("member_id")],
        )
        assert recipients == [world["creator"].id]


class TestMoneyIsNotInTheArrivalNotification:
    def test_no_amount_travels_on_the_payload(self, db, world):
        """This is a community notification on a community topic, and
        it goes to an audience wider than the financial one. Nothing
        about what they paid belongs in it — the creator reads that on
        Payments received, which only the owner can open."""
        sub = _agreement(db, world)
        _activate(db, world, sub)
        payload = _events(db, world["space"].id)[0].payload

        blob = repr(payload)
        assert "2900" not in blob
        assert "29.00" not in blob
        assert "amount" not in {k.lower() for k in payload}


# ---------------------------------------------------------------------------
# §4 (Stage 1 review) — every path that establishes membership
# ---------------------------------------------------------------------------


class TestRecoveryAndReconciliation:
    """Payments Stripe took that no webhook ever landed.

    ``collective_membership_recovery.recover_one`` calls
    ``lifecycle.activate_from_first_invoice`` — the same function as a
    live webhook — and ``_sweep_paid_but_pending`` drains the session's
    queue with ``_emit.route_pending(db)`` after its commit. So the
    creator's notification is produced and routed by the recovery sweep
    without the sweep knowing anything about it.

    Asserted structurally: the claim is that recovery shares the
    activation path, and the cheapest honest way to show that is that
    there is one path, reached from both.
    """

    def test_recovery_goes_through_the_same_activation(self):
        import inspect

        from app.services import collective_membership_recovery as recovery

        src = inspect.getsource(recovery)
        assert "lifecycle.activate_from_first_invoice" in src, (
            "recovery no longer shares the activation path — the "
            "creator notification it inherits would be lost silently"
        )

    def test_the_recovery_sweep_drains_the_routing_queue(self):
        """Emitting without routing is the failure mode that produced
        an event row and no delivery. The sweep must drain."""
        import inspect

        from app.services import collective_membership_reconcile as rec

        src = inspect.getsource(rec._sweep_paid_but_pending)
        assert "route_pending" in src

    def test_a_recovered_payment_notifies_once(self, db, world):
        """And behaviourally: a recovery that activates an agreement
        the webhook missed produces exactly one arrival notification —
        and a late webhook arriving afterwards adds none, because the
        dedupe key is already taken."""
        sub = _agreement(db, world)
        _activate(db, world, sub, invoice_id="in_recovered")
        assert len(_events(db, world["space"].id)) == 1

        # The webhook finally lands for the same invoice.
        _activate(db, world, sub, invoice_id="in_recovered")
        assert len(_events(db, world["space"].id)) == 1


class TestManualEstablishmentVersusAManualGrant:
    """The distinction the review asked to be drawn.

    **Manual membership establishment** is Add member in Creator Studio
    → People. It writes a ``SpaceInvitation``, not a membership: the
    person becomes a member when they accept, and that door emits. A
    creator cannot write an active ``SpaceMembership`` for somebody
    else directly — no route does — so there is no separate manual
    establishment moment to cover.

    **A manual access grant** is Grant Access on a Payment Option. It
    requires the person to *already* be a member and refuses with 404
    otherwise, then grants entitlements within a Collective they
    already belong to. It establishes no membership and correctly
    produces no arrival notification — announcing one would name an
    arrival that did not happen.

    **ManualMember** is for people with no Fresh Collective account at
    all. There is no ``User`` and no ``SpaceMembership``, so there is
    nobody for the notification to be about.
    """

    def test_a_manual_grant_requires_an_existing_membership(self):
        """Read from the route itself: the 404 is what makes "grant"
        and "establish" different operations."""
        import inspect

        from app.creator import _space_payment_options_routes as po

        src = inspect.getsource(po)
        assert "Member is not part of this Collective." in src

    def test_no_route_writes_an_active_membership_for_somebody_else(self):
        """The claim that manual establishment has no door of its own.

        Every ``SpaceMembership(...)`` construction in the application
        is accounted for: the two self-serve doors (join, invitation
        acceptance), the approval door, the owner's own row at
        Collective creation, the platform's ``auto_role`` reconciler,
        and the shared purchase grant. Four of the six are wired to the
        notification and two are deliberately excluded as not-a-join.

        If a seventh appears, this fails — which is the point, because
        a new membership door that nobody notices is exactly how the
        EMBODY silence happened.
        """
        import pathlib
        import re

        app_dir = pathlib.Path(__file__).resolve().parent.parent / "app"
        found: set[str] = set()
        for path in app_dir.rglob("*.py"):
            if path.name == "platform.py" and path.parent.name == "models":
                continue
            text = path.read_text()
            # Strip comments and docstrings so prose about membership
            # does not register as a construction site.
            text = re.sub(r'""".*?"""', "", text, flags=re.S)
            text = re.sub(r"^\s*#.*$", "", text, flags=re.M)
            if "SpaceMembership(" in text:
                found.add(str(path.relative_to(app_dir)))

        assert found == {
            "spaces/routes.py",                 # join + invitation acceptance
            "creator/routes.py",                # owner's row + approval
            "creator/build_your_collective.py",  # owner's row
            "services/creator_eligibility.py",  # auto_role reconciler
            "services/membership_grant.py",     # shared purchase grant
        }, sorted(found)
