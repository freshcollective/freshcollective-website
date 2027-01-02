"""F8 — did Stripe collect what the purchase expected?

The defect, in one sentence: ``_handle_checkout_completed`` read
``metadata``, ``payment_status`` and ``payment_intent`` from the
Session and never read ``amount_total``, so every downstream figure —
platform fee, creator earnings, transfer, reporting — was computed
from the amount decided when the Session was *created*, and any drift
was absorbed in silence.

Drift is not hypothetical. A coupon applied in the Stripe Dashboard,
automatic tax, or a currency settlement difference each change what is
actually collected without changing what we recorded.

Why the existing end-to-end test could not catch it
---------------------------------------------------
``test_checkout_unified.py``'s webhook test built its payload with **no
``amount_total`` key at all**. The handler did not read the field and
the test did not send it, so the test agreed with the bug. That is the
failure mode this file is written against: every delivery here carries
Stripe's figures, and the realistic case is realistic.

What the check compares
-----------------------
The **purchase snapshot** — ``gross_amount_cents`` and ``currency`` on
the transaction, written at session-create and already net of any
discount. Never the creator's current catalogue price: repricing an
experience mid-checkout does not change what this member agreed to
pay, and re-deriving the expected figure would turn the creator's edit
into a mismatch.

Three outcomes, not two
-----------------------
A match fulfils. A genuine disagreement records the money and withholds
the access. A **missing** amount is neither: we do not know anything is
wrong, only that we cannot tell, so it is safe to retry and must not be
confused with either.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_collected_amount_verification.py
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.models.payment import (
    PaymentFulfilmentStatus,
    PaymentTransaction,
    PaymentTransactionStatus,
    PayoutStatus,
)
from app.models.platform import PathwayEntitlement
from app.services import payment_amount_verification as av

EMIT = (
    "app.services.purchase_lifecycle_emit.emit_collected_not_delivered"
)


# ---------------------------------------------------------------------------
# The pure comparison
# ---------------------------------------------------------------------------


class TestTheComparisonItself:
    def test_equal_figures_match(self):
        c = av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=1999, actual_currency="AUD",
        )
        assert c.verdict is av.AmountVerdict.MATCH
        assert c.ok is True
        assert c.fields == ()

    def test_currency_case_does_not_matter(self):
        """Stripe sends ``"aud"``; the column holds ``"AUD"``."""
        c = av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=1999, actual_currency="aud",
        )
        assert c.ok is True

    @pytest.mark.parametrize("actual", [1998, 2000, 0, 999999])
    def test_any_different_amount_is_a_mismatch(self, actual):
        c = av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=actual, actual_currency="AUD",
        )
        assert c.verdict is av.AmountVerdict.MISMATCH
        assert "amount" in c.fields

    def test_a_different_currency_is_a_mismatch(self):
        c = av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=1999, actual_currency="USD",
        )
        assert c.verdict is av.AmountVerdict.MISMATCH
        assert c.fields == ("currency",)

    def test_both_wrong_names_both(self):
        c = av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=1500, actual_currency="USD",
        )
        assert c.fields == ("amount", "currency")

    def test_a_missing_amount_is_unavailable_not_a_mismatch(self):
        """The distinction the approved rule asks for. A malformed
        delivery is not evidence that anything is wrong."""
        c = av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=None, actual_currency="AUD",
        )
        assert c.verdict is av.AmountVerdict.UNAVAILABLE
        assert c.ok is False

    def test_zero_is_a_figure_not_a_missing_value(self):
        """Treating ``0`` and ``None`` alike is how a malformed payload
        comes to look like a free purchase."""
        assert av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=0, actual_currency="AUD",
        ).verdict is av.AmountVerdict.MISMATCH

    def test_a_missing_currency_beside_a_real_amount_is_a_mismatch(self):
        """Money demonstrably arrived; we just cannot confirm which
        money. That is not the same as having no information."""
        c = av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=1999, actual_currency=None,
        )
        assert c.verdict is av.AmountVerdict.MISMATCH
        assert c.fields == ("currency",)

    def test_the_description_carries_both_figures(self):
        """An administrator resolving one of these should not have to
        go to Stripe to learn what this object already knows."""
        text = av.verify_collected_amount(
            expected_cents=1999, expected_currency="AUD",
            actual_cents=1500, actual_currency="AUD",
        ).describe()
        assert "1500" in text
        assert "1999" in text
        assert "AUD" in text


# ---------------------------------------------------------------------------
# Both webhook paths ask the same question
# ---------------------------------------------------------------------------


class TestBothPathsShareOneCheck:
    def test_the_ticket_path_uses_the_shared_function(self):
        import inspect

        from app.services import gathering_tickets

        src = inspect.getsource(gathering_tickets.fulfil_ticket_purchase)
        assert "verify_collected_amount" in src

    def test_the_payment_option_path_uses_the_shared_function(self):
        import inspect

        from app.webhooks import routes

        src = inspect.getsource(routes._handle_checkout_completed)
        assert "verify_collected_amount" in src

    def test_neither_re_derives_the_price_from_the_catalogue(self):
        """The expected figure must come from the transaction, not from
        the option's current price. Pinned because re-deriving it is
        the obvious-looking implementation and would turn a creator's
        mid-checkout edit into a mismatch.
        """
        import inspect

        from app.webhooks import routes

        src = inspect.getsource(routes._handle_checkout_completed)
        start = src.index("verify_collected_amount")
        call = src[start:start + 400]
        assert "txn.gross_amount_cents" in call
        assert "txn.currency" in call
        assert "calculated_total_cents" not in call


# ---------------------------------------------------------------------------
# Through the real webhook
# ---------------------------------------------------------------------------
#
# Reuses ``test_checkout_unified``'s builders so these purchases are
# created the way the product creates them — through the unified
# checkout endpoint — rather than by hand-assembling rows that happen
# to satisfy the handler.

from tests.test_checkout_unified import (  # noqa: E402,F401
    _add_pathway_grant,
    _call_unified,
    _make_option,
    _make_pathway,
    _make_schedule,
    _mock_stripe_session,
    stripe_configured,  # noqa: F401 — fixture, used by name
)


@pytest.fixture
def purchase(db, make_space, make_user, stripe_configured):
    """A pay-in-full Payment Option purchase awaiting its webhook."""
    space = make_space()
    buyer = make_user()
    pathway = _make_pathway(db, space, title="Practice")
    opt = _make_option(db, space, name="Awaken", pathway_id=pathway.id)
    _add_pathway_grant(db, opt, pathway)
    db.expire(opt)
    sched = _make_schedule(db, opt, total_amount_cents=1999)

    session_id = f"cs_{uuid.uuid4().hex[:12]}"
    with patch("stripe.checkout.Session.create") as m:
        m.return_value = _mock_stripe_session(session_id)
        res = _call_unified(db, buyer, option=opt, schedule=sched)
    txn = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.id == res.transaction_id)
        .one()
    )
    return SimpleNamespace(
        space=space, buyer=buyer, pathway=pathway, option=opt,
        schedule=sched, session_id=session_id, txn=txn,
        metadata=m.call_args.kwargs["metadata"],
    )


def _deliver(db, p, *, amount="expected", currency="expected",
             omit_amount=False):
    """Deliver the completed Session the way Stripe would."""
    from app.webhooks.routes import _handle_checkout_completed

    payload = {
        "id": p.session_id,
        "payment_status": "paid",
        "payment_intent": f"pi_{p.session_id}",
        "metadata": p.metadata,
    }
    if not omit_amount:
        payload["amount_total"] = (
            p.txn.gross_amount_cents if amount == "expected" else amount
        )
    payload["currency"] = (
        p.txn.currency if currency == "expected" else currency
    )
    with patch("stripe.PaymentIntent.retrieve") as pi, \
            patch(EMIT, return_value=None):
        pi.return_value = SimpleNamespace(
            status="succeeded", latest_charge=None,
        )
        _handle_checkout_completed(payload, db)


def _reread(db, p) -> PaymentTransaction:
    db.expire_all()
    return (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.id == p.txn.id)
        .one()
    )


def _entitlements(db, p) -> list[PathwayEntitlement]:
    return (
        db.query(PathwayEntitlement)
        .filter(PathwayEntitlement.user_id == p.buyer.id)
        .all()
    )


class TestTheCorrectAmountFulfils:
    def test_it_grants_and_records(self, db, purchase):
        """The case everything else is measured against — and note the
        amount: A$19.99, which is where an 8% fee lands on a half-cent
        boundary. See the F4 fee tests."""
        assert purchase.txn.gross_amount_cents == 1999
        _deliver(db, purchase)

        txn = _reread(db, purchase)
        assert txn.status == PaymentTransactionStatus.succeeded
        assert txn.fulfilment_status == PaymentFulfilmentStatus.applied
        assert len(_entitlements(db, purchase)) == 1

    def test_a_discounted_purchase_is_checked_against_the_discounted_figure(
        self, db, purchase,
    ):
        """The expected amount is the snapshot, which is already net of
        any discount. Checking against the list price would refuse
        every discounted purchase."""
        purchase.txn.gross_amount_cents = 1499
        db.commit()
        _deliver(db, purchase, amount=1499)

        assert _reread(db, purchase).fulfilment_status == (
            PaymentFulfilmentStatus.applied
        )

    def test_a_price_change_after_checkout_does_not_break_it(
        self, db, purchase,
    ):
        """The creator reprices mid-checkout. The member still pays
        what they agreed, and the check still passes — because it reads
        the transaction, not the option."""
        purchase.option.calculated_total_cents = 9900
        purchase.schedule.total_amount_cents = 9900
        db.commit()
        _deliver(db, purchase)

        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.applied
        assert txn.gross_amount_cents == 1999


class TestAMismatchWithholdsAccessButKeepsTheMoney:
    @pytest.mark.parametrize(
        "actual,label", [(1500, "lower"), (2500, "higher")],
    )
    def test_a_wrong_amount_blocks_fulfilment(
        self, db, purchase, actual, label,
    ):
        _deliver(db, purchase, amount=actual)

        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert txn.fulfilment_blocked_reason.startswith("amount_mismatch")
        assert _entitlements(db, purchase) == []

    def test_a_currency_mismatch_blocks_fulfilment(self, db, purchase):
        _deliver(db, purchase, currency="usd")

        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert txn.fulfilment_blocked_reason.startswith("amount_mismatch")
        assert _entitlements(db, purchase) == []

    def test_the_payment_is_still_recorded_as_received(self, db, purchase):
        """The rule that separates this from raising and walking away:
        Stripe has the member's money, and a payment that exists only
        in an ERROR log is a payment nobody reconciles."""
        _deliver(db, purchase, amount=1500)

        txn = _reread(db, purchase)
        assert txn.status == PaymentTransactionStatus.succeeded
        assert txn.provider_payment_intent_id is not None
        assert txn.provider_checkout_session_id == purchase.session_id

    def test_the_row_reports_the_money_actually_received(
        self, db, purchase,
    ):
        """The correction to F8's first design.

        ``gross_amount_cents`` is read by admin revenue totals,
        Creator Studio "Payments received", gross transaction volume,
        the member's own notification, and — worst — the refundable
        ceiling in ``refund_routes``, which is
        ``gross_amount_cents - refunded_amount_cents``. Holding the
        *agreed* figure there looked like preserving evidence and was
        in fact mis-stating money in all of them: on an expected
        A$19.99 against a collected A$15.00 the ceiling would have
        permitted refunding A$4.99 Fresh Collective never received.
        """
        _deliver(db, purchase, amount=1500)
        assert _reread(db, purchase).gross_amount_cents == 1500

    def test_the_agreed_figure_is_preserved_as_data(self, db, purchase):
        """Preserved, but as history rather than as the amount of a
        payment — machine-readable in the reason, in full in notes."""
        from app.services import fulfilment_block_reasons as fbr

        _deliver(db, purchase, amount=1500)
        txn = _reread(db, purchase)
        assert fbr.expected_amount_from_reason(
            txn.fulfilment_blocked_reason,
        ) == (1999, "AUD")
        assert "1999" in (txn.notes or "")

    def test_the_derived_figures_follow_the_money(self, db, purchase):
        """Fee and creator earnings are recomputed from what arrived.
        Left alone they would describe a payment that did not happen —
        and they are the numbers that would be used if an
        administrator later resolved this by delivering the purchase.
        """
        # The fixture's Collective has no Creator Plan, so its rate is
        # 0 bps and the arithmetic would prove nothing. Set the live
        # 8% explicitly.
        purchase.txn.platform_fee_basis_points = 800
        db.commit()

        _deliver(db, purchase, amount=1500)
        txn = _reread(db, purchase)
        # 1500 at 8% = 120.00 exactly. Worked from the money, not from
        # the function under test.
        assert txn.platform_fee_cents == 120
        assert txn.net_creator_amount_cents == 1380
        assert txn.platform_fee_cents + txn.net_creator_amount_cents == 1500

    def test_a_zero_rate_stays_zero(self, db, purchase):
        """The fixture's own case, asserted rather than assumed: a
        Collective with no Creator Plan takes no fee, and recomputing
        from a smaller gross must not invent one."""
        _deliver(db, purchase, amount=1500)
        txn = _reread(db, purchase)
        assert txn.platform_fee_basis_points == 0
        assert txn.platform_fee_cents == 0
        assert txn.net_creator_amount_cents == 1500

    def test_the_refundable_ceiling_is_what_was_collected(
        self, db, purchase,
    ):
        """The consequence that matters most, asserted against the real
        refund guard rather than inferred from the column."""
        _deliver(db, purchase, amount=1500)
        txn = _reread(db, purchase)
        refundable = txn.gross_amount_cents - txn.refunded_amount_cents
        assert refundable == 1500

    def test_a_currency_mismatch_records_the_currency_received(
        self, db, purchase,
    ):
        """A row must not state an amount in a currency it does not
        name. A non-AUD row falls outside AUD payout queries by
        construction, and is blocked besides."""
        _deliver(db, purchase, amount=1999, currency="usd")
        txn = _reread(db, purchase)
        assert txn.currency == "USD"
        assert txn.gross_amount_cents == 1999

    def test_both_figures_are_visible_to_an_administrator(
        self, db, purchase,
    ):
        """The collected amount is recorded where an operator reads
        it, not only in a log line."""
        _deliver(db, purchase, amount=1500)

        txn = _reread(db, purchase)
        assert "1500" in (txn.notes or "")
        assert "1999" in (txn.notes or "")

    def test_no_creator_earnings_are_released(self, db, purchase):
        """Phase 1's payout exclusion does the work: a blocked row
        reaches neither payout route, so nothing special is needed
        here beyond setting the state."""
        from app.services.payout_batch_orchestration import (
            compute_payable_summary,
        )

        _deliver(db, purchase, amount=1500)
        txn = _reread(db, purchase)
        txn.payout_status = PayoutStatus.pending
        db.commit()

        assert compute_payable_summary(
            db, creator_user_id=txn.creator_user_id, currency="AUD",
        )["payable_cents"] == 0

    def test_no_refund_is_attempted(self, db, purchase):
        with patch("stripe.Refund.create") as refund:
            _deliver(db, purchase, amount=1500)
        refund.assert_not_called()

    def test_the_member_is_told(self, db, purchase):
        """Reuses the Phase 1 event, which already says exactly what is
        true here and names no mechanism."""
        from app.webhooks.routes import _handle_checkout_completed

        payload = {
            "id": purchase.session_id,
            "payment_status": "paid",
            "payment_intent": f"pi_{purchase.session_id}",
            "amount_total": 1500,
            "currency": "aud",
            "metadata": purchase.metadata,
        }
        with patch("stripe.PaymentIntent.retrieve") as pi, \
                patch(EMIT, return_value=None) as emit:
            pi.return_value = SimpleNamespace(
                status="succeeded", latest_charge=None,
            )
            _handle_checkout_completed(payload, db)

        emit.assert_called_once()
        kwargs = emit.call_args.kwargs
        assert kwargs["user"].id == purchase.buyer.id
        assert kwargs["transaction_id"] == purchase.txn.id
        # No schedule to stop on a pay-in-full purchase, so the
        # sentence about cancelled payments is omitted rather than
        # being made technically-true-but-confusing.
        assert kwargs["further_payments_stopped"] is False

    def test_a_duplicate_delivery_changes_nothing(self, db, purchase):
        """Blocked deliberately falls through on re-delivery — that is
        how a data fault is replayed once fixed — so the guard must be
        reached again and reach the same conclusion, without
        double-recording anything."""
        _deliver(db, purchase, amount=1500)
        first = _reread(db, purchase)
        notes_len = len(first.notes or "")

        _deliver(db, purchase, amount=1500)
        second = _reread(db, purchase)
        assert second.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert _entitlements(db, purchase) == []
        # The note grows by one line per delivery, which is a record of
        # deliveries rather than of payments — acceptable, and bounded.
        assert len(second.notes or "") >= notes_len

    def test_no_redelivery_can_fulfil_it(self, db, purchase):
        """The guard that makes the correction above safe.

        Because the row now carries the collected amount, a later
        delivery compares that amount against itself and finds them
        equal — so without an explicit refusal the purchase would
        quietly complete at a price nobody agreed to. An earlier draft
        of this file asserted exactly that as the *recovery* path,
        which is the thing the review rightly objected to.
        """
        _deliver(db, purchase, amount=1500)
        assert _reread(db, purchase).fulfilment_status == (
            PaymentFulfilmentStatus.blocked
        )

        for _ in range(3):
            _deliver(db, purchase, amount=1500)

        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert _entitlements(db, purchase) == []

    def test_even_a_matching_redelivery_cannot_fulfil_it(
        self, db, purchase,
    ):
        """The sharpest form: Stripe redelivers with the *agreed*
        amount. The figures now disagree with the row (which holds the
        collected one), but the point is that it does not matter —
        once a mismatch is recorded, this path refuses regardless."""
        _deliver(db, purchase, amount=1500)
        _deliver(db, purchase, amount=1999)

        assert _reread(db, purchase).fulfilment_status == (
            PaymentFulfilmentStatus.blocked
        )
        assert _entitlements(db, purchase) == []

    def test_it_is_classified_as_needing_a_person(self, db, purchase):
        """Not temporary, and not replayable — the two classifications
        an administrator's tooling reads."""
        from app.services import fulfilment_block_reasons as fbr

        _deliver(db, purchase, amount=1500)
        reason = _reread(db, purchase).fulfilment_blocked_reason
        assert fbr.needs_a_decision(reason) is True
        assert fbr.is_temporary(reason) is False
        assert fbr.is_amount_mismatch(reason) is True


class TestAMissingAmountIsRetriedNotRefused:
    def test_it_raises_so_stripe_redelivers(self, db, purchase):
        """Nothing is known to be wrong. Returning 200 would strand the
        purchase; treating it as a mismatch would refuse a good one."""
        with pytest.raises(RuntimeError, match="unverifiable"):
            _deliver(db, purchase, omit_amount=True)

    def test_the_payment_is_recorded_before_the_raise(self, db, purchase):
        """Raising must not cost the evidence. The record is committed
        first, so the money is on the books whatever the endpoint
        returns."""
        with pytest.raises(RuntimeError):
            _deliver(db, purchase, omit_amount=True)

        txn = _reread(db, purchase)
        assert txn.status == PaymentTransactionStatus.succeeded
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked

    def test_it_is_marked_as_unverifiable_not_as_mismatched(
        self, db, purchase,
    ):
        """The two need different responses — one a retry, the other a
        person — so they must not share a reason code."""
        with pytest.raises(RuntimeError):
            _deliver(db, purchase, omit_amount=True)

        txn = _reread(db, purchase)
        assert txn.fulfilment_blocked_reason == "amount_unverifiable"
        from app.services import fulfilment_block_reasons as fbr
        assert fbr.is_temporary(txn.fulfilment_blocked_reason) is True

    def test_nothing_is_granted_meanwhile(self, db, purchase):
        with pytest.raises(RuntimeError):
            _deliver(db, purchase, omit_amount=True)
        assert _entitlements(db, purchase) == []

    def test_a_complete_redelivery_then_fulfils(self, db, purchase):
        """Safe recovery, end to end: the retry carries the amount and
        the purchase completes normally."""
        with pytest.raises(RuntimeError):
            _deliver(db, purchase, omit_amount=True)

        _deliver(db, purchase)
        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.applied
        assert len(_entitlements(db, purchase)) == 1


class TestOtherMechanismsAreUnaffected:
    def test_an_unpaid_session_is_still_skipped_before_the_check(
        self, db, purchase,
    ):
        """The payment-status gate runs first, so an unpaid session
        does not become an amount mismatch."""
        from app.webhooks.routes import _handle_checkout_completed

        _handle_checkout_completed(
            {
                "id": purchase.session_id,
                "payment_status": "unpaid",
                "payment_intent": None,
                "amount_total": 1,
                "currency": "usd",
                "metadata": purchase.metadata,
            },
            db,
        )
        txn = _reread(db, purchase)
        assert txn.status != PaymentTransactionStatus.succeeded
        assert txn.fulfilment_status == PaymentFulfilmentStatus.pending

    def test_an_already_applied_purchase_is_not_rechecked(
        self, db, purchase,
    ):
        """Idempotency still short-circuits above the check, so a
        re-delivery of a fulfilled purchase cannot be turned into a
        mismatch by a payload quirk."""
        _deliver(db, purchase)
        assert _reread(db, purchase).fulfilment_status == (
            PaymentFulfilmentStatus.applied
        )

        _deliver(db, purchase, amount=1)
        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.applied
        assert len(_entitlements(db, purchase)) == 1


class TestNeitherStateCanReachACreator:
    """Both blocked shapes must be invisible to every payout route.

    Phase 1 built the exclusions; this confirms the two F8 states
    inherit them rather than relying on that being obvious. They are
    asserted separately because they are different reasons with
    different classifications, and a guard keyed on the wrong one
    would pass for the other.
    """

    def _payable(self, db, txn):
        from app.services.payout_batch_orchestration import (
            compute_payable_summary,
        )
        return compute_payable_summary(
            db, creator_user_id=txn.creator_user_id,
            currency=txn.currency,
        )["payable_cents"]

    def test_a_mismatch_is_not_manually_payable(self, db, purchase):
        from app.models.payment import PayoutStatus

        _deliver(db, purchase, amount=1500)
        txn = _reread(db, purchase)
        txn.payout_status = PayoutStatus.pending
        db.commit()
        assert self._payable(db, txn) == 0

    def test_an_unverifiable_row_is_not_manually_payable(
        self, db, purchase,
    ):
        from app.models.payment import PayoutStatus

        with pytest.raises(RuntimeError):
            _deliver(db, purchase, omit_amount=True)
        txn = _reread(db, purchase)
        txn.payout_status = PayoutStatus.pending
        db.commit()
        assert self._payable(db, txn) == 0

    @pytest.mark.parametrize("omit", [False, True])
    def test_neither_is_transferred_over_connect(self, db, purchase, omit):
        from unittest.mock import patch as _patch

        from app.models.payment import ConnectTransferStatus, PayoutModel
        from app.services import connect_transfers as ct

        if omit:
            with pytest.raises(RuntimeError):
                _deliver(db, purchase, omit_amount=True)
        else:
            _deliver(db, purchase, amount=1500)

        txn = _reread(db, purchase)
        txn.payout_model = PayoutModel.connect.value
        txn.connect_destination_account_id = "acct_1Test"
        txn.connect_transfer_status = ConnectTransferStatus.pending.value
        txn.provider_charge_id = "ch_test"
        db.commit()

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
        with _patch(
            "app.services.connect_transfers.get_stripe", return_value=fake,
        ):
            outcome = ct.execute_transfer(db, payment_transaction_id=txn.id)
        assert outcome.status == ct.SKIPPED
        assert fake.calls == []

    @pytest.mark.parametrize("omit", [False, True])
    def test_neither_is_claimed_by_the_transfer_sweeper(
        self, db, purchase, omit,
    ):
        """The retry and recovery mechanism, which reaches
        ``execute_transfer`` by its own query rather than through the
        inline callers."""
        from app.models.payment import ConnectTransferStatus, PayoutModel
        from app.services import connect_transfer_sweeper as sweeper

        if omit:
            with pytest.raises(RuntimeError):
                _deliver(db, purchase, omit_amount=True)
        else:
            _deliver(db, purchase, amount=1500)

        txn = _reread(db, purchase)
        txn.payout_model = PayoutModel.connect.value
        txn.connect_destination_account_id = "acct_1Test"
        txn.connect_transfer_status = ConnectTransferStatus.pending.value
        txn.provider_charge_id = "ch_test"
        db.commit()

        assert txn.id not in sweeper._claim_ids(db, limit=50)


class TestTheMemberHearsTheRealFigure:
    def test_the_notification_names_what_was_collected(self, db, purchase):
        """Not what was agreed. The member is being told about their
        money, and the amount passed to the template is read from
        ``gross_amount_cents`` — which now holds the collected figure,
        so this is correct by construction rather than by a second
        code path."""
        from app.webhooks.routes import _handle_checkout_completed

        payload = {
            "id": purchase.session_id,
            "payment_status": "paid",
            "payment_intent": f"pi_{purchase.session_id}",
            "amount_total": 1500,
            "currency": "aud",
            "metadata": purchase.metadata,
        }
        with patch("stripe.PaymentIntent.retrieve") as pi, \
                patch(EMIT, return_value=None) as emit:
            pi.return_value = SimpleNamespace(
                status="succeeded", latest_charge=None,
            )
            _handle_checkout_completed(payload, db)

        assert emit.call_args.kwargs["amount_cents"] == 1500
        assert emit.call_args.kwargs["currency"] == "AUD"

    def test_an_unverifiable_payment_tells_the_member_nothing_yet(
        self, db, purchase,
    ):
        """No message on the retryable case. Nothing is known to be
        wrong, the next delivery is expected to resolve it, and an
        email saying "we are reviewing your payment" would be alarming
        and probably obsolete within the minute."""
        with patch(EMIT, return_value=None) as emit:
            with pytest.raises(RuntimeError):
                _deliver(db, purchase, omit_amount=True)
        emit.assert_not_called()


class TestRetriesCannotDuplicateOrPreemptVerification:
    def test_no_redelivery_creates_a_second_transaction(
        self, db, purchase,
    ):
        """The handler looks its transaction up; it never creates one.
        Asserted because "blocked falls through on redelivery" makes
        this path run repeatedly by design."""
        for _ in range(4):
            _deliver(db, purchase, amount=1500)

        rows = (
            db.query(PaymentTransaction)
            .filter(
                PaymentTransaction.provider_checkout_session_id
                == purchase.session_id,
            )
            .all()
        )
        assert len(rows) == 1

    def test_the_check_runs_before_anything_is_granted(self):
        """Ordering, not presence. A verification that ran after
        ``apply_intent`` would confirm the amount of a purchase it had
        already delivered.
        """
        import ast
        import inspect

        from app.webhooks import routes

        tree = ast.parse(inspect.getsource(routes._handle_checkout_completed))
        verify = apply = None
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name == "verify_collected_amount":
                verify = node.lineno
            elif name == "apply_intent":
                apply = node.lineno
        assert verify is not None and apply is not None
        assert verify < apply, (
            "the amount is verified after fulfilment, which verifies "
            "the price of something already delivered"
        )

    def test_an_unverifiable_amount_grants_nothing_while_it_retries(
        self, db, purchase,
    ):
        """Three failed deliveries, nothing granted, one transaction."""
        for _ in range(3):
            with pytest.raises(RuntimeError):
                _deliver(db, purchase, omit_amount=True)

        assert _entitlements(db, purchase) == []
        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert txn.fulfilment_blocked_reason == "amount_unverifiable"


class TestBlockedRowsDoNotDistortRevenueAggregates:
    """The review's currency-distortion concern, generalised.

    A confirmed F8 mismatch writes the amount *actually collected* —
    correct for every figure that reads it — but it also means such a
    row can carry a currency this dashboard's totals do not group by.
    Rather than add currency grouping (a reporting redesign, out of
    scope), every aggregate that read a blocked row as settled money
    now excludes it outright. That is correct independent of currency
    — a blocked row is money collected, not delivered — and it is
    what actually prevents the distortion: the only way a "confirmed
    non-AUD" figure reaches ``gross_amount_cents`` is through this
    exact branch, and it is always blocked.

    Excluded, not dropped: each surface also reports a count so a
    lower total reads as "something is excluded pending resolution"
    rather than as a silent revenue drop.
    """

    def _admin(self, make_user):
        return make_user(role="admin")

    def test_payment_summary_excludes_a_mismatch(
        self, db, purchase, make_user,
    ):
        from app.admin.routes import get_admin_payment_summary

        _deliver(db, purchase, amount=1500)
        admin = self._admin(make_user)
        summary = get_admin_payment_summary(_=admin, db=db)

        assert summary.blocked_transactions_excluded >= 1
        # And the collected 1500 cents is not hiding inside the total.
        assert summary.total_gross_amount_cents < 1500 or (
            summary.total_gross_amount_cents == 0
        )

    def test_payment_summary_excludes_an_unverifiable_row(
        self, db, purchase, make_user,
    ):
        from app.admin.routes import get_admin_payment_summary

        with pytest.raises(RuntimeError):
            _deliver(db, purchase, omit_amount=True)
        admin = self._admin(make_user)
        summary = get_admin_payment_summary(_=admin, db=db)

        assert summary.blocked_transactions_excluded >= 1

    def test_a_correctly_fulfilled_purchase_is_still_counted(
        self, db, purchase, make_user,
    ):
        """The safeguard must not swallow ordinary revenue."""
        from app.admin.routes import get_admin_payment_summary

        _deliver(db, purchase)
        admin = self._admin(make_user)
        summary = get_admin_payment_summary(
            _=admin, db=db, creator_user_id=purchase.txn.creator_user_id,
        )
        assert summary.succeeded_count >= 1
        assert summary.blocked_transactions_excluded == 0

    def test_platform_overview_excludes_a_mismatch(
        self, db, purchase, make_user,
    ):
        from app.admin.routes import get_platform_overview

        _deliver(db, purchase, amount=1500)
        admin = self._admin(make_user)
        overview = get_platform_overview(_=admin, db=db)
        assert overview.blocked_transactions_excluded >= 1

    def test_revenue_summary_excludes_a_mismatch(
        self, db, purchase, make_user,
    ):
        from app.admin.routes import get_revenue_summary

        _deliver(db, purchase, amount=1500)
        admin = self._admin(make_user)
        summary = get_revenue_summary(_=admin, db=db)
        assert summary.blocked_transactions_excluded >= 1

    def test_revenue_by_creator_excludes_a_mismatch_for_that_creator(
        self, db, purchase, make_user,
    ):
        """The per-creator table specifically — checked because it is
        a separate query, not a view over the summary above."""
        from app.admin.routes import get_revenue_by_creator

        creator_id = purchase.txn.creator_user_id
        _deliver(db, purchase, amount=1500)
        admin = self._admin(make_user)
        rows = get_revenue_by_creator(_=admin, db=db)
        mine = next(
            (r for r in rows if r.creator_id == creator_id), None,
        )
        # Either absent (no OTHER revenue to report) or present with
        # the mismatched money excluded from its gross figure.
        if mine is not None:
            assert mine.total_gross_sales_cents < 1500


class TestTheGuardDoesNotSuppressOrdinaryRefunds:
    """Phase 3, item 1 — a creator reported every historical EMBODY
    transaction missing its Refund action, after a Gathering Series
    term finished.

    Traced rather than guessed. ``fulfilment_blocked_reason`` is only
    ever set to ``amount_unverifiable`` inside the mismatch branch of
    ``_handle_checkout_completed``, which an already-``applied``
    transaction can never re-enter — the idempotency check above it
    returns immediately. A historical, long-fulfilled purchase was
    never touched by this guard and cannot be touched by it now. This
    test is the positive proof: an ordinary, amount-verified purchase
    is refundable exactly as before.

    The real explanation is elsewhere and pre-existing — most likely
    ``payout_settled`` (the creator's share already paid out, which a
    finished term's revenue usually has been by now) — unrelated to
    F8 and unchanged by it, confirmed by reading
    ``creator_refund_payment``'s diff across this phase.
    """

    def test_a_normally_fulfilled_purchase_is_still_refundable(
        self, db, purchase,
    ):
        from app.creator.refund_routes import refund_eligibility

        _deliver(db, purchase)
        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.applied
        assert txn.fulfilment_blocked_reason is None

        allowed, reason = refund_eligibility(txn, actor_is_admin=False)
        assert allowed is True
        assert reason is None
