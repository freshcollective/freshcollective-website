"""A purchase nobody received does not pay the creator.

The payable queries selected on ``payout_status`` and never looked at
``fulfilment_status``, so a transaction Stripe collected and Fresh
Collective could not fulfil — no grants written at all — counted toward
a creator's payable balance and could enter a payout batch.

Deliberately a **query** condition rather than a stored hold, and the
reason is that most blocks are temporary. ``fulfilment_block_reasons``
divides them in two: the ``TEMPORARY_*`` family means "the payment
arrangement is fine, the data is not — fix it and let Stripe
re-deliver", and the handlers are idempotent so the purchase fulfils on
the retry. A query condition lets such a row become payable again by
itself the moment fulfilment succeeds. A stored hold would not, and
would additionally be unreliable: the generic
``checkout.session.completed`` path rewrites ``payout_status`` to
'pending' on every delivery.

Scope. This changes **payability only** — what may enter a payout
batch, and the pending-payout figures that must agree with it. No
earnings figure, no refund policy and no creator responsibility
changes; creators continue to manage ordinary refunds for their own
Offerings and Gatherings. Membership keeps its own ``held`` mechanism,
which is right there because a membership block is terminal rather
than recoverable.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest

from app.models.payment import (
    PaymentFulfilmentStatus, PaymentProvider, PaymentTransaction,
    PaymentTransactionStatus, PaymentTransactionType, PayoutModel,
    PayoutStatus,
)
from app.services import payout_batch_orchestration as payouts


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def creator(make_user):
    return make_user(role="creator")


@pytest.fixture
def buyer(make_user):
    return make_user()


def _txn(db, creator, buyer, *, fulfilment, gross=5_000, **kw):
    row = PaymentTransaction(
        id=_uid("txn"),
        transaction_type=PaymentTransactionType.member_payment_option_purchase,
        status=kw.pop("status", PaymentTransactionStatus.succeeded),
        payment_provider=PaymentProvider.stripe,
        fulfilment_status=fulfilment,
        payer_user_id=buyer.id,
        creator_user_id=creator.id,
        currency="AUD",
        gross_amount_cents=gross,
        platform_fee_basis_points=800,
        platform_fee_cents=round(gross * 0.08),
        net_platform_amount_cents=round(gross * 0.08),
        net_creator_amount_cents=gross - round(gross * 0.08),
        refunded_amount_cents=0,
        refunded_creator_amount_cents=0,
        payout_model=PayoutModel.manual.value,
        payout_status=PayoutStatus.pending,
        **kw,
    )
    db.add(row); db.flush()
    return row


def _summary(db, creator):
    return payouts.compute_payable_summary(
        db, creator_user_id=creator.id, currency="AUD",
    )


class TestBlockedPaymentsAreNotPayable:
    def test_a_blocked_payment_is_excluded(self, db, creator, buyer):
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.blocked)
        s = _summary(db, creator)
        assert s["payable_cents"] == 0
        assert s["transaction_count"] == 0

    def test_an_applied_payment_is_still_payable(self, db, creator, buyer):
        """The correction must not withhold legitimate earnings."""
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.applied)
        s = _summary(db, creator)
        assert s["transaction_count"] == 1
        assert s["payable_cents"] == 4_600

    def test_a_pending_fulfilment_is_untouched(self, db, creator, buyer):
        """``pending`` is the column default and the state of every
        historical row that never recorded a fulfilment outcome.
        Excluding only ``blocked`` is what keeps those payable, which
        is the whole "historical records unaffected" requirement."""
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.pending)
        assert _summary(db, creator)["transaction_count"] == 1

    def test_only_the_blocked_row_is_dropped(self, db, creator, buyer):
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.applied)
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.blocked)
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.pending)
        s = _summary(db, creator)
        assert s["transaction_count"] == 2
        assert s["payable_cents"] == 9_200


class TestRecoveryReinstatesPayability:
    def test_a_recovered_purchase_becomes_payable_again_by_itself(
        self, db, creator, buyer,
    ):
        """The reason this is a query condition and not a stored hold.

        Most blocks are temporary: the data is fixed, Stripe
        re-delivers, the handler writes ``applied``. Nothing has to
        remember to un-hold the row.
        """
        row = _txn(
            db, creator, buyer, fulfilment=PaymentFulfilmentStatus.blocked,
        )
        assert _summary(db, creator)["transaction_count"] == 0

        row.fulfilment_status = PaymentFulfilmentStatus.applied
        db.flush()

        s = _summary(db, creator)
        assert s["transaction_count"] == 1
        assert s["payable_cents"] == 4_600


class TestSelectionAndSummaryAgree:
    def test_a_batch_cannot_include_what_the_summary_excludes(
        self, db, creator, buyer,
    ):
        """If these two ever disagree, an admin sees a balance and then
        creates a batch for a different number."""
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.applied)
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.blocked)

        summary = _summary(db, creator)
        batch = payouts.create_payout_batch(
            db, creator=creator, currency="AUD",
            reference="test-batch", paid_at=datetime.utcnow(),
            submitted_total_cents=summary["payable_cents"],
            note=None, created_by=creator,
        )
        assert batch is not None
        assert summary["transaction_count"] == 1

    def test_the_blocked_row_is_not_marked_paid_by_a_batch(
        self, db, creator, buyer,
    ):
        """The record must stay accurate: a blocked payment that was
        never paid out must not be stamped as paid."""
        blocked = _txn(
            db, creator, buyer, fulfilment=PaymentFulfilmentStatus.blocked,
        )
        _txn(db, creator, buyer, fulfilment=PaymentFulfilmentStatus.applied)
        summary = _summary(db, creator)
        payouts.create_payout_batch(
            db, creator=creator, currency="AUD",
            reference="test-batch-2", paid_at=datetime.utcnow(),
            submitted_total_cents=summary["payable_cents"],
            note=None, created_by=creator,
        )
        db.refresh(blocked)
        assert blocked.payout_status == PayoutStatus.pending
        assert blocked.fulfilment_status == PaymentFulfilmentStatus.blocked
