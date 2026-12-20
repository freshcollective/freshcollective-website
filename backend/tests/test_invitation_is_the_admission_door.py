"""An invitation is to join one Collective, not to have an account.

The creator-side door used to branch on whether the email matched an
existing Fresh Collective account: a stranger was sent an invitation,
and an account holder was made an active member immediately. That made
"has an account" stand in for "consents to join this Collective",
which it never was — and on a paid Collective it would have handed out
a fee-paying membership for nothing.

Now the door always writes a draft invitation and admission happens
only at acceptance. These tests hold that line and the rules that
travel with it.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi import HTTPException

from app.creator.routes import add_or_invite_member
from app.creator.schemas import AddMemberRequest
from app.models.platform import (
    SpaceInvitation,
    SpaceMembership,
    SpaceMembershipStatus,
)
from app.models.user import User
from app.services import membership_removal
from app.spaces.routes import accept_invite


def _owner(db, space) -> User:
    return db.query(User).filter(User.id == space.creator_id).one()


def _invite(db, space, email, *, role="learner", **kw):
    return add_or_invite_member(
        space.slug,
        AddMemberRequest(email=email, role=role, **kw),
        db=db,
        current_user=_owner(db, space),
        background_tasks=None,
    )


def _invitation(db, space) -> SpaceInvitation:
    return (
        db.query(SpaceInvitation)
        .filter(
            SpaceInvitation.space_id == space.id,
            SpaceInvitation.accepted_at.is_(None),
        )
        .one()
    )


def _membership(db, space, user) -> SpaceMembership | None:
    return (
        db.query(SpaceMembership)
        .filter(
            SpaceMembership.space_id == space.id,
            SpaceMembership.user_id == user.id,
        )
        .first()
    )


class TestHavingAnAccountIsNotConsent:

    def test_an_existing_user_is_invited_not_added(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        result = _invite(db, space, person.email)

        assert result.result == "pending_invite_created"
        assert _membership(db, space, person) is None, (
            "an account holder was made a member without being asked"
        )

    def test_the_invitation_is_a_draft_with_a_token(
        self, db, make_space, make_user,
    ):
        """Same two-step workflow as for somebody with no account:
        written as a draft, emailed only when the creator sends it."""
        space, person = make_space(), make_user()
        _invite(db, space, person.email)

        invite = _invitation(db, space)
        assert invite.sent_at is None, "inviting must not email anybody"
        assert invite.token
        assert invite.email == person.email.lower()

    def test_accepting_is_what_admits_them(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email)

        out = accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )

        assert out["accepted"] is True
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_an_active_member_is_still_refused(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )

        assert _invite(db, space, person.email).result == "already_member"

    def test_a_second_invitation_is_refused_while_one_is_live(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email)

        assert _invite(db, space, person.email).result == (
            "invite_already_pending"
        )


class TestAPaidCollectiveStillCharges:
    """The gap this change closes.

    With the flag on, the old direct-add branch wrote an active
    membership of a paid Collective with no payment and no checkout —
    a complimentary membership nobody approved, granted as a side
    effect of the creator typing an email.
    """

    @pytest.fixture(autouse=True)
    def _enable_billing(self, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )

    @pytest.fixture
    def paid_space(self, db, make_space):
        space = make_space()
        space.pricing_type = "paid_monthly"
        db.flush()
        return space

    def test_inviting_an_existing_user_grants_no_membership(
        self, db, paid_space, make_user,
    ):
        person = make_user()
        assert _invite(db, paid_space, person.email).result == (
            "pending_invite_created"
        )
        assert _membership(db, paid_space, person) is None

    def test_acceptance_stops_at_the_checkout_door(
        self, db, paid_space, make_user,
    ):
        person = make_user()
        _invite(db, paid_space, person.email)

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                _invitation(db, paid_space).token,
                db=db, current_user=person, background_tasks=None,
            )

        assert exc.value.status_code == 402
        assert exc.value.detail["code"] == "membership_payment_required"
        assert _membership(db, paid_space, person) is None

    def test_the_refusal_leaves_the_invitation_unspent(
        self, db, paid_space, make_user,
    ):
        """It is what proves this person may buy at all on a
        Collective that would refuse a stranger."""
        person = make_user()
        _invite(db, paid_space, person.email)

        with pytest.raises(HTTPException):
            accept_invite(
                _invitation(db, paid_space).token,
                db=db, current_user=person, background_tasks=None,
            )

        assert _invitation(db, paid_space).accepted_at is None

    def test_a_caretaker_role_is_unaffected(
        self, db, paid_space, make_user,
    ):
        """A moderator is not a paying member, and their admission is
        unchanged."""
        person = make_user()
        _invite(db, paid_space, person.email, role="moderator")

        accept_invite(
            _invitation(db, paid_space).token,
            db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, paid_space, person).status == (
            SpaceMembershipStatus.active
        )


class TestASpentInvitationDoesNotBlockTheNextOne:
    """Migration 192 made an accepted invitation survive as history.

    The duplicate checks that predate it matched on (Collective,
    email) alone, so the surviving row refused every later invitation
    to that address — permanently. Unreachable while invitations only
    went to people without accounts; reachable the moment every
    invitation goes through this door.
    """

    def test_somebody_who_joined_and_left_can_be_invited_back(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )
        membership_removal.end_membership(
            db,
            membership=_membership(db, space, person),
            space=space,
            actor_user_id=person.id,
            now=datetime.utcnow(),
            decision=membership_removal.RemovalDecision(
                kind=membership_removal.REMOVAL_VOLUNTARY,
            ),
            revoke_purchased_access=False,
            cancel_passes=False,
            cancel_future_bookings=False,
            note="left",
        )
        db.flush()

        assert _invite(db, space, person.email).result == (
            "pending_invite_created"
        ), "the spent invitation blocked a fresh one"

    def test_the_spent_row_is_kept_as_history(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )

        spent = (
            db.query(SpaceInvitation)
            .filter(
                SpaceInvitation.space_id == space.id,
                SpaceInvitation.accepted_at.isnot(None),
            )
            .all()
        )
        assert len(spent) == 1


class TestRemovalRulesSurviveTheMove:
    """Readmission moved from the creator's hands to an offer the
    person accepts. The rules that governed it move with it — none of
    them loosened, and the one that would otherwise have been lost is
    carried deliberately.
    """

    def _remove(self, db, space, person, *, kind, blocked=False):
        membership_removal.end_membership(
            db,
            membership=_membership(db, space, person),
            space=space,
            actor_user_id=space.creator_id,
            now=datetime.utcnow(),
            decision=membership_removal.RemovalDecision(
                kind=kind,
                reason=membership_removal.REASON_INAPPROPRIATE_BEHAVIOUR
                if blocked else None,
                note="moderation" if blocked else None,
                rejoin_blocked=blocked,
            ),
            revoke_purchased_access=False,
            cancel_passes=False,
            cancel_future_bookings=False,
            note="removed",
        )
        db.flush()

    def _join_and_remove(self, db, space, person, *, kind, blocked=False):
        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )
        self._remove(db, space, person, kind=kind, blocked=blocked)

    def test_a_blocked_person_cannot_even_be_invited(
        self, db, make_space, make_user,
    ):
        """Refused at the invitation door rather than at acceptance,
        so the creator learns it instead of the invited person."""
        space, person = make_space(), make_user()
        self._join_and_remove(
            db, space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, blocked=True,
        )

        with pytest.raises(HTTPException) as exc:
            _invite(db, space, person.email)
        assert exc.value.status_code == 409
        assert "Removed People" in exc.value.detail

    def test_an_ordinary_creator_removal_can_be_invited_back(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        self._join_and_remove(
            db, space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR,
        )

        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_a_historical_removal_is_still_recoverable(
        self, db, make_space, make_user,
    ):
        """The escape hatch that moved doors.

        A pre-migration-166 row has ``removal_kind IS NULL`` and
        ``may_rejoin`` refuses it, deliberately — nobody can
        reconstruct why the person was removed. What made that
        refusal survivable was the creator putting them back. That
        used to be the direct re-add; it is now a creator invitation,
        and if it did not carry the same authority every historical
        removal would have quietly become permanent.
        """
        space, person = make_space(), make_user()
        self._join_and_remove(
            db, space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR,
        )
        membership = _membership(db, space, person)
        membership.removal_kind = None          # the historical shape
        db.flush()

        from app.services import membership_grant
        assert membership_grant.may_rejoin(membership) is False, (
            "precondition: the member-initiated doors still refuse"
        )

        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_an_admin_removal_is_not_the_creators_to_reverse(
        self, db, make_space, make_user,
    ):
        """A revoked, disputed purchase. The direct re-add bypassed
        this too, but that was an accident of it bypassing everything
        — it is not an argument for carrying it over."""
        space, person = make_space(), make_user()
        self._join_and_remove(
            db, space, person, kind=membership_removal.REMOVAL_BY_ADMIN,
        )

        _invite(db, space, person.email)
        with pytest.raises(HTTPException) as exc:
            accept_invite(
                _invitation(db, space).token,
                db=db, current_user=person, background_tasks=None,
            )
        assert exc.value.status_code == 409
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.removed
        )


class TestAHistoricalRemovalCanCompleteThePaidJourney:
    """The other half of the escape hatch.

    Acceptance lets a historically removed person back in, but on a
    paid Collective acceptance returns 402 and the real door is
    checkout — which asks ``may_rejoin`` and refuses. The invitation
    would have said they belong and the till would have said they do
    not, and the journey would dead-end with no way through.

    Both checkout gates now ask ``readmission_allowed``, which raises
    the test to ``may_rejoin_by_invitation`` only for somebody holding
    a live invitation to this Collective.
    """

    @pytest.fixture(autouse=True)
    def _enable_billing(self, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )

    def _historically_removed(self, db, space, person):
        """A pre-migration-166 row: removed, kind unknown, no block."""
        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )
        membership_removal.end_membership(
            db,
            membership=_membership(db, space, person),
            space=space,
            actor_user_id=space.creator_id,
            now=datetime.utcnow(),
            decision=membership_removal.RemovalDecision(
                kind=membership_removal.REMOVAL_BY_CREATOR,
            ),
            revoke_purchased_access=False,
            cancel_passes=False,
            cancel_future_bookings=False,
            note="removed",
        )
        db.flush()
        row = _membership(db, space, person)
        row.removal_kind = None
        db.flush()
        return row

    def _block(self, db, space, person):
        from app.services.checkout_orchestration import (
            _membership_readmission_block,
        )
        return _membership_readmission_block(db, user=person, space=space)

    def test_checkout_refuses_without_an_invitation(
        self, db, make_space, make_user,
    ):
        """The precondition. Nothing here weakens the default."""
        space, person = make_space(), make_user()
        self._historically_removed(db, space, person)

        assert self._block(db, space, person) is not None

    def test_a_fresh_invitation_opens_checkout(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        self._historically_removed(db, space, person)
        _invite(db, space, person.email)

        assert self._block(db, space, person) is None, (
            "invited back, then refused at the till"
        )

    def test_fulfilment_restores_the_membership(
        self, db, make_space, make_user,
    ):
        """The guard and fulfilment must agree — a buyer who is let
        through checkout and then refused has paid for nothing."""
        from app.services import membership_grant

        space, person = make_space(), make_user()
        self._historically_removed(db, space, person)
        _invite(db, space, person.email)

        outcome = membership_grant.ensure_membership_for_purchase(
            db, user_id=person.id, space_id=space.id, now=datetime.utcnow(),
        )

        assert outcome.reactivated is True, outcome.skipped_reason
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_fulfilment_still_refuses_without_an_invitation(
        self, db, make_space, make_user,
    ):
        from app.services import membership_grant

        space, person = make_space(), make_user()
        self._historically_removed(db, space, person)

        outcome = membership_grant.ensure_membership_for_purchase(
            db, user_id=person.id, space_id=space.id, now=datetime.utcnow(),
        )

        assert outcome.reactivated is False
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.removed
        )

    def test_a_block_is_not_opened_by_an_invitation(
        self, db, make_space, make_user,
    ):
        """Belt and braces: the invitation door refuses a blocked
        person outright, so this asserts that even an invitation
        written before the block — or by any other route — cannot buy
        past it."""
        space, person = make_space(), make_user()
        row = self._historically_removed(db, space, person)
        _invite(db, space, person.email)
        row.rejoin_blocked = True
        db.flush()

        assert self._block(db, space, person) is not None

    def test_an_admin_removal_is_not_opened_by_an_invitation(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        row = self._historically_removed(db, space, person)
        _invite(db, space, person.email)
        row.removal_kind = membership_removal.REMOVAL_BY_ADMIN
        db.flush()

        assert self._block(db, space, person) is not None

    def test_a_spent_invitation_does_not_open_checkout(
        self, db, make_space, make_user,
    ):
        """An invitation authorises one admission. The row kept as
        history must not keep buying."""
        space, person = make_space(), make_user()
        self._historically_removed(db, space, person)

        # The invitation they already used to join the first time is
        # spent and still on file; no live one exists.
        assert self._block(db, space, person) is not None

    def test_an_invitation_to_another_collective_does_not_count(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        elsewhere = make_space()
        self._historically_removed(db, space, person)
        _invite(db, elsewhere, person.email)

        assert self._block(db, space, person) is not None


class TestOffPlatformPaymentDetailsSurviveTheMove:
    """A creator who takes payment outside the platform records it on
    the invitation. Those fields used to be dropped on the floor
    whenever the recipient already had an account, because only the
    invitation branch persisted them — now every invitation carries
    them.

    What they do not do is grant anything. Nothing on the acceptance
    path reads them: they are the creator's record, shown back in
    Pending invites, and a Pathway whose Payment Option an invitation
    names cannot be deleted out from under them. An invitation has
    never been a waiver for something priced.
    """

    def test_the_arrangement_is_recorded_for_an_existing_account(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email, payment_status="paid")

        invite = _invitation(db, space)
        assert invite.payment_status == "paid"

    def test_recording_payment_does_not_waive_a_membership_fee(
        self, db, make_space, make_user, monkeypatch,
    ):
        """The one way this could go wrong: an off-platform "paid"
        note read as settling an on-platform membership fee."""
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )
        space, person = make_space(), make_user()
        space.pricing_type = "paid_monthly"
        db.flush()
        _invite(db, space, person.email, payment_status="paid")

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                _invitation(db, space).token,
                db=db, current_user=person, background_tasks=None,
            )
        assert exc.value.status_code == 402
        assert _membership(db, space, person) is None

    def test_acceptance_leaves_the_record_intact(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email, payment_status="paid")
        token = _invitation(db, space).token
        accept_invite(
            token, db=db, current_user=person, background_tasks=None,
        )

        spent = (
            db.query(SpaceInvitation)
            .filter(SpaceInvitation.token == token)
            .one()
        )
        assert spent.accepted_at is not None
        assert spent.payment_status == "paid", (
            "the creator's record of an off-platform payment must "
            "survive acceptance"
        )
