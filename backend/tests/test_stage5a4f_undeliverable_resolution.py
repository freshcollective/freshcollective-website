"""§2 — returning money for a membership that cannot be delivered.

One narrowly defined situation: a **new** purchase succeeded, a
Community Care freeze or closure stands between the buyer and
admission, and so the membership cannot be delivered. Then the billing
stops and the money goes back.

Everything these tests guard is about staying narrow. The failure that
matters is not "the refund did not happen" — it is a refund happening
for a removal, a ban, an uncertain payment, or an established member's
renewal, none of which are FC failing to deliver anything.

No live Stripe: every call is patched, and the suite's own guard
refuses real ones by default.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.payment import (
    PaymentProvider, PaymentTransaction, PaymentTransactionStatus,
    PaymentTransactionType,
)
from app.models.platform import SpaceMembership, SpaceMembershipStatus
from app.models.refund_operation import (
    RefundOperation, RefundOperationTerminalStatus,
)
from app.services import collective_membership_resolution as resolution
from app.services import collective_membership_restrictions as restrictions

NOW = datetime(2026, 12, 20, 12, 0, 0)
INVOICE = "in_undeliverable_1"


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def frozen_space(db, make_space, make_user):
    creator = make_user(role="creator")
    s = make_space(creator=creator)
    s.pricing_type = "paid_monthly"
    s.pricing_amount_cents = 2_900
    s.pricing_currency = "AUD"
    s.frozen_at = NOW - timedelta(days=1)
    db.flush()
    return s


@pytest.fixture
def buyer(make_user):
    return make_user()


@pytest.fixture
def agreement(db, frozen_space, buyer):
    row = CollectiveMembership(
        id=_uid("cm"), user_id=buyer.id, space_id=frozen_space.id,
        status=CollectiveMembershipStatus.pending.value,
        interval="month", interval_count=1, amount_cents=2_900,
        currency="AUD", platform_fee_basis_points=800, stripe_mode="test",
        stripe_subscription_id="sub_live_1",
        created_at=NOW - timedelta(hours=2), updated_at=NOW,
    )
    db.add(row); db.flush()
    return row


@pytest.fixture
def payment(db, frozen_space, buyer):
    txn = PaymentTransaction(
        id=_uid("txn"),
        transaction_type=PaymentTransactionType.member_collective_subscription,
        status=PaymentTransactionStatus.succeeded,
        payment_provider=PaymentProvider.stripe,
        payer_user_id=buyer.id, space_id=frozen_space.id,
        currency="AUD", gross_amount_cents=2_900,
        platform_fee_basis_points=800, platform_fee_cents=232,
        net_platform_amount_cents=232, net_creator_amount_cents=2_668,
        provider_invoice_id=INVOICE, provider_charge_id="ch_1",
        refunded_amount_cents=0,
    )
    db.add(txn); db.flush()
    return txn


def _resolve(db, agreement, reason=restrictions.BLOCKED_FROZEN):
    return resolution.resolve_undeliverable_membership(
        db, agreement=agreement, blocked_reason=reason,
        invoice_id=INVOICE, now=NOW,
    )


def _ops(db):
    return db.query(RefundOperation).all()


class TestTheHappyPathStopsBillingAndReturnsTheMoney:
    def test_it_cancels_at_stripe_then_refunds_in_full(
        self, db, agreement, payment,
    ):
        with patch("stripe.Subscription.delete") as cancel, \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 return_value=SimpleNamespace(id="re_1"),
             ) as refund:
            out = _resolve(db, agreement)

        assert out is not None
        assert out.billing_stopped is True
        assert out.refund_started is True
        cancel.assert_called_once_with("sub_live_1")
        assert refund.call_args.kwargs["amount_cents"] == 2_900

    def test_the_refund_is_recorded_as_system_initiated(
        self, db, agreement, payment,
    ):
        """Nobody asked for it. A ledger saying a member requested this
        would be a false record of who decided."""
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 return_value=SimpleNamespace(id="re_1"),
             ):
            _resolve(db, agreement)

        ops = _ops(db)
        assert len(ops) == 1
        assert ops[0].requested_by_user_id is None
        assert ops[0].reason == resolution.REASON_UNDELIVERABLE
        assert ops[0].terminal_status == (
            RefundOperationTerminalStatus.accepted.value
        )
        assert ops[0].requested_amount_cents == 2_900

    def test_the_agreement_stops_being_billable(self, db, agreement, payment):
        """A locally pending agreement stops nothing at Stripe, which
        is exactly why the cancellation has to be real."""
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 return_value=SimpleNamespace(id="re_1"),
             ):
            _resolve(db, agreement)
        assert agreement.status == CollectiveMembershipStatus.cancelled.value

    def test_the_buyer_is_told_the_refund_is_on_its_way(
        self, db, agreement, payment,
    ):
        """Not that it has arrived. Card refunds take days, and
        ``purchase.refunded`` is the separate message that says it
        landed."""
        from app.comms.models import CommunicationEvent
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 return_value=SimpleNamespace(id="re_1"),
             ):
            _resolve(db, agreement)
        events = (
            db.query(CommunicationEvent)
            .filter(
                CommunicationEvent.event_type
                == "collective.membership.purchase_undeliverable",
            )
            .all()
        )
        assert len(events) == 1
        assert events[0].payload["refund_pending"] is True
        assert events[0].payload["refund_amount_label"] == "A$29"


class TestTheTwoOutcomesAreTrackedApart:
    def test_a_failed_cancellation_does_not_block_the_refund(
        self, db, agreement, payment,
    ):
        """The money is owed either way. Holding it hostage to a Stripe
        outage would punish the buyer for our problem."""
        with patch("stripe.Subscription.delete",
                   side_effect=RuntimeError("stripe down")), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 return_value=SimpleNamespace(id="re_1"),
             ):
            out = _resolve(db, agreement)

        assert out.billing_stopped is False
        assert out.billing_error is not None
        assert out.refund_started is True
        assert out.unresolved is True

    def test_a_failed_refund_is_recorded_not_lost(
        self, db, agreement, payment,
    ):
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 side_effect=RuntimeError("stripe down"),
             ):
            out = _resolve(db, agreement)

        assert out.refund_started is False
        assert out.refund_error is not None
        assert out.unresolved is True
        assert _ops(db)[0].terminal_status == (
            RefundOperationTerminalStatus.failed.value
        )

    def test_no_message_is_sent_when_the_refund_failed(
        self, db, agreement, payment,
    ):
        """It would say money was on its way when it was not."""
        from app.comms.models import CommunicationEvent
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 side_effect=RuntimeError("stripe down"),
             ):
            _resolve(db, agreement)
        assert db.query(CommunicationEvent).filter(
            CommunicationEvent.event_type
            == "collective.membership.purchase_undeliverable",
        ).count() == 0


class TestItIsSafeToRunEveryFifteenMinutes:
    def test_a_second_pass_does_not_refund_twice(
        self, db, agreement, payment,
    ):
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 return_value=SimpleNamespace(id="re_1"),
             ) as refund:
            _resolve(db, agreement)
            second = _resolve(db, agreement)

        assert refund.call_count == 1
        assert second.refund_already_handled is True
        assert len(_ops(db)) == 1

    def test_a_confirmed_refund_is_not_repeated(
        self, db, agreement, payment,
    ):
        db.add(RefundOperation(
            id=_uid("refop"), payment_transaction_id=payment.id,
            requested_by_user_id=None, requested_at=NOW,
            reason=resolution.REASON_UNDELIVERABLE,
            requested_amount_cents=2_900,
            expected_cumulative_refunded_amount_cents=2_900,
            stripe_identifier_kind="charge", stripe_identifier_value="ch_1",
            terminal_status=(
                RefundOperationTerminalStatus.webhook_confirmed.value
            ),
            created_at=NOW, updated_at=NOW,
        ))
        db.flush()
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
             ) as refund:
            out = _resolve(db, agreement)
        refund.assert_not_called()
        assert out.refund_already_handled is True

    def test_cancelling_an_already_cancelled_agreement_is_a_no_op(
        self, db, agreement, payment,
    ):
        agreement.status = CollectiveMembershipStatus.cancelled.value
        db.flush()
        with patch("stripe.Subscription.delete") as cancel, \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 return_value=SimpleNamespace(id="re_1"),
             ):
            out = _resolve(db, agreement)
        cancel.assert_not_called()
        assert out.billing_stopped is True


class TestItRefusesEverythingOutsideThePolicy:
    def test_an_uncertain_payment_moves_no_money(
        self, db, agreement, payment,
    ):
        """"Do not issue a refund based on uncertain payment
        information" — this is that rule, in one line."""
        with patch("stripe.Subscription.delete") as cancel, \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
             ) as refund:
            out = _resolve(
                db, agreement, reason=restrictions.BLOCKED_UNCERTAIN,
            )
        assert out is None
        cancel.assert_not_called()
        refund.assert_not_called()

    def test_a_removal_or_ban_moves_no_money(self, db, agreement, payment):
        """Somebody's deliberate decision about a person is not FC
        failing to deliver. Reported, never refunded."""
        with patch("stripe.Subscription.delete") as cancel, \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
             ) as refund:
            out = _resolve(db, agreement, reason="status_removed")
        assert out is None
        cancel.assert_not_called()
        refund.assert_not_called()

    def test_no_recorded_payment_means_no_refund(self, db, agreement):
        """No ledger row, no certainty, no money."""
        with patch("stripe.Subscription.delete") as cancel, \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
             ) as refund:
            out = _resolve(db, agreement)
        assert out is None
        cancel.assert_not_called()
        refund.assert_not_called()

    def test_a_payment_with_no_stripe_identifier_is_escalated(
        self, db, agreement, payment,
    ):
        payment.provider_charge_id = None
        payment.provider_payment_intent_id = None
        db.flush()
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
             ) as refund:
            out = _resolve(db, agreement)
        refund.assert_not_called()
        assert out.refund_error is not None
        assert out.unresolved is True


class TestEstablishedMembersAreUntouched:
    def test_a_renewal_never_reaches_the_resolution_path(
        self, db, frozen_space, buyer,
    ):
        """The guard upstream returns early for anybody already in, so
        a renewal during a freeze is not even blocked — let alone
        refunded."""
        db.add(SpaceMembership(
            id=_uid("sm"), space_id=frozen_space.id, user_id=buyer.id,
            role="learner", status=SpaceMembershipStatus.active,
            source="joined",
        ))
        db.flush()
        assert restrictions.admission_blocked(
            db, space=frozen_space, user_id=buyer.id,
            paid_at=NOW + timedelta(days=1),
        ) is None

    def test_a_payment_made_before_the_freeze_is_not_refunded(
        self, db, frozen_space, buyer,
    ):
        assert restrictions.admission_blocked(
            db, space=frozen_space, user_id=buyer.id,
            paid_at=NOW - timedelta(days=5),
        ) is None


class TestRepeatedRestrictions:
    def test_a_second_freeze_does_not_refund_an_already_resolved_buyer(
        self, db, agreement, payment,
    ):
        """Freezes can be applied, lifted and applied again. The
        refund's own record is what stops the second one paying out
        twice."""
        with patch("stripe.Subscription.delete"), \
             patch(
                 "app.services.stripe_refund_orchestration.create_refund",
                 return_value=SimpleNamespace(id="re_1"),
             ) as refund:
            _resolve(db, agreement)
            # The freeze lifts and returns.
            db.refresh(agreement)
            _resolve(db, agreement, reason=restrictions.BLOCKED_CLOSED)
        assert refund.call_count == 1
