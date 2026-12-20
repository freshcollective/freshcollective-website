"""§1 and §2 — who gets paid for a membership, and who does not.

Two findings, both predating Stage 5A and both about money leaving
Fresh Collective:

1. **A blocked payment was payable.** ``compute_payable_summary``
   selects ``payout_status='pending'`` and does not look at
   ``fulfilment_status``, so a payment that was collected and never
   fulfilled counted toward a manual-payout creator's balance. The
   correction is one row's ``payout_status``, not a change to that
   shared query: ``held`` already means "payout is on hold" and was
   never used.

2. **A fulfilled Connect payment was never transferred.**
   ``mark_transfer_owed`` is called by the finite-plan handlers and by
   the generic pay-in-full checkout handler; membership events are
   claimed by their own chain, which never called it. Connect-routed
   membership revenue sat at ``awaiting_payment`` for ever.

The tests that matter most here are the negative ones. Paying a
creator for a membership the member never received is the failure, and
it is silent.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest

from app.models.collective_membership import (
    CollectiveMembership, CollectiveMembershipStatus,
)
from app.models.payment import (
    ConnectTransferStatus, PaymentFulfilmentStatus, PayoutModel, PayoutStatus,
)
from app.services import collective_membership_lifecycle as lifecycle
from app.services import payout_batch_orchestration as payouts

NOW = datetime(2026, 12, 20, 12, 0, 0)
BEFORE = NOW - timedelta(days=2)
AFTER = NOW + timedelta(minutes=5)


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def space(db, make_space, make_user):
    creator = make_user(role="creator")
    s = make_space(creator=creator)
    s.pricing_type = "paid_monthly"
    s.pricing_amount_cents = 2_900
    s.pricing_currency = "AUD"
    db.flush()
    return s


@pytest.fixture
def buyer(make_user):
    return make_user()


def _agreement(db, space, user, *, payout_model=PayoutModel.manual.value,
               interval="month", **kw):
    row = CollectiveMembership(
        id=_uid("cm"), user_id=user.id, space_id=space.id,
        status=CollectiveMembershipStatus.pending.value,
        interval=interval, interval_count=1, amount_cents=2_900,
        currency="AUD", platform_fee_basis_points=800, stripe_mode="test",
        creator_user_id=space.creator_id,
        payout_model=payout_model,
        connect_destination_account_id=(
            "acct_test_1" if payout_model == PayoutModel.connect.value else None
        ),
        created_at=NOW - timedelta(hours=1), updated_at=NOW, **kw,
    )
    db.add(row); db.flush()
    return row


def _activate(db, agreement, *, invoice, paid_at=BEFORE):
    return lifecycle.activate_from_first_invoice(
        db, subscription=agreement, invoice_id=invoice,
        invoice_amount_cents=2_900, invoice_currency="AUD",
        stripe_subscription_id=None, charge_id="ch_1",
        payment_intent_id="pi_1", period_start=None, period_end=None,
        now=NOW, paid_at=paid_at,
    )


# ---------------------------------------------------------------------------
# §1 — a blocked payment pays nobody
# ---------------------------------------------------------------------------


class TestABlockedPaymentIsNotPayable:
    def test_it_is_held_rather_than_pending(self, db, space, buyer):
        space.frozen_at = NOW
        db.flush()
        agreement = _agreement(db, space, buyer)
        outcome = _activate(db, agreement, invoice="in_held_1", paid_at=AFTER)

        assert outcome.needs_attention is not None
        assert outcome.transaction is not None
        assert outcome.transaction.payout_status == PayoutStatus.held

    def test_it_is_excluded_from_the_creators_payable_balance(
        self, db, space, buyer,
    ):
        """The finding, stated as money: before this, it counted."""
        space.frozen_at = NOW
        db.flush()
        agreement = _agreement(db, space, buyer)
        _activate(db, agreement, invoice="in_held_2", paid_at=AFTER)

        summary = payouts.compute_payable_summary(
            db, creator_user_id=space.creator_id, currency="AUD",
        )
        assert summary["payable_cents"] == 0
        assert summary["transaction_count"] == 0

    def test_a_fulfilled_payment_is_still_payable(self, db, space, buyer):
        """The correction must not withhold ordinary earnings."""
        agreement = _agreement(db, space, buyer)
        outcome = _activate(db, agreement, invoice="in_ok_1")

        assert outcome.needs_attention is None
        assert outcome.transaction.payout_status == PayoutStatus.pending
        summary = payouts.compute_payable_summary(
            db, creator_user_id=space.creator_id, currency="AUD",
        )
        assert summary["transaction_count"] == 1
        assert summary["payable_cents"] > 0

    def test_the_record_itself_stays_accurate(self, db, space, buyer):
        """Held changes payability, nothing else. The amounts and the
        fee split must stay true or the refund arithmetic breaks."""
        space.frozen_at = NOW
        db.flush()
        agreement = _agreement(db, space, buyer)
        txn = _activate(
            db, agreement, invoice="in_held_3", paid_at=AFTER,
        ).transaction
        assert txn.gross_amount_cents == 2_900
        assert txn.platform_fee_cents == 232
        assert txn.net_creator_amount_cents == 2_668
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked


# ---------------------------------------------------------------------------
# §2 — a fulfilled Connect payment reaches the transfer pipeline
# ---------------------------------------------------------------------------


class TestConnectMembershipEarnings:
    def test_a_fulfilled_payment_becomes_owed(self, db, space, buyer):
        agreement = _agreement(
            db, space, buyer, payout_model=PayoutModel.connect.value,
        )
        txn = _activate(db, agreement, invoice="in_conn_1").transaction
        assert txn.connect_transfer_status == (
            ConnectTransferStatus.pending.value
        ), "a fulfilled membership payment was never queued for transfer"

    def test_a_renewal_is_owed_too(self, db, space, buyer):
        """A renewal reaches the same function with its own invoice and
        its own ledger row; the creator is owed their share of it."""
        agreement = _agreement(
            db, space, buyer, payout_model=PayoutModel.connect.value,
        )
        _activate(db, agreement, invoice="in_conn_first")
        renewal = _activate(db, agreement, invoice="in_conn_renewal")
        assert renewal.transaction is not None
        assert renewal.transaction.connect_transfer_status == (
            ConnectTransferStatus.pending.value
        )

    def test_a_blocked_payment_never_becomes_owed(self, db, space, buyer):
        """The negative that matters: an unfulfilled purchase must not
        initiate a creator transfer."""
        space.frozen_at = NOW
        db.flush()
        agreement = _agreement(
            db, space, buyer, payout_model=PayoutModel.connect.value,
        )
        txn = _activate(
            db, agreement, invoice="in_conn_blocked", paid_at=AFTER,
        ).transaction
        assert txn.connect_transfer_status == (
            ConnectTransferStatus.awaiting_payment.value
        )

    def test_a_replayed_invoice_cannot_owe_a_second_transfer(
        self, db, space, buyer,
    ):
        """Two guards stand here — the ledger records no second row, and
        ``mark_transfer_owed`` refuses a row that is no longer
        ``awaiting_payment``. Either alone would do; both is the point."""
        agreement = _agreement(
            db, space, buyer, payout_model=PayoutModel.connect.value,
        )
        first = _activate(db, agreement, invoice="in_conn_dup")
        again = _activate(db, agreement, invoice="in_conn_dup")
        assert first.transaction is not None
        assert again.transaction is None
        assert first.transaction.connect_transfer_status == (
            ConnectTransferStatus.pending.value
        )

    def test_a_manual_creator_is_untouched_by_this(self, db, space, buyer):
        agreement = _agreement(db, space, buyer)
        txn = _activate(db, agreement, invoice="in_manual_1").transaction
        assert txn.payout_model == PayoutModel.manual.value
        assert txn.connect_transfer_status == (
            ConnectTransferStatus.not_applicable.value
        )


# ---------------------------------------------------------------------------
# §1 — the one-time path, verified rather than assumed
# ---------------------------------------------------------------------------


class TestAOneTimeMembershipPaysTheCreatorToo:
    """``activate_from_one_time_payment`` delegates to
    ``activate_from_first_invoice``, so transfer initiation *should*
    be inherited — but "should be inherited" is exactly the kind of
    assumption that turns out to be wrong, so it is asserted here
    against the real function.

    Checking it also found a genuine defect: the one-time path passed
    no ``paid_at``, so during a Community Care restriction the guard
    had no payment instant and withheld the membership as *uncertain*
    — which also excluded it from the automatic refund, leaving the
    buyer with neither access nor money. The instant now comes from
    the Stripe event, not the Session's ``created`` (which is when the
    page was opened, up to 24 hours earlier).
    """

    def _one_time(self, db, space, user, **kw):
        return _agreement(db, space, user, interval="one_time", **kw)

    def _activate_one_time(self, db, agreement, *, session, paid_at=BEFORE):
        return lifecycle.activate_from_one_time_payment(
            db, subscription=agreement, session_id=session,
            amount_cents=2_900, currency="AUD", charge_id="ch_ot",
            payment_intent_id="pi_ot", now=NOW, paid_at=paid_at,
        )

    def test_a_one_time_purchase_becomes_owed(self, db, space, buyer):
        space.pricing_type = "paid_one_time"
        db.flush()
        agreement = self._one_time(
            db, space, buyer, payout_model=PayoutModel.connect.value,
        )
        txn = self._activate_one_time(
            db, agreement, session="cs_ot_1",
        ).transaction
        assert txn is not None
        assert txn.connect_transfer_status == (
            ConnectTransferStatus.pending.value
        ), "a one-time membership never queued the creator's transfer"

    def test_it_is_classified_as_a_purchase_not_a_subscription(
        self, db, space, buyer,
    ):
        space.pricing_type = "paid_one_time"
        db.flush()
        agreement = self._one_time(db, space, buyer)
        txn = self._activate_one_time(
            db, agreement, session="cs_ot_2",
        ).transaction
        from app.models.payment import PaymentTransactionType
        assert txn.transaction_type == (
            PaymentTransactionType.member_collective_purchase
        )

    def test_a_blocked_one_time_purchase_pays_nobody(
        self, db, space, buyer,
    ):
        space.pricing_type = "paid_one_time"
        space.frozen_at = NOW
        db.flush()
        agreement = self._one_time(
            db, space, buyer, payout_model=PayoutModel.connect.value,
        )
        outcome = self._activate_one_time(
            db, agreement, session="cs_ot_3", paid_at=AFTER,
        )
        assert outcome.needs_attention is not None
        assert outcome.transaction.payout_status == PayoutStatus.held
        assert outcome.transaction.connect_transfer_status == (
            ConnectTransferStatus.awaiting_payment.value
        )

    def test_the_payment_instant_reaches_the_guard(self, db, space, buyer):
        """The defect this check found. With no instant the guard
        answers "uncertain", which withholds the membership *and*
        excludes it from the automatic refund."""
        from app.services import collective_membership_restrictions as cc
        space.pricing_type = "paid_one_time"
        space.frozen_at = NOW
        db.flush()
        agreement = self._one_time(db, space, buyer)
        outcome = self._activate_one_time(
            db, agreement, session="cs_ot_4", paid_at=AFTER,
        )
        assert outcome.needs_attention == cc.BLOCKED_FROZEN
        assert outcome.needs_attention in cc_refundable(), (
            "a blocked one-time payment must be refundable, not 'uncertain'"
        )

    def test_a_one_time_payment_made_before_a_freeze_still_admits(
        self, db, space, buyer,
    ):
        space.pricing_type = "paid_one_time"
        space.frozen_at = NOW
        db.flush()
        agreement = self._one_time(db, space, buyer)
        outcome = self._activate_one_time(
            db, agreement, session="cs_ot_5", paid_at=BEFORE,
        )
        assert outcome.needs_attention is None


def cc_refundable():
    from app.services.collective_membership_resolution import (
        REFUNDABLE_BLOCKS,
    )
    return REFUNDABLE_BLOCKS
