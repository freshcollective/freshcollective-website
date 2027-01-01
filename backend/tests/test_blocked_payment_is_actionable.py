"""F2 — an administrator can tell what still needs doing.

Recording that a payment was collected and delivered nothing is only
half a remediation. The other half is that somebody can act on it, and
acting needs one fact the transaction row did not carry: **is Stripe
still collecting?**

The two outcomes of a blocked first invoice look identical on the
transaction. The handler tries to cancel the SubscriptionSchedule, and
that attempt can fail:

* cancelled — no further instalments. What remains is the money
  already taken, which a human resolves at their own pace.
* **not** cancelled — the next instalment is coming, and this needs
  acting on before it lands rather than after.

Both rows read ``status=succeeded, fulfilment_status=blocked``. Before
this, telling them apart meant reading an ERROR log, because the plan
id was exposed and no admin endpoint reads a plan.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_blocked_payment_is_actionable.py
"""

from __future__ import annotations

import uuid

import pytest

from app.admin.routes import list_payments
from app.models.payment import (
    ConnectTransferStatus,
    PaymentFulfilmentStatus,
    PaymentProvider,
    PaymentTransaction,
    PaymentTransactionStatus,
    PaymentTransactionType,
    PayoutModel,
    PayoutStatus,
)
from app.models.payment_option_schedule import PaymentOptionSchedule
from app.models.payment_option import (
    PaymentOption, PaymentOptionStatus, PaymentOptionType,
)
from app.models.purchase_plan import PurchasePlan, PurchasePlanStatus


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


@pytest.fixture
def space(make_space):
    return make_space(status="active", is_public=True)


def _plan(db, space, member, status):
    opt = PaymentOption(
        id=_uid("po"), space_id=space.id,
        attaches_to_kind="space", attaches_to_id=space.id,
        name="Plan", payment_type=PaymentOptionType.one_time,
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
    plan = PurchasePlan(
        id=_uid("pplan"), member_user_id=member.id,
        payment_option_id=opt.id, payment_option_schedule_id=sched.id,
        space_id=space.id,
        status=PurchasePlanStatus(status), currency="AUD",
        installment_amount_cents=2500, installments_expected=4,
        installments_paid=1, total_expected_cents=10000,
        stripe_interval="week", stripe_interval_count=1,
        stripe_mode="test",
    )
    db.add(plan)
    db.flush()
    return plan


def _txn(db, *, plan=None, member=None, space=None,
         fulfilment=PaymentFulfilmentStatus.blocked, **over):
    values = dict(
        id=_uid("txn"),
        transaction_type=PaymentTransactionType.member_payment_option_purchase,
        status=PaymentTransactionStatus.succeeded,
        payment_provider=PaymentProvider.stripe,
        fulfilment_status=fulfilment,
        payer_user_id=(member.id if member else None),
        space_id=(space.id if space else None),
        currency="AUD", gross_amount_cents=2500,
        platform_fee_basis_points=800, platform_fee_cents=200,
        net_creator_amount_cents=2300, net_platform_amount_cents=200,
        payout_status=PayoutStatus.not_applicable,
        payout_model=PayoutModel.manual.value,
        connect_transfer_status=ConnectTransferStatus.not_applicable.value,
        stripe_mode="test",
        purchase_plan_id=(plan.id if plan else None),
    )
    values.update(over)
    row = PaymentTransaction(**values)
    db.add(row)
    db.commit()
    return row


def _blocked_rows(db, admin):
    return list_payments(
        fulfilment_status="blocked", _=admin, db=db,
    )


@pytest.fixture
def admin(make_user):
    return make_user(role="admin")


class TestTheTwoBlockedOutcomesAreDistinguishable:
    def test_a_confirmed_cancellation_reads_as_terminal(
        self, db, space, admin, make_user,
    ):
        member = make_user()
        plan = _plan(db, space, member, "cancelled")
        txn = _txn(db, plan=plan, member=member, space=space)

        row = next(r for r in _blocked_rows(db, admin) if r.id == txn.id)
        assert row.purchase_plan_status == "cancelled"
        assert row.further_collection_possible is False

    def test_a_failed_cancellation_reads_as_still_collecting(
        self, db, space, admin, make_user,
    ):
        """The row an operator has to reach before the next instalment.
        Without this field it is indistinguishable from the one above.
        """
        member = make_user()
        plan = _plan(db, space, member, "active")
        txn = _txn(db, plan=plan, member=member, space=space)

        row = next(r for r in _blocked_rows(db, admin) if r.id == txn.id)
        assert row.purchase_plan_status == "active"
        assert row.further_collection_possible is True

    @pytest.mark.parametrize(
        "status", ["pending_setup", "active", "payment_problem", "suspended"],
    )
    def test_every_live_status_counts_as_still_collecting(
        self, db, space, admin, make_user, status,
    ):
        member = make_user()
        plan = _plan(db, space, member, status)
        txn = _txn(db, plan=plan, member=member, space=space)
        row = next(r for r in _blocked_rows(db, admin) if r.id == txn.id)
        assert row.further_collection_possible is True

    @pytest.mark.parametrize("status", ["completed", "cancelled", "failed"])
    def test_every_terminal_status_counts_as_finished(
        self, db, space, admin, make_user, status,
    ):
        member = make_user()
        plan = _plan(db, space, member, status)
        txn = _txn(db, plan=plan, member=member, space=space)
        row = next(r for r in _blocked_rows(db, admin) if r.id == txn.id)
        assert row.further_collection_possible is False

    def test_a_payment_with_no_plan_says_so_rather_than_no(
        self, db, space, admin, make_user,
    ):
        """``None``, not ``False``. "Nothing more will be collected"
        and "this was never an instalment purchase" are different
        answers, and a reader should not have to infer which."""
        member = make_user()
        txn = _txn(db, member=member, space=space)
        row = next(r for r in _blocked_rows(db, admin) if r.id == txn.id)
        assert row.purchase_plan_status is None
        assert row.further_collection_possible is None


class TestResolutionIsVisible:
    def test_a_refund_shows_on_the_row(self, db, space, admin, make_user):
        """One of the two ways a blocked payment becomes resolved."""
        member = make_user()
        txn = _txn(
            db, member=member, space=space,
            refunded_amount_cents=2500,
            status=PaymentTransactionStatus.refunded,
        )
        rows = list_payments(_=admin, db=db)
        row = next(r for r in rows if r.id == txn.id)
        assert row.refunded_amount_cents == 2500

    def test_delivering_it_clears_it_from_the_blocked_list(
        self, db, space, admin, make_user,
    ):
        """The other way. The filter is a live query over the current
        state, not a worklist that has to be ticked off — so resolving
        the block is the whole remedy, with nothing to remember to
        clear."""
        member = make_user()
        txn = _txn(db, member=member, space=space)
        assert any(r.id == txn.id for r in _blocked_rows(db, admin))

        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        db.commit()
        assert not any(r.id == txn.id for r in _blocked_rows(db, admin))


class TestResolvingABlockCannotLeakMoney:
    """The requirement that resolving a block must not release funds
    for something undelivered.

    The guard is structural rather than procedural, which is why it
    holds: eligibility is read from ``fulfilment_status`` at the moment
    of payout, by both routes. There is no "cleared" flag to set, so
    there is nothing an operator can set by mistake.
    """

    def test_marking_it_applied_is_what_makes_it_payable(
        self, db, space, make_user,
    ):
        from app.services.payout_batch_orchestration import (
            compute_payable_summary,
        )

        creator = make_user(role="creator")
        common = dict(
            creator_user_id=creator.id,
            payout_status=PayoutStatus.pending,
            payout_model=PayoutModel.manual.value,
        )
        txn = _txn(db, space=space, **common)
        assert compute_payable_summary(
            db, creator_user_id=creator.id, currency="AUD",
        )["payable_cents"] == 0

        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        db.commit()
        assert compute_payable_summary(
            db, creator_user_id=creator.id, currency="AUD",
        )["payable_cents"] == 2300

    def test_the_connect_route_asks_the_same_question(
        self, db, space, make_user,
    ):
        """Both payout routes read the same field at the same moment,
        so neither can be resolved into paying out a purchase the
        member never received."""
        from unittest.mock import patch

        from app.services import connect_transfers as ct

        creator = make_user(role="creator")
        txn = _txn(
            db, space=space, creator_user_id=creator.id,
            payout_model=PayoutModel.connect.value,
            connect_destination_account_id="acct_1Test",
            connect_transfer_status=ConnectTransferStatus.pending.value,
            provider_charge_id="ch_test",
        )

        class _Fake:
            def __init__(self):
                self.calls = []
                outer = self

                class _T:
                    @staticmethod
                    def create(**kw):
                        outer.calls.append(kw)
                        return {"id": "tr_x"}
                self.Transfer = _T

        fake = _Fake()
        with patch("app.services.connect_transfers.get_stripe", return_value=fake):
            assert ct.execute_transfer(
                db, payment_transaction_id=txn.id,
            ).status == ct.SKIPPED
        assert fake.calls == []

        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        db.commit()
        with patch("app.services.connect_transfers.get_stripe", return_value=fake):
            ct.execute_transfer(db, payment_transaction_id=txn.id)
        assert len(fake.calls) == 1
