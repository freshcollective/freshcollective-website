"""Stage 1 §4 — a notification carrying money goes to the owner alone.

The defect
----------
``CollectivePurchaseReceivedResolver`` fanned out to the Collective's
owner **plus every active creator and moderator membership**, and the
template it feeds carries ``amount_display``. So a moderator received
an email stating what a named member paid for a named experience —
while being unable to open the page that figure comes from.

That is not a borderline reading. Financial scope is decided in one
place, ``creator.routes._resolve_owned_space_ids``, which resolves
``Space.creator_id`` and nothing else; ``docs/permissions-matrix.md:142``
records moderators as excluded from financial visibility in terms. The
notification disagreed with the surface it links to.

An additional creator is excluded for the same reason rather than a
different one: the financial surfaces key on ``Space.creator_id``, not
on the creator role. A co-creator is included in community awareness
(see ``collective_leaders``) and excluded from money.

What is asserted
----------------
The resolver's output for a Collective holding one of each role. Not
the template's wording and not the provider — the question here is who
is on the list.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_purchase_notification_recipients.py
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

import app.models.community_care  # noqa: F401 — relationship bootstrap
import app.main  # noqa: F401 — bootstraps registries + providers
from app.comms.routing.resolver import get_resolver_for
from app.models.platform import (
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
)

EVENT = "collective.purchase.received"


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


def _membership(db, *, user, space, role):
    db.add(SpaceMembership(
        id=_uid("sm"), user_id=user.id, space_id=space.id, role=role,
        status=SpaceMembershipStatus.active,
    ))
    db.flush()


@pytest.fixture
def crowded(db, make_space, make_user):
    """One of every role, so an assertion on the list is meaningful."""
    owner = make_user(role="creator", name="Ada Owner")
    space = make_space(creator=owner, name="EMBODY")
    _membership(db, user=owner, space=space, role=SpaceRole.creator)

    co_creator = make_user(role="creator", name="Second Creator")
    _membership(db, user=co_creator, space=space, role=SpaceRole.creator)

    moderator = make_user(name="A Moderator")
    _membership(db, user=moderator, space=space, role=SpaceRole.moderator)

    learner = make_user(name="A Learner")
    _membership(db, user=learner, space=space, role=SpaceRole.learner)

    buyer = make_user(name="Rosalind Buyer")
    return SimpleNamespace(
        space=space, owner=owner, co_creator=co_creator,
        moderator=moderator, learner=learner, buyer=buyer,
    )


def _event(crowded, *, actor=None):
    """A plain stand-in for the emitted row. The resolver reads the
    context, the payload and the actor, and nothing else."""
    return SimpleNamespace(
        event_type=EVENT,
        actor_user_id=(actor or crowded.buyer).id,
        context={"space_id": crowded.space.id},
        payload={
            "space_id": crowded.space.id,
            "buyer_name": "Rosalind Buyer",
            "collective_name": "EMBODY",
            "experience_name": "Term 1 2027",
            "amount_display": "A$306.00",
        },
    )


def _resolve(db, crowded, **kw):
    return get_resolver_for(EVENT).resolve(db, _event(crowded, **kw))


class TestOnlyTheOwnerHearsTheAmount:
    def test_the_owner_is_the_only_recipient(self, db, crowded):
        recipients = _resolve(db, crowded)
        assert [r.user_id for r in recipients] == [crowded.owner.id]

    def test_a_moderator_is_not_sent_the_amount(self, db, crowded):
        """The defect, stated as the outcome it produced."""
        assert crowded.moderator.id not in {
            r.user_id for r in _resolve(db, crowded)
        }

    def test_an_additional_creator_is_not_sent_the_amount(self, db, crowded):
        """Excluded because the financial surfaces key on
        ``Space.creator_id``, not on the creator role — so a co-creator
        who cannot open Payments received does not learn its figures by
        email either."""
        assert crowded.co_creator.id not in {
            r.user_id for r in _resolve(db, crowded)
        }

    def test_a_learner_is_not_sent_the_amount(self, db, crowded):
        assert crowded.learner.id not in {
            r.user_id for r in _resolve(db, crowded)
        }

    def test_the_amount_still_reaches_the_owner(self, db, crowded):
        """Narrowing the audience must not empty the notification. The
        owner is the person who needs this and still gets the figure."""
        recipients = _resolve(db, crowded)
        assert recipients
        assert recipients[0].template_context["amount_display"] == "A$306.00"

    def test_an_owner_buying_from_themselves_is_excluded(self, db, crowded):
        """The actor exclusion survives the narrowing — a creator who
        buys their own experience is not emailed about it."""
        assert _resolve(db, crowded, actor=crowded.owner) == []


class TestTheTwoRulesDisagreeDeliberately:
    def test_community_awareness_is_wider_than_money(self, db, crowded):
        """The whole point of keeping two functions. A co-creator is
        expected to act on an arrival and is not shown the till."""
        from app.comms.recipients import (
            collective_financial_recipients,
            collective_leaders,
        )

        leaders = set(collective_leaders(db, crowded.space.id))
        financial = set(collective_financial_recipients(db, crowded.space.id))

        assert crowded.co_creator.id in leaders
        assert crowded.co_creator.id not in financial
        assert financial < leaders

    def test_no_audience_includes_a_moderator(self, db, crowded):
        """Money never, community awareness not yet. The operational
        audience does — see ``collective_caretakers`` and the booking
        notification, which is a different question."""
        from app.comms.recipients import (
            collective_financial_recipients,
            collective_leaders,
        )

        assert crowded.moderator.id not in collective_leaders(
            db, crowded.space.id,
        )
        assert crowded.moderator.id not in collective_financial_recipients(
            db, crowded.space.id,
        )
