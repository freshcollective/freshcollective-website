"""F1 — removing a member stops the instalments for what they lose.

The defect, stated plainly: a creator removal revoked the member's
bought Pathway access, cancelled their passes and released their future
bookings — and left the Stripe SubscriptionSchedule charging them for
all of it, every week, until the plan ran to term. The code knew. A 409
told the creator *"Stripe will keep collecting the remaining
instalments for access they no longer have"*, and a deferral comment
named the fix as held for a later batch.

What this file pins is the two-sided rule that replaced it:

* a plan whose grants the removal withdraws is **cancelled**; and
* a plan whose grants survive the removal is **left alone**.

The second half matters as much as the first. Offering entitlements are
untouched by removal (the table in ``services.membership_removal``), so
a plan buying only Offerings is still delivering exactly what the
member agreed to pay for. Cancelling it because they were removed from
the Collective would take away a payment arrangement for an intact
purchase — and unlike a missed cancellation, that cannot be undone,
because Stripe has already accepted it.

Not atomic, and not pretended to be
-----------------------------------
Each plan is its own provider call. Two cancelled and one refused is a
real outcome and is reported as one: the failures stay in a live status
because that is what Stripe will actually do next, and the removal
still completes, because a removal is often a safety decision and must
not be blocked by Stripe being unreachable.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_removal_cancels_affected_plans.py
"""

from __future__ import annotations

import uuid
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.creator.routes import remove_member_with_reason
from app.creator.schemas import RemoveMemberRequest
from app.models.payment_option import (
    PaymentOption, PaymentOptionStatus, PaymentOptionType,
)
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.models.platform import (
    SpaceMembership, SpaceMembershipStatus, SpaceRole,
)
from app.models.purchase_plan import PurchasePlan, PurchasePlanStatus
from app.models.user import User
from app.services import finite_plan_lifecycle as fpl

#: Patched at the point ``cancel_plan_by_admin`` reaches the provider.
CANCEL = "app.services.stripe_finite_plan.cancel_finite_subscription_schedule"


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def space(make_space):
    return make_space(status="active", is_public=True)


@pytest.fixture
def owner(db, space):
    return db.query(User).filter(User.id == space.creator_id).first()


@pytest.fixture
def member(db, space, make_user):
    user = make_user()
    db.add(SpaceMembership(
        id=_uid("sm"), space_id=space.id, user_id=user.id,
        role=SpaceRole.learner, status=SpaceMembershipStatus.active,
        source="joined",
    ))
    db.flush()
    return user


#: A plan granting an AccessPass — cancelled by removal, so affected.
GRANTS_A_PASS = {
    "version": 1, "entitlements": [],
    "access_passes": [{"pass_type": "term"}],
    "bookings": [], "offerings": [],
}

#: A plan granting only an Offering — untouched by removal, so NOT
#: affected. The member keeps the Offering and keeps paying for it.
GRANTS_ONLY_AN_OFFERING = {
    "version": 1, "entitlements": [], "access_passes": [], "bookings": [],
    "offerings": [{"offering_id": "off_1", "space_id": "sp_1"}],
}

#: A plan granting a bought Pathway entitlement — revoked by removal.
GRANTS_AN_ENTITLEMENT = {
    "version": 1, "entitlements": [{"pathway_id": "pw_1"}],
    "access_passes": [], "bookings": [], "offerings": [],
}


def _plan(db, space, member, *, grants=GRANTS_A_PASS,
          status="active", schedule_id=None):
    """A live plan with a provider schedule id, so cancelling it
    genuinely reaches the provider rather than short-circuiting."""
    opt = PaymentOption(
        id=_uid("po"), space_id=space.id,
        attaches_to_kind="space", attaches_to_id=space.id,
        name="Four weekly payments",
        payment_type=PaymentOptionType.one_time,
        status=PaymentOptionStatus.published,
        calculated_total_cents=10000, currency="AUD",
    )
    db.add(opt)
    db.flush()
    sched = PaymentOptionSchedule(
        id=_uid("sched"), payment_option_id=opt.id, name="Weekly x 4",
        schedule_type="recurring_installments", status="published",
        installment_amount_cents=2500, installment_count=4,
        stripe_interval="week", stripe_interval_count=1,
        total_amount_cents=10000, currency="AUD",
    )
    db.add(sched)
    db.flush()
    now = datetime.utcnow()
    plan = PurchasePlan(
        id=_uid("pplan"), member_user_id=member.id,
        payment_option_id=opt.id, payment_option_schedule_id=sched.id,
        space_id=space.id, status=PurchasePlanStatus(status),
        currency="AUD", installment_amount_cents=2500,
        installments_expected=4, installments_paid=1,
        total_expected_cents=10000, stripe_interval="week",
        stripe_interval_count=1, stripe_mode="test",
        # Unique per plan: the column carries a unique constraint,
        # which is itself worth knowing — one Stripe schedule can
        # never back two plans.
        provider_subscription_schedule_id=(
            schedule_id or _uid("sub_sched")
        ),
        snapshot_grants_json=grants,
        created_at=now, updated_at=now,
    )
    db.add(plan)
    db.flush()
    return plan


def _remove(db, space, member, actor, **kw):
    body = RemoveMemberRequest(
        reason=kw.pop("reason", "no_longer_required"),
        acknowledge_active_payment_plan=kw.pop("ack", True),
        **kw,
    )
    return remove_member_with_reason(
        space.slug, member.id, body, db=db, current_user=actor,
    )


def _status(db, plan_id):
    db.expire_all()
    return db.query(PurchasePlan).filter(PurchasePlan.id == plan_id).one().status


# ---------------------------------------------------------------------------
# The rule, both halves
# ---------------------------------------------------------------------------


class TestRemovalStopsTheInstalments:
    def test_the_provider_is_actually_asked_to_cancel(
        self, db, space, member, owner,
    ):
        """The assertion the fixture shape exists to make possible.

        A plan with no ``provider_subscription_schedule_id`` short-
        circuits before Stripe, so a test using one would pass whether
        or not the cancellation was wired up at all.
        """
        plan = _plan(db, space, member)
        with patch(CANCEL) as cancel:
            _remove(db, space, member, owner)
        cancel.assert_called_once()
        assert cancel.call_args.kwargs["plan"].id == plan.id

    def test_the_plan_ends_cancelled_and_stamped(
        self, db, space, member, owner,
    ):
        plan = _plan(db, space, member)
        with patch(CANCEL):
            _remove(db, space, member, owner)
        db.expire_all()
        row = db.query(PurchasePlan).filter(PurchasePlan.id == plan.id).one()
        assert row.status == PurchasePlanStatus.cancelled
        assert row.cancelled_at is not None
        assert "membership_ended:creator" in (row.cancelled_reason or "")

    @pytest.mark.parametrize(
        "grants", [GRANTS_A_PASS, GRANTS_AN_ENTITLEMENT],
    )
    def test_every_withdrawn_grant_kind_counts_as_affected(
        self, db, space, member, owner, grants,
    ):
        """A pass and a bought entitlement are both taken back by a
        creator removal, so a plan granting either must stop."""
        plan = _plan(db, space, member, grants=grants)
        with patch(CANCEL):
            _remove(db, space, member, owner)
        assert _status(db, plan.id) == PurchasePlanStatus.cancelled

    def test_all_of_several_affected_plans_are_cancelled(
        self, db, space, member, owner,
    ):
        """The multi-plan case the register required. The old
        enumerator returned at most one plan per member, which would
        have left the second collecting."""
        plans = [_plan(db, space, member) for _ in range(3)]
        with patch(CANCEL) as cancel:
            _remove(db, space, member, owner)
        assert cancel.call_count == 3
        for p in plans:
            assert _status(db, p.id) == PurchasePlanStatus.cancelled


class TestAnIntactPurchaseIsLeftAlone:
    def test_an_offerings_only_plan_keeps_collecting(
        self, db, space, member, owner,
    ):
        """The half that protects the member.

        Removal does not touch Offering entitlements, so this purchase
        is still being delivered in full. Cancelling it would end a
        payment arrangement for something the member still has — and
        Stripe cannot be asked to un-cancel.
        """
        plan = _plan(db, space, member, grants=GRANTS_ONLY_AN_OFFERING)
        with patch(CANCEL) as cancel:
            _remove(db, space, member, owner)
        cancel.assert_not_called()
        assert _status(db, plan.id) == PurchasePlanStatus.active

    def test_an_offerings_only_plan_raises_no_warning(
        self, db, space, member, owner,
    ):
        """Nothing will be cancelled, so there is nothing to consent
        to. Asking would train creators to click past a warning that
        does not apply."""
        _plan(db, space, member, grants=GRANTS_ONLY_AN_OFFERING)
        with patch(CANCEL):
            result = _remove(db, space, member, owner, ack=False)
        assert result.removed is True

    def test_a_mixed_set_cancels_only_the_affected_one(
        self, db, space, member, owner,
    ):
        """The discrimination, in one removal."""
        affected = _plan(db, space, member, grants=GRANTS_A_PASS)
        intact = _plan(db, space, member, grants=GRANTS_ONLY_AN_OFFERING)
        with patch(CANCEL) as cancel:
            _remove(db, space, member, owner)
        assert cancel.call_count == 1
        assert _status(db, affected.id) == PurchasePlanStatus.cancelled
        assert _status(db, intact.id) == PurchasePlanStatus.active

    def test_a_voluntary_departure_cancels_nothing(
        self, db, space, member, owner,
    ):
        """Leaving is not losing. A member who walks out keeps what
        they bought, so their plan keeps delivering and keeps
        collecting — the sweep is wired to ``revoke_purchased_access``
        precisely so the two endings differ here.
        """
        from app.services import membership_removal as mr

        plan = _plan(db, space, member)
        row = db.query(SpaceMembership).filter(
            SpaceMembership.user_id == member.id,
            SpaceMembership.space_id == space.id,
        ).one()
        with patch(CANCEL) as cancel:
            mr.end_membership(
                db, membership=row, space=space,
                actor_user_id=member.id, now=datetime.utcnow(),
                decision=mr.RemovalDecision(kind=mr.REMOVAL_VOLUNTARY),
                revoke_purchased_access=False,
                cancel_passes=False, cancel_future_bookings=False,
                note="left",
            )
        cancel.assert_not_called()
        assert _status(db, plan.id) == PurchasePlanStatus.active


# ---------------------------------------------------------------------------
# Provider failure
# ---------------------------------------------------------------------------


class TestRoutineRemovalWaitsForTheProvider:
    """Approved policy (2 Jan 2027): a routine removal does not
    complete while a cancellation is outstanding.

    The earlier implementation always completed the removal and set
    ``payment_action_required``. That was defensible — a removal is
    often a safety decision — but it made every removal a safety
    removal, and for an ordinary tidy-up there is no urgency that
    outweighs leaving somebody paying for access just taken from them.
    So the two cases are now separated by the classification that
    already exists, and only the behavioural one overrides.
    """

    def test_the_removal_is_refused(self, db, space, member, owner):
        _plan(db, space, member)
        with patch(CANCEL, side_effect=RuntimeError("stripe down")):
            with pytest.raises(HTTPException) as exc:
                _remove(db, space, member, owner, reason="no_longer_required")
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "payment_cancellation_outstanding"

    def test_the_member_stays(self, db, space, member, owner):
        _plan(db, space, member)
        with patch(CANCEL, side_effect=RuntimeError("stripe down")):
            with pytest.raises(HTTPException):
                _remove(db, space, member, owner, reason="no_longer_required")
        db.expire_all()
        row = db.query(SpaceMembership).filter(
            SpaceMembership.user_id == member.id,
            SpaceMembership.space_id == space.id,
        ).one()
        assert row.status == SpaceMembershipStatus.active

    def test_the_refusal_says_a_retry_is_safe_and_why(
        self, db, space, member, owner,
    ):
        _plan(db, space, member)
        _plan(db, space, member)
        calls: list[str] = []

        def _flaky(*, plan):
            calls.append(plan.id)
            if len(calls) == 2:
                raise RuntimeError("no")

        with patch(CANCEL, side_effect=_flaky):
            with pytest.raises(HTTPException) as exc:
                _remove(db, space, member, owner, reason="no_longer_required")
        detail = exc.value.detail
        assert detail["cancelled_payment_plans"] == 1
        assert detail["failed_payment_plans"] == 1
        assert detail["retry_safe"] is True

    def test_what_stripe_accepted_survives_the_refusal(
        self, db, space, member, owner,
    ):
        """The requirement that makes the ordering defensible.

        The successful cancellations are committed before the removal
        is judged, so a refusal does not roll back a local
        ``cancelled`` for a schedule Stripe has already terminated —
        which would leave the row lying about the provider.
        """
        first = _plan(db, space, member)
        second = _plan(db, space, member)

        def _flaky(*, plan):
            if plan.id == second.id:
                raise RuntimeError("no")

        with patch(CANCEL, side_effect=_flaky):
            with pytest.raises(HTTPException):
                _remove(db, space, member, owner, reason="no_longer_required")

        assert _status(db, first.id) == PurchasePlanStatus.cancelled
        assert _status(db, second.id) == PurchasePlanStatus.active

    def test_the_retry_picks_up_only_what_is_left(
        self, db, space, member, owner,
    ):
        """Safe retry, and cheap: an already-cancelled plan is no
        longer live, so it is not enumerated a second time and Stripe
        is not asked again."""
        first = _plan(db, space, member)
        second = _plan(db, space, member)

        def _flaky(*, plan):
            if plan.id == second.id:
                raise RuntimeError("no")

        with patch(CANCEL, side_effect=_flaky):
            with pytest.raises(HTTPException):
                _remove(db, space, member, owner, reason="no_longer_required")

        with patch(CANCEL) as cancel:
            result = _remove(
                db, space, member, owner, reason="no_longer_required",
            )
        assert cancel.call_count == 1
        assert cancel.call_args.kwargs["plan"].id == second.id
        assert result.removed is True
        assert _status(db, second.id) == PurchasePlanStatus.cancelled


class TestABehaviouralRemovalIsNotBlockedByStripe:
    """The other half of the policy. A creator acting on behaviour
    must be able to act now, and a provider outage is not a reason to
    keep somebody in a Collective."""

    def test_it_completes(self, db, space, member, owner):
        _plan(db, space, member)
        with patch(CANCEL, side_effect=RuntimeError("stripe down")):
            result = _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
            )
        assert result.removed is True
        db.expire_all()
        row = db.query(SpaceMembership).filter(
            SpaceMembership.user_id == member.id,
            SpaceMembership.space_id == space.id,
        ).one()
        assert row.status == SpaceMembershipStatus.removed

    def test_the_plan_is_left_live_rather_than_marked_cancelled(
        self, db, space, member, owner,
    ):
        """The one lie that would matter. Stripe is still going to
        charge this member; a row saying ``cancelled`` would hide
        exactly the case an operator has to find."""
        plan = _plan(db, space, member)
        with patch(CANCEL, side_effect=RuntimeError("stripe down")):
            _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
            )
        db.expire_all()
        row = db.query(PurchasePlan).filter(PurchasePlan.id == plan.id).one()
        assert row.status == PurchasePlanStatus.active
        assert row.cancelled_at is None

    def test_the_outcome_names_the_outstanding_financial_action(
        self, db, space, member, owner,
    ):
        """Required explicitly: a removal that proceeds despite a
        cancellation failure must say so, not complete silently."""
        _plan(db, space, member)
        with patch(CANCEL, side_effect=RuntimeError("stripe down")):
            result = _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
            )
        assert result.payment_action_required is True
        assert result.payment_plans_not_cancelled == 1
        assert "unable to cancel" in (result.payment_action_message or "").lower()

    def test_a_clean_behavioural_removal_reports_nothing_outstanding(
        self, db, space, member, owner,
    ):
        """The message must not appear when there is nothing to act
        on, or it stops meaning anything."""
        _plan(db, space, member)
        with patch(CANCEL):
            result = _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
            )
        assert result.payment_plans_not_cancelled == 0
        assert result.payment_action_message is None

    def test_it_is_flagged_durably_for_an_operator(
        self, db, space, member, owner,
    ):
        _plan(db, space, member)
        with patch(CANCEL, side_effect=RuntimeError("stripe down")):
            _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
            )
        db.expire_all()
        row = db.query(SpaceMembership).filter(
            SpaceMembership.user_id == member.id,
            SpaceMembership.space_id == space.id,
        ).one()
        assert row.payment_action_required is True

    def test_a_partial_failure_keeps_the_successes(
        self, db, space, member, owner,
    ):
        """Three plans, the middle one refused. Not atomic, and the
        point is that it is not: the two that succeeded stay cancelled,
        because no local rollback could un-cancel them at Stripe.
        """
        plans = [_plan(db, space, member) for _ in range(3)]
        calls: list[str] = []

        def _flaky(*, plan):
            calls.append(plan.id)
            if plan.id == plans[1].id:
                raise RuntimeError("stripe refused this one")

        with patch(CANCEL, side_effect=_flaky):
            _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
            )

        assert len(calls) == 3, "a failure must not abort the remaining plans"
        assert _status(db, plans[0].id) == PurchasePlanStatus.cancelled
        assert _status(db, plans[1].id) == PurchasePlanStatus.active
        assert _status(db, plans[2].id) == PurchasePlanStatus.cancelled

    def test_a_completed_safety_removal_is_never_reversed(
        self, db, space, member, owner,
    ):
        """Stated as policy because the tempting recovery is the wrong
        one: if every plan fails, the removal still stands. Undoing a
        safety decision to tidy up a billing problem would put somebody
        back in a Collective they were removed from.
        """
        plans = [_plan(db, space, member) for _ in range(2)]
        with patch(CANCEL, side_effect=RuntimeError("all down")):
            result = _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
                rejoin_blocked=True,
            )
        assert result.removed is True
        assert result.payment_plans_not_cancelled == 2
        db.expire_all()
        row = db.query(SpaceMembership).filter(
            SpaceMembership.user_id == member.id,
            SpaceMembership.space_id == space.id,
        ).one()
        assert row.status == SpaceMembershipStatus.removed
        assert row.rejoin_blocked is True
        for p in plans:
            assert _status(db, p.id) == PurchasePlanStatus.active


class TestRecoveryIsOrdinaryAndRepeatable:
    def test_the_admin_path_finishes_the_job(self, db, space, member, owner):
        """No new machinery: the failed plan is still live, so the
        existing convergent admin cancel path cancels it."""
        plan = _plan(db, space, member)
        with patch(CANCEL, side_effect=RuntimeError("stripe down")):
            _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
            )
        assert _status(db, plan.id) == PurchasePlanStatus.active

        db.expire_all()
        live = db.query(PurchasePlan).filter(PurchasePlan.id == plan.id).one()
        with patch(CANCEL):
            fpl.cancel_plan_by_admin(
                db, plan=live, admin_user_id=owner.id,
                reason="retry", note=None, now=datetime.utcnow(),
            )
        assert _status(db, plan.id) == PurchasePlanStatus.cancelled

    def test_the_sweep_is_a_no_op_once_everything_is_cancelled(
        self, db, space, member, owner,
    ):
        _plan(db, space, member)
        with patch(CANCEL):
            _remove(db, space, member, owner)
        with patch(CANCEL) as cancel:
            sweep = fpl.cancel_affected_plans_for_member(
                db, user_id=member.id, space_id=space.id,
                actor_user_id=owner.id, reason="again",
                now=datetime.utcnow(),
            )
        cancel.assert_not_called()
        assert sweep.cancelled == 0
        assert sweep.needs_attention is False


class TestAffectednessHasOneDefinition:
    def test_the_warning_count_equals_what_gets_cancelled(
        self, db, space, member, owner,
    ):
        """Pinned because the two used to be computed separately: the
        warning counted every live plan, the cancellation acts only on
        affected ones. A creator consenting to "2" must not get 1."""
        _plan(db, space, member, grants=GRANTS_A_PASS)
        _plan(db, space, member, grants=GRANTS_A_PASS)
        _plan(db, space, member, grants=GRANTS_ONLY_AN_OFFERING)

        with pytest.raises(HTTPException) as exc:
            _remove(db, space, member, owner, ack=False)
        shown = exc.value.detail["live_payment_plans"]

        with patch(CANCEL) as cancel:
            _remove(db, space, member, owner)
        assert shown == cancel.call_count == 2

    def test_an_unreadable_snapshot_is_not_guessed_at(
        self, db, space, member, owner,
    ):
        """Cancelling wrongly cannot be undone; failing to cancel can
        be fixed. So an unreadable snapshot is never cancelled on a
        guess — but it is not waved through either."""
        plan = _plan(db, space, member, grants=None)
        with patch(CANCEL) as cancel:
            with pytest.raises(HTTPException) as exc:
                _remove(db, space, member, owner, reason="no_longer_required")
        cancel.assert_not_called()
        assert _status(db, plan.id) == PurchasePlanStatus.active
        assert exc.value.detail["unverifiable_payment_plans"] == 1

    def test_an_unverifiable_plan_blocks_a_routine_removal(
        self, db, space, member, owner,
    ):
        """The approved rule applies to uncertainty, not only to
        failure. "We could not check" and "we could not cancel" leave
        the member in the same position — possibly still paying — so
        they stop a routine removal in the same way."""
        _plan(db, space, member, grants=None)
        with patch(CANCEL):
            with pytest.raises(HTTPException) as exc:
                _remove(db, space, member, owner, reason="no_longer_required")
        assert exc.value.detail["code"] == "payment_cancellation_outstanding"
        assert exc.value.detail["failed_payment_plans"] == 0

    def test_an_unverifiable_plan_is_recorded_when_urgent_proceeds(
        self, db, space, member, owner,
    ):
        """It must not be silently skipped. When a behavioural removal
        goes ahead anyway, the uncertainty becomes a durable flag on
        the membership row and is named in the outcome — not left in a
        log line nobody reads."""
        _plan(db, space, member, grants=None)
        with patch(CANCEL):
            result = _remove(
                db, space, member, owner,
                reason="inappropriate_behaviour", note="Abuse.",
            )
        assert result.payment_action_required is True
        assert result.payment_plans_not_cancelled == 1
        db.expire_all()
        row = db.query(SpaceMembership).filter(
            SpaceMembership.user_id == member.id,
            SpaceMembership.space_id == space.id,
        ).one()
        assert row.payment_action_required is True

    def test_an_unverifiable_plan_is_never_counted_as_unaffected(
        self, db, space, member,
    ):
        """The specific misrepresentation to avoid: reporting it as an
        intact Offerings-only purchase would tell an operator there is
        nothing to look at."""
        _plan(db, space, member, grants=None)
        affected, unaffected, unknown = fpl.affected_live_plans_for_member(
            db, user_id=member.id, space_id=space.id,
        )
        assert (len(affected), unaffected, unknown) == (0, 0, 1)

    def test_a_snapshot_granting_nothing_is_unknown_not_unaffected(
        self, db, space, member,
    ):
        """An empty snapshot is not an Offerings-only purchase. It is a
        plan that collects and delivers nothing, which no configuration
        should produce — so it is surfaced, not waved through."""
        plan = _plan(db, space, member, grants={
            "version": 1, "entitlements": [], "access_passes": [],
            "bookings": [], "offerings": [],
        })
        assert fpl.plan_grants_withdrawn_access(plan) is None

    def test_an_unknown_snapshot_version_is_unknown(
        self, db, space, member,
    ):
        plan = _plan(db, space, member, grants={"version": 2})
        assert fpl.plan_grants_withdrawn_access(plan) is None

    def test_only_live_plans_are_considered(self, db, space, member):
        """A completed or already-cancelled plan has nothing left to
        collect, so it is not a candidate however it was granted."""
        _plan(db, space, member, status="completed")
        _plan(db, space, member, status="cancelled")
        affected, unaffected, unknown = fpl.affected_live_plans_for_member(
            db, user_id=member.id, space_id=space.id,
        )
        assert (affected, unaffected, unknown) == ([], 0, 0)

    def test_another_members_plan_is_out_of_scope(
        self, db, space, member, owner, make_user,
    ):
        other = make_user()
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=other.id,
            role=SpaceRole.learner, status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()
        theirs = _plan(db, space, other)
        mine = _plan(db, space, member)

        with patch(CANCEL):
            _remove(db, space, member, owner)
        assert _status(db, mine.id) == PurchasePlanStatus.cancelled
        assert _status(db, theirs.id) == PurchasePlanStatus.active


class TestTheMoneyAlreadyTakenIsNotTouched:
    def test_no_refund_is_issued(self, db, space, member, owner):
        """Stopping future payments and returning past ones are
        different decisions. Only the first is automatic — the warning
        the creator acknowledged says so in terms."""
        _plan(db, space, member)
        with patch(CANCEL), patch("stripe.Refund.create") as refund:
            _remove(db, space, member, owner)
        refund.assert_not_called()

    def test_the_financial_record_is_unchanged_by_the_cancellation(
        self, db, space, member, owner,
    ):
        """Cancelling the arrangement must not rewrite what was
        already collected under it."""
        plan = _plan(db, space, member)
        before = (plan.installments_paid, plan.total_expected_cents,
                  plan.installment_amount_cents)
        with patch(CANCEL):
            _remove(db, space, member, owner)
        db.expire_all()
        row = db.query(PurchasePlan).filter(PurchasePlan.id == plan.id).one()
        assert (row.installments_paid, row.total_expected_cents,
                row.installment_amount_cents) == before


class TestNoRemovalPathBypassesTheSweep:
    """Moving the sweep out of ``end_membership`` must not have left a
    door open.

    The seam was chosen originally *because* every ending passed
    through it. The sweep now lives in the route instead — it has to,
    since a function that writes without committing cannot both commit
    what Stripe accepted and raise a 409 — so the "cannot forget"
    property has to be re-established by checking the callers.
    """

    def test_end_membership_has_exactly_two_callers(self):
        """Creator removal and voluntary departure. A third would need
        to decide the payment question for itself, and this failing is
        how that gets noticed."""
        import ast
        import pathlib

        callers: list[str] = []
        for path in pathlib.Path("app").rglob("*.py"):
            if path.name == "membership_removal.py":
                continue
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "attr", None) == "end_membership"
                ):
                    callers.append(str(path))
        # Files, not line numbers — a line number pins the shape of an
        # unrelated edit, and this is about which modules may end a
        # membership.
        assert sorted(set(callers)) == [
            "app/creator/routes.py",
            "app/spaces/routes.py",
        ], f"the set of removal paths changed: {sorted(set(callers))}"

    def test_the_creator_path_sweeps_before_it_ends_the_membership(self):
        """Order matters, not just presence: sweeping afterwards would
        make the 409 unreachable, because the membership would already
        be gone."""
        import ast
        import inspect

        from app.creator.routes import remove_member_with_reason

        tree = ast.parse(inspect.getsource(remove_member_with_reason))
        sweep = end = None
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", "")
            if name == "cancel_affected_plans_for_member":
                sweep = node.lineno
            elif name == "end_membership":
                end = node.lineno
        assert sweep is not None, "the creator path no longer sweeps"
        assert end is not None
        assert sweep < end, "the sweep must precede the removal"

    def test_the_deprecated_delete_endpoint_cannot_bypass_it(
        self, db, space, member, owner,
    ):
        """It delegates to the same function and can never acknowledge,
        so it stops at the acknowledgement door and never reaches a
        cancellation at all."""
        from app.creator.routes import remove_member as _legacy

        _plan(db, space, member)
        with patch(CANCEL) as cancel:
            with pytest.raises(HTTPException) as exc:
                _legacy(space.slug, member.id, db=db, current_user=owner)
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "acknowledgement_required"
        cancel.assert_not_called()

    def test_voluntary_departure_is_refused_while_a_plan_is_live(
        self, db, space, member,
    ):
        """The other caller's answer to the payment question, and the
        reason it needs no sweep: it refuses outright rather than
        cancelling anything. Asserted here so the two halves of the
        policy are visible together."""
        import inspect

        from app.spaces.routes import leave_collective

        src = inspect.getsource(leave_collective)
        assert "live_payment_plan" in src, (
            "voluntary departure no longer checks for a live plan; it "
            "would now end a membership while Stripe collects"
        )
