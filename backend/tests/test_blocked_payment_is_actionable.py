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


class TestNoOperatorCanDeclareSomethingDelivered:
    """``applied`` is earned, not set.

    The payable test above shows that marking a row ``applied`` makes
    it payable — which is correct, and is also exactly why nothing
    outside the fulfilment path may write it. If an administrator
    could flip the field to clear a blocked row from their list, they
    would be paying a creator for an undelivered purchase with two
    clicks and no delivery.

    The guarantee is structural rather than procedural: there is no
    such endpoint. Pinned here because it is the kind of convenience
    that gets added later to "resolve" a stuck row.
    """

    def test_applied_is_only_written_where_fulfilment_actually_ran(self):
        """The rule is about the act, not the file.

        A first draft of this banned any write of ``fulfilment_status``
        from an admin or creator module, and caught the creator's
        manual **Grant Access** flow — which writes ``applied`` on the
        line after ``apply_intent`` returns, having genuinely created
        the entitlements. That is not the hole; it is the field working
        as intended, and a purchase really was delivered.

        What must never exist is a write of ``applied`` *without* the
        delivery: an endpoint that flips the flag to clear a blocked
        row off a list would pay a creator for nothing. So the
        assertion is that every such write sits in a function that
        actually applies an intent.
        """
        import ast
        import pathlib

        offenders: list[str] = []
        for root in (pathlib.Path("app/admin"), pathlib.Path("app/creator")):
            for path in root.rglob("*.py"):
                tree = ast.parse(path.read_text())
                for fn in ast.walk(tree):
                    if not isinstance(
                        fn, (ast.FunctionDef, ast.AsyncFunctionDef),
                    ):
                        continue
                    applies = any(
                        isinstance(n, ast.Call)
                        and getattr(n.func, "id", getattr(n.func, "attr", ""))
                        == "apply_intent"
                        for n in ast.walk(fn)
                    )
                    for node in ast.walk(fn):
                        if not isinstance(node, ast.Assign):
                            continue
                        hits = [
                            t for t in node.targets
                            if isinstance(t, ast.Attribute)
                            and t.attr == "fulfilment_status"
                        ]
                        if not hits:
                            continue
                        value = ast.unparse(node.value)
                        if "applied" in value and not applies:
                            offenders.append(
                                f"{path}:{node.lineno} in {fn.name}()"
                            )
        assert offenders == [], (
            "something declares a purchase delivered without "
            f"delivering it: {offenders}"
        )

    def test_the_admin_payload_is_read_only_about_fulfilment(self):
        """The schema carries the field outward; nothing carries it
        back. A request model accepting it would be the same hole by
        another route."""
        import inspect

        from app.admin import schemas as admin_schemas

        src = inspect.getsource(admin_schemas)
        for line in src.splitlines():
            if "fulfilment_status" in line and "Request" in line:
                raise AssertionError(f"request model accepts it: {line}")


class TestNothingUnresolvedDisappears:
    def test_a_late_invoice_row_is_discoverable_by_the_blocked_filter(
        self, db, space, admin, make_user,
    ):
        """The late-instalment row uses its own reason code, so this
        checks it lands in the same place an operator is already
        looking rather than in a category of its own."""
        member = make_user()
        plan = _plan(db, space, member, "cancelled")
        txn = _txn(
            db, plan=plan, member=member, space=space,
            fulfilment_blocked_reason="plan_cancelled_late_invoice",
        )
        rows = _blocked_rows(db, admin)
        assert any(r.id == txn.id for r in rows)
        row = next(r for r in rows if r.id == txn.id)
        assert row.fulfilment_blocked_reason == "plan_cancelled_late_invoice"
        assert row.further_collection_possible is False

    def test_it_stays_listed_until_it_is_resolved(
        self, db, space, admin, make_user,
    ):
        """No ageing-out, no acknowledgement that hides it. The filter
        is a live query over current state, so the only way off the
        list is to resolve the thing."""
        member = make_user()
        txn = _txn(db, member=member, space=space)
        for _ in range(3):
            assert any(r.id == txn.id for r in _blocked_rows(db, admin))

        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        db.commit()
        assert not any(r.id == txn.id for r in _blocked_rows(db, admin))


class TestAnUnresolvedRemovalIsVisibleToPlatformAdmin:
    """The F1 recovery case, from the administrator's side.

    When a removal leaves a plan live — Stripe refused the
    cancellation, or the plan's grants could not be read — somebody is
    being charged for a Collective they are not in. The durable signal
    for that was ``SpaceMembership.payment_action_required``, which
    appears on the *creator's* Removed People view and on no
    administrator surface at all.

    That made the state findable only by reading a log or running SQL,
    which is what "do not rely on warning logs for unresolved
    financial actions" rules out. Nothing else on the row marks it
    either: the instalments already collected are ``applied``, and
    legitimately so — they really were delivered, before the removal.

    Both causes produce the same observable state, so one flag answers
    both.
    """

    def _membership(self, db, space, member, status):
        from app.models.platform import SpaceMembership, SpaceRole

        db.add(SpaceMembership(
            id=_uid("sm"), space_id=space.id, user_id=member.id,
            role=SpaceRole.learner, status=status, source="joined",
        ))
        db.commit()

    def test_a_live_plan_for_a_removed_member_is_flagged(
        self, db, space, admin, make_user,
    ):
        from app.models.platform import SpaceMembershipStatus as SMS

        member = make_user()
        self._membership(db, space, member, SMS.removed)
        plan = _plan(db, space, member, "active")
        txn = _txn(
            db, plan=plan, member=member, space=space,
            fulfilment=PaymentFulfilmentStatus.applied,
        )

        row = next(
            r for r in list_payments(_=admin, db=db) if r.id == txn.id
        )
        assert row.further_collection_possible is True
        assert row.plan_member_removed is True

    def test_a_live_plan_for_a_current_member_is_not(
        self, db, space, admin, make_user,
    ):
        """The ordinary case, and the one that proves the flag means
        something: almost every live plan belongs to somebody still in
        the Collective."""
        from app.models.platform import SpaceMembershipStatus as SMS

        member = make_user()
        self._membership(db, space, member, SMS.active)
        plan = _plan(db, space, member, "active")
        txn = _txn(
            db, plan=plan, member=member, space=space,
            fulfilment=PaymentFulfilmentStatus.applied,
        )

        row = next(
            r for r in list_payments(_=admin, db=db) if r.id == txn.id
        )
        assert row.plan_member_removed is False

    def test_a_finished_plan_for_a_departed_member_is_not_flagged(
        self, db, space, admin, make_user,
    ):
        """A completed or cancelled plan belonging to somebody who has
        left is just history. Flagging it would bury the rows that
        need acting on."""
        from app.models.platform import SpaceMembershipStatus as SMS

        member = make_user()
        self._membership(db, space, member, SMS.removed)
        plan = _plan(db, space, member, "cancelled")
        txn = _txn(
            db, plan=plan, member=member, space=space,
            fulfilment=PaymentFulfilmentStatus.applied,
        )

        row = next(
            r for r in list_payments(_=admin, db=db) if r.id == txn.id
        )
        assert row.further_collection_possible is False
        assert row.plan_member_removed is False

    def test_a_payment_with_no_plan_is_not_flagged_either_way(
        self, db, space, admin, make_user,
    ):
        member = make_user()
        txn = _txn(db, member=member, space=space)
        row = next(
            r for r in list_payments(_=admin, db=db) if r.id == txn.id
        )
        assert row.plan_member_removed is None

    def test_it_stays_flagged_until_the_plan_stops(
        self, db, space, admin, make_user,
    ):
        """Derived, not stored — so there is no flag to clear and no
        way to mark it resolved without actually resolving it."""
        from app.models.platform import SpaceMembershipStatus as SMS
        from app.models.purchase_plan import PurchasePlanStatus as PPS

        member = make_user()
        self._membership(db, space, member, SMS.removed)
        plan = _plan(db, space, member, "active")
        txn = _txn(
            db, plan=plan, member=member, space=space,
            fulfilment=PaymentFulfilmentStatus.applied,
        )
        for _ in range(3):
            row = next(
                r for r in list_payments(_=admin, db=db) if r.id == txn.id
            )
            assert row.plan_member_removed is True

        plan.status = PPS.cancelled
        db.commit()
        row = next(
            r for r in list_payments(_=admin, db=db) if r.id == txn.id
        )
        assert row.plan_member_removed is False

    def test_readmitting_the_member_also_resolves_it(
        self, db, space, admin, make_user,
    ):
        """The other legitimate resolution. A creator who lifts the
        removal has made the plan correct again, and the flag follows
        the facts rather than needing a second action."""
        from app.models.platform import (
            SpaceMembership, SpaceMembershipStatus as SMS,
        )

        member = make_user()
        self._membership(db, space, member, SMS.removed)
        plan = _plan(db, space, member, "active")
        txn = _txn(
            db, plan=plan, member=member, space=space,
            fulfilment=PaymentFulfilmentStatus.applied,
        )
        assert next(
            r for r in list_payments(_=admin, db=db) if r.id == txn.id
        ).plan_member_removed is True

        row = db.query(SpaceMembership).filter(
            SpaceMembership.user_id == member.id,
            SpaceMembership.space_id == space.id,
        ).one()
        row.status = SMS.active
        db.commit()

        assert next(
            r for r in list_payments(_=admin, db=db) if r.id == txn.id
        ).plan_member_removed is False
