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

import uuid
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.creator.routes import add_or_invite_member
from app.creator.schemas import AddMemberRequest
from app.models.platform import (
    SpaceAccessRequest,
    SpaceInvitation,
    SpaceMembership,
    SpaceMembershipStatus,
    SpaceRole,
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


class TestAConsumedInvitationIsNotPending:
    """Jenson accepted an invitation to Life in Full Colour, was
    welcomed, then left voluntarily — and his invitation reappeared
    under Pending invites with working Cancel and Copy link actions.

    Migration 192 made acceptance stamp ``accepted_at`` instead of
    deleting the row, so "a row exists" and "an invitation is
    outstanding" stopped being the same question. The duplicate checks
    were taught the difference; the lists, counts and by-id lookups
    were not. Departure was not the cause — it merely made the row
    visible by removing the membership that had been standing in
    front of it.
    """

    def _joined_then_left(self, db, space, person):
        _invite(db, space, person.email)
        token = _invitation(db, space).token
        accept_invite(
            token, db=db, current_user=person, background_tasks=None,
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
        return token

    def _listed(self, db, space):
        from app.creator.routes import list_invitations
        return list_invitations(
            space.slug, db=db, current_user=_owner(db, space),
        )

    def _spent_row(self, db, space) -> SpaceInvitation:
        return (
            db.query(SpaceInvitation)
            .filter(
                SpaceInvitation.space_id == space.id,
                SpaceInvitation.accepted_at.isnot(None),
            )
            .one()
        )

    def test_it_does_not_reappear_when_the_member_leaves(
        self, db, make_space, make_user,
    ):
        """THE REGRESSION."""
        space, person = make_space(), make_user()
        self._joined_then_left(db, space, person)

        assert self._listed(db, space) == [], (
            "a consumed invitation is listed as pending again"
        )

    def test_the_count_is_zero_too(self, db, make_space, make_user):
        """Both Creator Studio surfaces derive the Pending invites
        count from the length of this same list, so the count is
        correct exactly when the list is."""
        space, person = make_space(), make_user()
        self._joined_then_left(db, space, person)

        assert len(self._listed(db, space)) == 0

    def test_the_row_survives_as_history(self, db, make_space, make_user):
        """Hidden from the pending list, not deleted. The row is the
        Collective's record of who was invited and when they acted."""
        space, person = make_space(), make_user()
        self._joined_then_left(db, space, person)

        row = self._spent_row(db, space)
        assert row.email == person.email.lower()
        assert row.accepted_at is not None

    def test_the_link_cannot_be_used_again(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        token = self._joined_then_left(db, space, person)

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                token, db=db, current_user=person, background_tasks=None,
            )
        assert exc.value.status_code == 404

    def test_cancel_is_refused_and_the_history_kept(
        self, db, make_space, make_user,
    ):
        """Cancel deletes the row, so refusing here protects the
        record as well as the action."""
        from app.creator.routes import delete_invitation

        space, person = make_space(), make_user()
        self._joined_then_left(db, space, person)
        spent_id = self._spent_row(db, space).id

        with pytest.raises(HTTPException) as exc:
            delete_invitation(
                space.slug, spent_id, db=db, current_user=_owner(db, space),
            )
        assert exc.value.status_code == 404
        assert self._spent_row(db, space).id == spent_id

    def test_send_is_refused(self, db, make_space, make_user):
        from app.creator.routes import send_invitation

        space, person = make_space(), make_user()
        self._joined_then_left(db, space, person)
        spent_id = self._spent_row(db, space).id

        with pytest.raises(HTTPException) as exc:
            send_invitation(
                space.slug, spent_id, None,
                db=db, current_user=_owner(db, space),
            )
        assert exc.value.status_code == 404

    def test_send_is_refused_even_for_an_unsent_draft(
        self, db, make_space, make_user,
    ):
        """The case the ``sent_at`` check cannot catch. "Copy link"
        works on a draft, so an invitation can be accepted while
        ``sent_at`` is still NULL — and the 409 below it would let a
        creator email a link that can no longer work."""
        from app.creator.routes import send_invitation

        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        draft = _invitation(db, space)
        assert draft.sent_at is None
        accept_invite(
            draft.token, db=db, current_user=person, background_tasks=None,
        )

        with pytest.raises(HTTPException) as exc:
            send_invitation(
                space.slug, draft.id, None,
                db=db, current_user=_owner(db, space),
            )
        assert exc.value.status_code == 404

    def test_the_member_is_not_told_an_invitation_is_waiting(
        self, db, make_space, make_user,
    ):
        from app.spaces.routes import get_my_access

        space, person = make_space(), make_user()
        self._joined_then_left(db, space, person)

        status = get_my_access(space.slug, db=db, current_user=person)
        assert status.is_member is False
        assert status.has_pending_invite is False, (
            "they are offered an invitation whose link no longer works"
        )

    def test_a_fresh_invitation_can_still_be_created_and_is_listed(
        self, db, make_space, make_user,
    ):
        """The other half: hiding spent rows must not hide live ones,
        and the spent row must not block a new one."""
        space, person = make_space(), make_user()
        self._joined_then_left(db, space, person)

        assert _invite(db, space, person.email).result == (
            "pending_invite_created"
        )
        listed = self._listed(db, space)
        assert len(listed) == 1
        assert listed[0].email == person.email.lower()

    def test_a_live_invitation_is_still_listed(
        self, db, make_space, make_user,
    ):
        """Guards against over-filtering — the whole feature is the
        list, so an empty one is not success."""
        space, person = make_space(), make_user()
        _invite(db, space, person.email)

        listed = self._listed(db, space)
        assert len(listed) == 1
        assert listed[0].sent_at is None


# ---------------------------------------------------------------------------
# The other creator door: approving an access request
# ---------------------------------------------------------------------------


def _request_row(db, space, person, *, status="pending", **kw):
    """Lodge an access request directly, bypassing the endpoint's
    public/auto-grant preconditions."""
    from app.models.platform import SpaceAccessRequest
    import uuid as _uuid
    row = SpaceAccessRequest(
        id=f"ar_{_uuid.uuid4().hex[:10]}",
        space_id=space.id,
        user_id=person.id,
        status=status,
        **kw,
    )
    db.add(row)
    db.flush()
    return row


def _approve(db, space, request_id):
    from app.creator.routes import approve_access_request
    return approve_access_request(
        space.slug, request_id,
        db=db, current_user=_owner(db, space), background_tasks=None,
    )


def _joined_then_removed(db, space, person, *, kind, blocked=False,
                         historical=False):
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
    row = _membership(db, space, person)
    if historical:
        row.removal_kind = None          # the pre-migration-166 shape
        db.flush()
    return row


class TestApprovalReadmitsARemovedMember:
    """Jenson asked to join Moonlit Circle (private, free), the creator
    approved, and nothing happened: no membership, and the request
    stuck at "Approved — they haven't joined yet" with no action that
    could ever finish it.

    The cause was not the rejoining safeguard — this path had never
    consulted it. ``existing`` was *any* membership row, so a
    ``removed`` row read as "already a member" and the whole admission
    branch was skipped.
    """

    def test_a_historical_removal_is_readmitted(
        self, db, make_space, make_user,
    ):
        """THE REGRESSION. ``removal_kind IS NULL``, exactly Jenson's
        row."""
        space, person = make_space(), make_user()
        _joined_then_removed(
            db, space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, historical=True,
        )
        req = _request_row(db, space, person)

        out = _approve(db, space, req.id)

        assert out["approved"] is True
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        ), "approved, and still not a member"

    def test_the_request_does_not_stay_awaiting_admission(
        self, db, make_space, make_user,
    ):
        """The symptom the creator actually saw. On a free Collective
        an approval that admits somebody must spend itself."""
        space, person = make_space(), make_user()
        _joined_then_removed(
            db, space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, historical=True,
        )
        req = _request_row(db, space, person)

        _approve(db, space, req.id)

        db.refresh(req)
        assert req.status == "approved"
        assert req.admitted_at is not None, (
            'still reads "Approved — they haven\'t joined yet"'
        )

    def test_it_reactivates_in_place(self, db, make_space, make_user):
        space, person = make_space(), make_user()
        _joined_then_removed(
            db, space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, historical=True,
        )
        req = _request_row(db, space, person)
        _approve(db, space, req.id)

        rows = (
            db.query(SpaceMembership)
            .filter(
                SpaceMembership.space_id == space.id,
                SpaceMembership.user_id == person.id,
            )
            .count()
        )
        assert rows == 1, "a second membership row was written"

    def test_an_ordinary_creator_removal_is_readmitted(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _joined_then_removed(
            db, space, person, kind=membership_removal.REMOVAL_BY_CREATOR,
        )
        req = _request_row(db, space, person)
        _approve(db, space, req.id)

        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_a_newcomer_is_unaffected(self, db, make_space, make_user):
        space, person = make_space(), make_user()
        req = _request_row(db, space, person)

        _approve(db, space, req.id)

        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_an_active_member_is_left_alone(
        self, db, make_space, make_user,
    ):
        """Re-approving somebody already in the Collective still does
        nothing, and welcomes nobody a second time."""
        from app.services.collective_welcome_emit import EVENT_TYPE
        from app.comms.models import CommunicationEvent

        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )
        req = _request_row(db, space, person)

        _approve(db, space, req.id)

        welcomes = (
            db.query(CommunicationEvent)
            .filter(
                CommunicationEvent.event_type == EVENT_TYPE,
                CommunicationEvent.source_id == space.id,
            )
            .count()
        )
        assert welcomes == 1


class TestApprovalRespectsTheSafeguards:
    """The principle's limit: an approval carries a creator's
    readmission authority, and nothing more. Each of these refuses
    *before* the approval is recorded, so the creator learns rather
    than the request silently stalling.
    """

    def _refused(self, db, space, person):
        req = _request_row(db, space, person)
        with pytest.raises(HTTPException) as exc:
            _approve(db, space, req.id)
        assert exc.value.status_code == 409
        db.refresh(req)
        assert req.status == "pending", (
            "the approval was recorded despite being refused"
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.removed
        )
        return exc.value

    def test_an_explicit_block_is_not_overridden(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _joined_then_removed(
            db, space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, blocked=True,
        )
        exc = self._refused(db, space, person)
        assert "Removed People" in exc.detail

    def test_an_admin_removal_is_not_overridden(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _joined_then_removed(
            db, space, person, kind=membership_removal.REMOVAL_BY_ADMIN,
        )
        self._refused(db, space, person)


class TestPaidApprovalEstablishesEligibilityOnly:
    """For a fee-paying Collective the principle is explicit:
    approval establishes eligibility, activation waits for payment.
    That must hold for a returning member too — previously a removed
    row skipped the branch entirely, so they were neither admitted nor
    told they owed anything.
    """

    @pytest.fixture(autouse=True)
    def _enable_billing(self, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )

    @pytest.fixture
    def paid_space(self, db, make_space):
        """Free to begin with. Each test seeds the prior membership
        through the ordinary door and then the Collective starts
        charging — the real shape of this case."""
        return make_space()

    def _starts_charging(self, db, space):
        space.pricing_type = "paid_monthly"
        db.flush()

    def test_approval_grants_no_membership(
        self, db, paid_space, make_user,
    ):
        person = make_user()
        _joined_then_removed(
            db, paid_space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, historical=True,
        )
        self._starts_charging(db, paid_space)
        req = _request_row(db, paid_space, person)

        out = _approve(db, paid_space, req.id)

        assert out["awaiting_payment"] is True, (
            "a returning member owes the fee and must be told so"
        )
        assert _membership(db, paid_space, person).status == (
            SpaceMembershipStatus.removed
        )

    def test_the_approval_stays_live_for_checkout(
        self, db, paid_space, make_user,
    ):
        person = make_user()
        _joined_then_removed(
            db, paid_space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, historical=True,
        )
        self._starts_charging(db, paid_space)
        req = _request_row(db, paid_space, person)
        _approve(db, paid_space, req.id)

        db.refresh(req)
        assert req.status == "approved"
        assert req.admitted_at is None, (
            "spending it here would delete the eligibility checkout needs"
        )

    def test_checkout_accepts_them(self, db, paid_space, make_user):
        """The journey has to finish. An approved returning member
        refused at the till would have the creator's decision saying
        they belong and nothing able to act on it."""
        from app.services.checkout_orchestration import (
            _membership_readmission_block,
        )
        person = make_user()
        _joined_then_removed(
            db, paid_space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, historical=True,
        )
        self._starts_charging(db, paid_space)
        req = _request_row(db, paid_space, person)
        _approve(db, paid_space, req.id)

        assert _membership_readmission_block(
            db, user=person, space=paid_space,
        ) is None

    def test_fulfilment_reactivates_them(self, db, paid_space, make_user):
        from app.services import membership_grant

        person = make_user()
        _joined_then_removed(
            db, paid_space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, historical=True,
        )
        self._starts_charging(db, paid_space)
        req = _request_row(db, paid_space, person)
        _approve(db, paid_space, req.id)

        outcome = membership_grant.ensure_membership_for_purchase(
            db, user_id=person.id, space_id=paid_space.id,
            now=datetime.utcnow(),
        )

        assert outcome.reactivated is True, outcome.skipped_reason
        assert _membership(db, paid_space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_without_an_approval_checkout_still_refuses(
        self, db, paid_space, make_user,
    ):
        """The precondition. Nothing here loosens the default."""
        from app.services.checkout_orchestration import (
            _membership_readmission_block,
        )
        person = make_user()
        _joined_then_removed(
            db, paid_space, person,
            kind=membership_removal.REMOVAL_BY_CREATOR, historical=True,
        )
        self._starts_charging(db, paid_space)

        assert _membership_readmission_block(
            db, user=person, space=paid_space,
        ) is not None


class TestAReopenedRequestIsDatedWhenItWasAsked:
    """Jenson's request showed its original October date despite being
    lodged again today. One row per (Collective, person) is reused
    rather than replaced, and the re-request stamped ``updated_at``
    only — so Creator Studio, which lists and sorts by ``created_at``,
    showed a request made today as months old and sorted it to the
    bottom of the queue.
    """

    def test_re_requesting_redates_the_row(
        self, db, make_space, make_user,
    ):
        from app.spaces.routes import request_access

        space, person = make_space(), make_user()
        space.is_public = False
        db.flush()
        old = datetime(2026, 10, 1, 9, 0, 0)
        req = _request_row(db, space, person, status="declined")
        req.created_at = old
        db.flush()

        request_access(space.slug, db=db, current_user=person)

        db.refresh(req)
        assert req.status == "pending"
        assert req.created_at > old, (
            "a request made today is still dated October"
        )

    def test_an_untouched_request_keeps_its_date(
        self, db, make_space, make_user,
    ):
        """Only a genuine re-request redates the row."""
        space, person = make_space(), make_user()
        old = datetime(2026, 10, 1, 9, 0, 0)
        req = _request_row(db, space, person)
        req.created_at = old
        db.flush()

        _approve(db, space, req.id)

        db.refresh(req)
        assert req.created_at == old


class TestCommunityCareClosesBothCreatorDoors:
    """A freeze stopped the Join button and every other creator write,
    but neither invitation acceptance nor access-request approval
    consulted it — so a frozen or closed Collective could still take
    on new members through either.

    The existing predicates and the existing wording, applied at two
    more doors. No new Community Care rule, and nothing about an
    established member's access, billing or refunds is touched.
    """

    def _freeze(self, db, space):
        space.frozen_at = datetime.utcnow()
        space.frozen_until = None
        db.flush()

    def _close(self, db, space):
        space.closed_at = datetime.utcnow()
        db.flush()

    # -- acceptance ------------------------------------------------

    def test_a_freeze_refuses_acceptance(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        token = _invitation(db, space).token
        self._freeze(db, space)

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                token, db=db, current_user=person, background_tasks=None,
            )
        assert exc.value.status_code == 403
        assert "temporarily paused" in exc.value.detail
        assert _membership(db, space, person) is None

    def test_a_refused_acceptance_leaves_the_invitation_usable(
        self, db, make_space, make_user,
    ):
        """It must survive the freeze. Spending it on a closed door
        would cost them their way in once the freeze lifts."""
        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        token = _invitation(db, space).token
        self._freeze(db, space)
        with pytest.raises(HTTPException):
            accept_invite(
                token, db=db, current_user=person, background_tasks=None,
            )

        assert _invitation(db, space).accepted_at is None

        space.frozen_at = None
        db.flush()
        accept_invite(
            token, db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_a_closure_refuses_acceptance(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        token = _invitation(db, space).token
        self._close(db, space)

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                token, db=db, current_user=person, background_tasks=None,
            )
        assert exc.value.status_code == 403
        assert "has been closed" in exc.value.detail

    def test_an_expired_freeze_does_not_refuse(
        self, db, make_space, make_user,
    ):
        """``frozen_until`` in the past is not an active freeze — the
        shared predicate's rule, not a new one."""
        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        token = _invitation(db, space).token
        space.frozen_at = datetime.utcnow() - timedelta(days=10)
        space.frozen_until = datetime.utcnow() - timedelta(days=1)
        db.flush()

        accept_invite(
            token, db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    # -- approval --------------------------------------------------

    def test_a_freeze_refuses_approval(self, db, make_space, make_user):
        space, person = make_space(), make_user()
        req = _request_row(db, space, person)
        self._freeze(db, space)

        with pytest.raises(HTTPException) as exc:
            _approve(db, space, req.id)
        assert exc.value.status_code == 403
        assert "temporarily paused" in exc.value.detail

    def test_a_refused_approval_leaves_the_request_pending(
        self, db, make_space, make_user,
    ):
        space, person = make_space(), make_user()
        req = _request_row(db, space, person)
        self._freeze(db, space)
        with pytest.raises(HTTPException):
            _approve(db, space, req.id)

        db.refresh(req)
        assert req.status == "pending"
        assert _membership(db, space, person) is None

        space.frozen_at = None
        db.flush()
        _approve(db, space, req.id)
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_a_closure_refuses_approval(self, db, make_space, make_user):
        space, person = make_space(), make_user()
        req = _request_row(db, space, person)
        self._close(db, space)

        with pytest.raises(HTTPException) as exc:
            _approve(db, space, req.id)
        assert exc.value.status_code == 403
        assert "has been closed" in exc.value.detail


    def test_an_admin_cannot_approve_during_a_freeze_either(
        self, db, make_space, make_user,
    ):
        """The caretaker exception is for triage, not admission.

        ``_ensure_creator_write_allowed`` returns early for an admin so
        a frozen collective can still be worked on — right for content,
        wrong for letting somebody in. The member-side freeze rule has
        never had an exception, and approving must not invent one.
        """
        space, person = make_space(), make_user()
        req = _request_row(db, space, person)
        self._freeze(db, space)

        admin = _owner(db, space)
        admin.role = "admin"
        db.flush()

        with pytest.raises(HTTPException) as exc:
            _approve(db, space, req.id)
        assert exc.value.status_code == 403
        assert "temporarily paused" in exc.value.detail
        assert _membership(db, space, person) is None


class TestReadmissionSpendsTheEligibilityBehindIt:
    """Why a successful free readmission left ``admitted_at`` NULL.

    Four doors reactivate a membership. Three of them spend the
    invitation or approval that authorised the admission;
    ``join_space``'s rejoin branch committed and returned without
    doing so, so a returning member kept a standing approval — the
    lifetime pass consumption exists to remove, and the established
    rule it breaks is that a former member needs fresh eligibility.

    Nothing to do with the paid flag: the branch takes no notice of
    pricing, and the gap is on the free path.
    """

    def _joined_then_left_voluntarily(self, db, space, person):
        from app.spaces.routes import join_space
        space.is_public = True
        db.flush()
        join_space(
            space.slug, db=db, current_user=person, background_tasks=None,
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

    def test_rejoining_spends_an_approved_request(
        self, db, make_space, make_user,
    ):
        """THE DEFECT. Membership comes back and the approval must not
        survive it."""
        from app.spaces.routes import join_space

        space, person = make_space(), make_user()
        self._joined_then_left_voluntarily(db, space, person)
        req = _request_row(db, space, person, status="approved")

        out = join_space(
            space.slug, db=db, current_user=person, background_tasks=None,
        )

        assert out.get("rejoined") is True
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )
        db.refresh(req)
        assert req.admitted_at is not None, (
            "readmitted, and the approval is still standing"
        )

    def test_rejoining_spends_a_live_invitation_too(
        self, db, make_space, make_user,
    ):
        """``consume_eligibility`` marks both records, so an
        invitation held alongside is spent by the same admission."""
        from app.spaces.routes import join_space

        space, person = make_space(), make_user()
        self._joined_then_left_voluntarily(db, space, person)
        _invite(db, space, person.email)

        join_space(
            space.slug, db=db, current_user=person, background_tasks=None,
        )

        assert (
            db.query(SpaceInvitation)
            .filter(
                SpaceInvitation.space_id == space.id,
                SpaceInvitation.accepted_at.is_(None),
            )
            .count()
        ) == 0

    def test_a_first_join_with_no_eligibility_is_unaffected(
        self, db, make_space, make_user,
    ):
        """An open Collective admits anybody and there is nothing to
        spend. Guards against the fix assuming eligibility exists."""
        from app.spaces.routes import join_space

        space, person = make_space(), make_user()
        space.is_public = True
        db.flush()

        out = join_space(
            space.slug, db=db, current_user=person, background_tasks=None,
        )
        assert out["joined"] is True


class TestTheProductionApprovalSequence:
    """Jenson's sequence on Moonlit Circle, step for step, under
    production's session semantics.

    Historical removed membership → the stale approval revoked → a
    fresh request → approved in Creator Studio, with the paid flag
    false. In production that produced an active membership and an
    approved request still carrying ``admitted_at = NULL``.

    ``autoflush`` is the reason. ``app.core.database.SessionLocal`` is
    built with ``autoflush=False``; the suite's sessionmaker does not
    pass it and so defaults to True. ``approve_access_request`` sets
    ``req.status = "approved"`` and then has ``consume_eligibility``
    read the row back by that status — which only works if something
    flushes in between. The suite flushed; production did not.

    So these tests switch autoflush off. Without that they pass
    against the defect, which is exactly what happened.
    """

    @pytest.fixture
    def production_session(self, db):
        """The session behaves as ``SessionLocal`` does in production."""
        previous = db.autoflush
        db.autoflush = False
        yield db
        db.autoflush = previous

    def _historical_removal(self, db, space, person):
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
        row.removed_at = None
        db.flush()

    def _the_whole_sequence(self, db, space, person):
        """Stale approval revoked, fresh request lodged, then
        approved — the three Creator Studio actions in order."""
        from app.creator.routes import decline_access_request
        from app.spaces.routes import request_access

        stale = _request_row(db, space, person, status="approved")
        decline_access_request(
            space.slug, stale.id,
            db=db, current_user=_owner(db, space),
        )
        space.is_public = False
        db.flush()
        request_access(space.slug, db=db, current_user=person)
        fresh = (
            db.query(SpaceAccessRequest)
            .filter(
                SpaceAccessRequest.space_id == space.id,
                SpaceAccessRequest.user_id == person.id,
            )
            .one()
        )
        assert fresh.status == "pending", fresh.status
        _approve(db, space, fresh.id)
        return fresh

    def test_membership_becomes_active(
        self, production_session, make_space, make_user,
    ):
        db = production_session
        space, person = make_space(), make_user()
        self._historical_removal(db, space, person)

        self._the_whole_sequence(db, space, person)

        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_admitted_at_is_populated(
        self, production_session, make_space, make_user,
    ):
        """THE PRODUCTION DEFECT. Fails without the flush."""
        db = production_session
        space, person = make_space(), make_user()
        self._historical_removal(db, space, person)

        fresh = self._the_whole_sequence(db, space, person)

        assert fresh.status == "approved"
        assert fresh.admitted_at is not None, (
            "approved and admitted, yet the approval is still standing"
        )

    def test_it_is_populated_in_the_committed_row(
        self, production_session, make_space, make_user,
    ):
        """Read back from the database rather than the identity map,
        so a value that only exists in memory cannot pass."""
        db = production_session
        space, person = make_space(), make_user()
        self._historical_removal(db, space, person)
        fresh = self._the_whole_sequence(db, space, person)

        db.expire_all()
        row = db.execute(
            text(
                "SELECT status, admitted_at FROM space_access_requests "
                "WHERE id = :i"
            ),
            {"i": fresh.id},
        ).first()
        assert row.status == "approved"
        assert row.admitted_at is not None

    def test_the_paid_flag_is_not_involved(
        self, production_session, make_space, make_user,
    ):
        """It is false here, as in production. The defect was never
        about pricing — it was about when the row reached the
        database."""
        from app.core.config import settings
        assert settings.paid_collective_membership_enabled is False

        db = production_session
        space, person = make_space(), make_user()
        self._historical_removal(db, space, person)
        fresh = self._the_whole_sequence(db, space, person)
        assert fresh.admitted_at is not None


class TestTheFeeGovernsAdmissionNotRowCreation:
    """Sophie was admitted to a A$5.99/month Collective for nothing.

    She had been a paid member, left voluntarily on 15 December, and
    accepted an invitation issued while the Collective was still free.
    The flag was on and the pricing was current; neither mattered,
    because no pricing function was reached on her path.

    The 402 sat inside ``if not existing:``, which assumed only a
    brand-new member could be admitted here. A returning member has a
    ``removed`` row, so they took the reactivation branch instead and
    arrived at membership without the fee being considered at all.

    The check now precedes both branches — the shape ``join_space``
    has always had and ``approve_access_request`` was corrected to.
    Nothing about the invitation's own history is consulted: an
    invitation issued before a price change is not a waiver, and there
    is no grandfathering here.
    """

    @pytest.fixture(autouse=True)
    def _enable_billing(self, monkeypatch):
        from app.core.config import settings
        monkeypatch.setattr(
            settings, "paid_collective_membership_enabled", True,
        )

    def _was_a_member_then_left(self, db, space, person, *, kind=None):
        """Her exact history: a member while the Collective was free,
        gone by her own choice."""
        db.add(SpaceMembership(
            id=f"sm_{uuid.uuid4().hex[:10]}", space_id=space.id,
            user_id=person.id, role=SpaceRole.learner,
            status=SpaceMembershipStatus.active, source="purchase",
        ))
        db.flush()
        membership_removal.end_membership(
            db, membership=_membership(db, space, person), space=space,
            actor_user_id=person.id,
            now=datetime(2026, 12, 15, 10, 0),
            decision=membership_removal.RemovalDecision(
                kind=kind or membership_removal.REMOVAL_VOLUNTARY,
            ),
            revoke_purchased_access=False, cancel_passes=False,
            cancel_future_bookings=False, note="left",
        )
        db.flush()

    def _invitation_predating_the_price_change(
        self, db, space, person, *, role=SpaceRole.learner,
    ):
        """Issued while the Collective was free, then the price is set
        — the ordering that makes this Sophie's case rather than an
        ordinary paid invitation."""
        token = str(uuid.uuid4())
        db.add(SpaceInvitation(
            id=f"inv_{uuid.uuid4().hex[:10]}", space_id=space.id,
            email=person.email.lower(), name="Sophie", role=role,
            invited_by_id=space.creator_id, token=token,
            sent_at=datetime(2026, 12, 10, 9, 0),
        ))
        db.flush()
        space.pricing_type = "paid_monthly"
        space.pricing_amount_cents = 599
        db.flush()
        return token

    def test_a_returning_member_is_sent_to_checkout(
        self, db, make_space, make_user,
    ):
        """THE REGRESSION, step for step."""
        space, sophie = make_space(), make_user()
        self._was_a_member_then_left(db, space, sophie)
        token = self._invitation_predating_the_price_change(
            db, space, sophie,
        )

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                token, db=db, current_user=sophie, background_tasks=None,
            )

        assert exc.value.status_code == 402
        assert exc.value.detail["code"] == "membership_payment_required"
        assert _membership(db, space, sophie).status == (
            SpaceMembershipStatus.removed
        ), "readmitted to a paid Collective without paying"

    def test_the_invitation_survives_the_refusal(
        self, db, make_space, make_user,
    ):
        """It is the eligibility she needs at checkout, so refusing
        must not spend it."""
        space, sophie = make_space(), make_user()
        self._was_a_member_then_left(db, space, sophie)
        token = self._invitation_predating_the_price_change(
            db, space, sophie,
        )
        with pytest.raises(HTTPException):
            accept_invite(
                token, db=db, current_user=sophie, background_tasks=None,
            )

        row = (
            db.query(SpaceInvitation)
            .filter(SpaceInvitation.token == token)
            .one()
        )
        assert row.accepted_at is None

    def test_she_can_still_be_readmitted_once_the_fee_is_paid(
        self, db, make_space, make_user,
    ):
        """The refusal is a door, not a wall — checkout must accept
        her, or the journey dead-ends."""
        from app.services.checkout_orchestration import (
            _membership_readmission_block,
        )
        space, sophie = make_space(), make_user()
        self._was_a_member_then_left(db, space, sophie)
        self._invitation_predating_the_price_change(db, space, sophie)

        assert _membership_readmission_block(
            db, user=sophie, space=space,
        ) is None

    def test_a_brand_new_member_is_still_sent_to_checkout(
        self, db, make_space, make_user,
    ):
        """The case that always worked, so the hoist cannot have
        broken it."""
        space, person = make_space(), make_user()
        token = self._invitation_predating_the_price_change(
            db, space, person,
        )

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                token, db=db, current_user=person, background_tasks=None,
            )
        assert exc.value.status_code == 402
        assert _membership(db, space, person) is None

    def test_a_free_collective_still_readmits_immediately(
        self, db, make_space, make_user,
    ):
        """No fee, no refusal. The hoist must not make every
        readmission conditional."""
        space, person = make_space(), make_user()
        self._was_a_member_then_left(db, space, person)
        token = str(uuid.uuid4())
        db.add(SpaceInvitation(
            id=f"inv_{uuid.uuid4().hex[:10]}", space_id=space.id,
            email=person.email.lower(), name="n", role=SpaceRole.learner,
            invited_by_id=space.creator_id, token=token, sent_at=datetime.utcnow(),
        ))
        db.flush()

        accept_invite(
            token, db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_a_caretaker_role_is_still_exempt(
        self, db, make_space, make_user,
    ):
        """A returning moderator is not a paying member."""
        space, person = make_space(), make_user()
        self._was_a_member_then_left(db, space, person)
        token = self._invitation_predating_the_price_change(
            db, space, person, role=SpaceRole.moderator,
        )

        accept_invite(
            token, db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_an_active_member_is_unaffected(
        self, db, make_space, make_user,
    ):
        """Already in, so the fee gate must not catch them — they are
        not being admitted to anything."""
        space, person = make_space(), make_user()
        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )
        space.pricing_type = "paid_monthly"
        db.flush()

        token = str(uuid.uuid4())
        db.add(SpaceInvitation(
            id=f"inv_{uuid.uuid4().hex[:10]}", space_id=space.id,
            email=person.email.lower(), name="n", role=SpaceRole.learner,
            invited_by_id=space.creator_id, token=token, sent_at=datetime.utcnow(),
        ))
        db.flush()

        accept_invite(
            token, db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_a_block_is_reported_as_a_block_not_as_a_fee(
        self, db, make_space, make_user,
    ):
        """Ordering: a blocked person must not be sent to pay for
        something they cannot have."""
        space, person = make_space(), make_user()
        self._was_a_member_then_left(
            db, space, person, kind=membership_removal.REMOVAL_BY_ADMIN,
        )
        token = self._invitation_predating_the_price_change(
            db, space, person,
        )

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                token, db=db, current_user=person, background_tasks=None,
            )
        assert exc.value.status_code == 409

    def test_a_freeze_still_refuses_before_the_fee(
        self, db, make_space, make_user,
    ):
        """Community Care keeps precedence over the fee."""
        space, person = make_space(), make_user()
        self._was_a_member_then_left(db, space, person)
        token = self._invitation_predating_the_price_change(
            db, space, person,
        )
        space.frozen_at = datetime.utcnow()
        space.frozen_until = None
        db.flush()

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                token, db=db, current_user=person, background_tasks=None,
            )
        assert exc.value.status_code == 403
        assert "temporarily paused" in exc.value.detail


# ===========================================================================
# Switching billing off must not open the free door — 30 December 2026
# ===========================================================================


class TestBillingOffClosesTheDoorRatherThanTheFee:
    """The rollback-safety correction, at every admission route.

    ``free_join_blocked_by_payment`` was *paid pricing* **and**
    ``paid_collective_membership_enabled``, so switching that flag off
    after launch removed the fee rather than the door: a paid
    Collective admitted people for nothing through direct joining,
    invitation acceptance and access-request approval simultaneously,
    while the checkout disappeared by the same switch. Unjoinable is
    the recoverable failure; free is not.

    Billing is **off** throughout — the suite default, and the state a
    rollback produces.

    Each test asserts the same three things the requirement names: an
    accurate refusal, the person's eligibility preserved unspent, and
    no membership created.
    """

    @pytest.fixture
    def paid_space(self, db, make_space):
        space = make_space()
        space.pricing_type = "paid_monthly"
        space.pricing_amount_cents = 599
        db.flush()
        return space

    # ── Invitation acceptance ─────────────────────────────────────

    def test_accepting_an_invitation_refuses_and_explains(
        self, db, paid_space, make_user,
    ):
        person = make_user()
        _invite(db, paid_space, person.email)

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                _invitation(db, paid_space).token,
                db=db, current_user=person, background_tasks=None,
            )

        assert exc.value.status_code == 503
        assert exc.value.detail["code"] == "membership_payment_unavailable"
        # Not "choose a membership" — there is none to choose.
        assert "temporarily unavailable" in exc.value.detail["message"]
        assert _membership(db, paid_space, person) is None

    def test_the_invitation_survives_the_outage(
        self, db, paid_space, make_user,
    ):
        """Unspent, so it still makes them eligible to buy when
        billing returns."""
        person = make_user()
        _invite(db, paid_space, person.email)

        with pytest.raises(HTTPException):
            accept_invite(
                _invitation(db, paid_space).token,
                db=db, current_user=person, background_tasks=None,
            )

        assert _invitation(db, paid_space).accepted_at is None

    def test_a_caretaker_invitation_is_still_unaffected(
        self, db, paid_space, make_user,
    ):
        """A moderator owes no membership fee, so no outage reaches
        them. The same exemption the flag-on case has."""
        person = make_user()
        _invite(db, paid_space, person.email, role="moderator")
        accept_invite(
            _invitation(db, paid_space).token,
            db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, paid_space, person).status == (
            SpaceMembershipStatus.active
        )

    def test_a_free_collective_is_untouched(
        self, db, make_space, make_user,
    ):
        """The whole point of refusing on pricing rather than on the
        flag: nothing changes for a Collective that charges nothing."""
        space = make_space()
        space.pricing_type = "free"
        db.flush()
        person = make_user()
        _invite(db, space, person.email)
        accept_invite(
            _invitation(db, space).token,
            db=db, current_user=person, background_tasks=None,
        )
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    # ── Access-request approval ───────────────────────────────────

    def test_approval_records_eligibility_and_admits_nobody(
        self, db, paid_space, make_user,
    ):
        person = make_user()
        req = _request_row(db, paid_space, person)
        out = _approve(db, paid_space, req.id)

        assert out["awaiting_payment"] is True
        assert _membership(db, paid_space, person) is None

    def test_the_approval_is_not_spent_by_the_outage(
        self, db, paid_space, make_user,
    ):
        """``admitted_at`` stays NULL, which is what the creator's
        'awaiting payment' list and the checkout's eligibility lookup
        both read."""
        person = make_user()
        req = _request_row(db, paid_space, person)
        _approve(db, paid_space, req.id)
        db.refresh(req)
        assert req.status == "approved"
        assert req.admitted_at is None

    def test_approval_on_a_free_collective_still_admits(
        self, db, make_space, make_user,
    ):
        space = make_space()
        space.pricing_type = "free"
        db.flush()
        person = make_user()
        req = _request_row(db, space, person)
        _approve(db, space, req.id)
        assert _membership(db, space, person).status == (
            SpaceMembershipStatus.active
        )

    # ── Rejoining, by both creator-led routes ─────────────────────

    def _former_member(self, db, space, person, **kw):
        """Somebody who joined while this Collective was free, and left.

        The history that actually produces a removed row on a paid
        Collective: the door itself now refuses a paid admission, so
        the setup cannot use it. Pricing is restored afterwards, which
        is the state a rejoin attempt meets.
        """
        paid = space.pricing_type
        space.pricing_type = "free"
        db.flush()
        row = _joined_then_removed(db, space, person, **kw)
        space.pricing_type = paid
        db.flush()
        return row

    def test_rejoining_by_invitation_refuses_rather_than_readmits(
        self, db, paid_space, make_user,
    ):
        person = make_user()
        self._former_member(db, paid_space, person, kind="voluntary")
        _invite(db, paid_space, person.email)

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                _invitation(db, paid_space).token,
                db=db, current_user=person, background_tasks=None,
            )

        assert exc.value.status_code == 503
        assert _membership(db, paid_space, person).status == (
            SpaceMembershipStatus.removed
        ), "a removed member was reactivated for nothing"

    def test_rejoining_by_approval_readmits_nobody(
        self, db, paid_space, make_user,
    ):
        person = make_user()
        self._former_member(db, paid_space, person, kind="voluntary")
        req = _request_row(db, paid_space, person)
        out = _approve(db, paid_space, req.id)

        assert out["awaiting_payment"] is True
        assert _membership(db, paid_space, person).status == (
            SpaceMembershipStatus.removed
        )

    def test_a_block_is_still_the_answer_it_always_was(
        self, db, paid_space, make_user,
    ):
        """Somebody barred is told they are barred, not told to come
        back when payments return.

        It is refused even earlier than the fee question — the creator
        cannot issue the invitation at all — so the outage never enters
        into it. Every refusal except the fee is unconditional, and the
        billing flag moves none of them.
        """
        person = make_user()
        self._former_member(db, paid_space, person,
                            kind="creator", blocked=True)

        with pytest.raises(HTTPException) as exc:
            _invite(db, paid_space, person.email)

        assert exc.value.status_code == 409
        assert "blocked from rejoining" in str(exc.value.detail)

    def test_community_care_still_refuses_before_the_fee(
        self, db, paid_space, make_user,
    ):
        """A frozen Collective takes no new members through any door,
        and says so — the outage must not relabel a moderation
        refusal as a billing one."""
        person = make_user()
        _invite(db, paid_space, person.email)
        paid_space.frozen_at = datetime.utcnow()
        db.flush()

        with pytest.raises(HTTPException) as exc:
            accept_invite(
                _invitation(db, paid_space).token,
                db=db, current_user=person, background_tasks=None,
            )

        assert exc.value.status_code != 503, (
            "a Community Care freeze was reported as a payments outage"
        )
        assert _membership(db, paid_space, person) is None
        assert _invitation(db, paid_space).accepted_at is None
