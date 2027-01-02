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
        assert txn.fulfilment_blocked_reason == "amount_mismatch"
        assert _entitlements(db, purchase) == []

    def test_a_currency_mismatch_blocks_fulfilment(self, db, purchase):
        _deliver(db, purchase, currency="usd")

        txn = _reread(db, purchase)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert txn.fulfilment_blocked_reason == "amount_mismatch"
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

    def test_the_expected_figure_is_not_overwritten(self, db, purchase):
        """``gross_amount_cents`` is the snapshot of what was agreed.
        Replacing it with the collected figure would destroy the
        evidence of the discrepancy and quietly make the purchase
        'correct'."""
        _deliver(db, purchase, amount=1500)
        assert _reread(db, purchase).gross_amount_cents == 1999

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

    def test_resolving_it_by_correcting_the_snapshot_fulfils_on_replay(
        self, db, purchase,
    ):
        """The recovery path, and the reason ``blocked`` rather than a
        terminal refusal: an administrator who establishes that the
        collected amount is the right one corrects the record, and the
        next delivery fulfils normally."""
        _deliver(db, purchase, amount=1500)
        assert _reread(db, purchase).fulfilment_status == (
            PaymentFulfilmentStatus.blocked
        )

        txn = _reread(db, purchase)
        txn.gross_amount_cents = 1500
        db.commit()

        _deliver(db, purchase, amount=1500)
        assert _reread(db, purchase).fulfilment_status == (
            PaymentFulfilmentStatus.applied
        )
        assert len(_entitlements(db, purchase)) == 1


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
