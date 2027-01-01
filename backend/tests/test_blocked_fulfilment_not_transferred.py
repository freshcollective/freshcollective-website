"""F2 — a purchase that delivered nothing does not pay its creator.

The gap this closes, stated plainly: ``payout_batch_orchestration``
already refuses to put a ``fulfilment_status='blocked'`` transaction in
the **manual** payout queue, with the reasoning written into its SQL —
*"Stripe took the money and Fresh Collective wrote no grants at all —
the buyer received nothing. Paying a creator for it would pay for an
undelivered purchase."* That guard existed on the manual side only.
**Nothing stopped the Connect path sending the same money.**

Why it was reachable rather than theoretical
--------------------------------------------
On the finite-plan first invoice, ``mark_transfer_owed`` runs at
``finite_plan_handlers.py:1190`` — *before* eligibility is tested and
the block is recorded at ``:1254``. So a row legitimately becomes
``connect_transfer_status='pending'`` (owed) and only afterwards
becomes ``blocked``. The sweeper's claim predicate filtered on
``payout_model``, ``connect_transfer_status``, ``provider_transfer_id``
and an open dispute — never on fulfilment. A Connect-routed creator
would have been paid for a purchase the member never received.

Not currently reachable in production, because Connect routing is a
per-creator admin decision and no creator has it enabled. That is why
this is preventative rather than an incident — but it is latent, and it
becomes live the day Connect is switched on for anybody.

What is asserted here
---------------------
Behaviour, not source text: every test drives the real
``execute_transfer`` or the real sweeper against a real row, and
patches only ``Transfer.create`` — the one call that would otherwise
move money. The central assertion is that **Stripe is never asked to
transfer**, which is the financial outcome, rather than that some
guard function was consulted.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_blocked_fulfilment_not_transferred.py
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest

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
from app.services import connect_transfer_sweeper as sweeper
from app.services import connect_transfers as ct

ACCT = "acct_1ConnectReady"
CHARGE = "ch_testcharge"
TRANSFER_TARGET = "app.services.connect_transfers.get_stripe"


def _txn(db, **overrides) -> PaymentTransaction:
    """A Connect-routed, paid, transfer-owed row unless overridden.

    Mirrors the helper in ``test_connect_transfers.py`` so the two files
    describe the same kind of row — the only deliberate difference is
    that callers here vary ``fulfilment_status``.
    """
    values = {
        "id": f"txn_{uuid.uuid4().hex[:20]}",
        "transaction_type": PaymentTransactionType.member_payment_option_purchase,
        "status": PaymentTransactionStatus.succeeded,
        "payment_provider": PaymentProvider.stripe,
        "currency": "AUD",
        "gross_amount_cents": 10000,
        "platform_fee_basis_points": 800,
        "platform_fee_cents": 800,
        "net_creator_amount_cents": 9200,
        "net_platform_amount_cents": 800,
        "processing_fee_cents": 200,
        "payout_status": PayoutStatus.not_applicable,
        "stripe_mode": "test",
        "payout_model": PayoutModel.connect.value,
        "connect_destination_account_id": ACCT,
        "connect_transfer_status": ConnectTransferStatus.pending.value,
        "provider_charge_id": CHARGE,
        "provider_payment_intent_id": "pi_test",
        "fulfilment_status": PaymentFulfilmentStatus.applied,
    }
    values.update(overrides)
    row = PaymentTransaction(**values)
    db.add(row)
    db.commit()
    return row


class _FakeStripe:
    """Records ``Transfer.create`` calls; never contacts Stripe."""

    def __init__(self):
        self.calls: list[dict] = []
        outer = self

        class _Transfer:
            @staticmethod
            def create(**kwargs):
                outer.calls.append(kwargs)
                return {"id": f"tr_{uuid.uuid4().hex[:16]}"}

        self.Transfer = _Transfer


def _patched(fake):
    return patch(TRANSFER_TARGET, return_value=fake)


# ---------------------------------------------------------------------------
# The guard itself
# ---------------------------------------------------------------------------


class TestABlockedPurchaseIsNotTransferred:
    def test_no_money_leaves_for_a_blocked_transaction(self, db):
        """The financial assertion, and the reason this file exists."""
        txn = _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked)
        fake = _FakeStripe()
        with _patched(fake):
            outcome = ct.execute_transfer(db, payment_transaction_id=txn.id)

        assert fake.calls == [], "Stripe was asked to move money for an undelivered purchase"
        assert outcome.status == ct.SKIPPED
        assert "blocked" in (outcome.detail or "")

    def test_the_transfer_stays_owed_rather_than_being_written_off(self, db):
        """Skipped, not failed. The money is still the creator's if the
        block is resolved — refusing to send it now must not decide that
        it is never sent."""
        txn = _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked)
        with _patched(_FakeStripe()):
            ct.execute_transfer(db, payment_transaction_id=txn.id)
        db.refresh(txn)

        assert txn.connect_transfer_status == ConnectTransferStatus.pending.value
        assert txn.provider_transfer_id is None

    def test_resolving_the_block_makes_it_sendable_again_by_itself(self, db):
        """The self-healing property. No clearing step, no flag to
        forget — the guard reads the current fulfilment state, so
        applying fulfilment is the whole remedy."""
        txn = _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked)
        fake = _FakeStripe()
        with _patched(fake):
            assert ct.execute_transfer(db, payment_transaction_id=txn.id).status == ct.SKIPPED

        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        db.commit()

        with _patched(fake):
            outcome = ct.execute_transfer(db, payment_transaction_id=txn.id)

        assert len(fake.calls) == 1
        assert outcome.status != ct.SKIPPED
        db.refresh(txn)
        assert txn.provider_transfer_id is not None

    @pytest.mark.parametrize(
        "status", [PaymentFulfilmentStatus.applied, PaymentFulfilmentStatus.pending],
    )
    def test_an_unblocked_transaction_still_transfers(self, db, status):
        """The guard must be narrow. Only ``blocked`` withholds — a
        pending fulfilment is not a refusal, and applied is the normal
        case this whole path exists for."""
        txn = _txn(db, fulfilment_status=status)
        fake = _FakeStripe()
        with _patched(fake):
            outcome = ct.execute_transfer(db, payment_transaction_id=txn.id)

        assert len(fake.calls) == 1
        assert outcome.status != ct.SKIPPED

    def test_the_amount_is_untouched_by_the_guard(self, db):
        """Refusing to send must not alter what is owed."""
        txn = _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked)
        with _patched(_FakeStripe()):
            ct.execute_transfer(db, payment_transaction_id=txn.id)
        db.refresh(txn)

        assert txn.net_creator_amount_cents == 9200
        assert txn.transfer_amount_cents is None
        assert txn.platform_fee_cents == 800


# ---------------------------------------------------------------------------
# The sweeper — the path that would actually have sent it
# ---------------------------------------------------------------------------


class TestTheSweeperDoesNotClaimIt:
    def test_a_blocked_row_is_not_claimed(self, db):
        """The claim predicate is where the manual queue already has this
        rule; this is the Connect side of the same condition."""
        blocked = _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked)
        claimed = sweeper._claim_ids(db, limit=50)
        assert blocked.id not in claimed

    def test_an_applied_row_beside_it_is_still_claimed(self, db):
        """Proves the exclusion is the fulfilment state and not something
        incidental to the fixture."""
        blocked = _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked)
        ok = _txn(db, fulfilment_status=PaymentFulfilmentStatus.applied)
        claimed = sweeper._claim_ids(db, limit=50)

        assert ok.id in claimed
        assert blocked.id not in claimed

    def test_the_row_returns_to_the_queue_when_the_block_clears(self, db):
        """Query condition rather than a held flag — the same reasoning
        ``payout_batch_orchestration`` records for the manual queue."""
        txn = _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked)
        assert txn.id not in sweeper._claim_ids(db, limit=50)

        txn.fulfilment_status = PaymentFulfilmentStatus.applied
        db.commit()

        assert txn.id in sweeper._claim_ids(db, limit=50)


# ---------------------------------------------------------------------------
# Defence in depth
# ---------------------------------------------------------------------------


class TestBothLayersHoldIndependently:
    def test_execute_transfer_refuses_even_when_the_claim_is_bypassed(self, db):
        """Two inline callers — the finite-plan handler and the purchase
        webhook — call ``execute_transfer`` directly and never go through
        the sweeper's query. The lock-level guard is what covers them, so
        it is asserted without the sweeper in the picture at all.

        This is also the ordering defence: on the first invoice the row
        is marked owed *before* the block is recorded, so only a check
        that re-reads under the lock sees the truth.
        """
        txn = _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked)
        fake = _FakeStripe()
        with _patched(fake):
            outcome = ct.execute_transfer(db, payment_transaction_id=txn.id)

        assert fake.calls == []
        assert outcome.status == ct.SKIPPED

    def test_a_blocked_row_is_also_absent_from_the_manual_payable_queue(
        self, db, make_user,
    ):
        """The pre-existing half of the rule, asserted here so the two
        payout routes are seen to agree in one place. If either side is
        ever relaxed, this file fails — which is the point of pinning a
        rule that is now implemented twice."""
        from app.services.payout_batch_orchestration import compute_payable_summary

        creator = make_user(role="creator")
        common = dict(
            payout_model=PayoutModel.manual.value,
            payout_status=PayoutStatus.pending,
            connect_transfer_status=ConnectTransferStatus.not_applicable.value,
            connect_destination_account_id=None,
            creator_user_id=creator.id,
        )
        _txn(db, fulfilment_status=PaymentFulfilmentStatus.blocked, **common)

        blocked_only = compute_payable_summary(
            db, creator_user_id=creator.id, currency="AUD",
        )
        assert blocked_only["payable_cents"] == 0
        assert blocked_only["transaction_count"] == 0

        # And an applied row for the same creator is payable, so the zero
        # above is the fulfilment state rather than an empty query.
        _txn(db, fulfilment_status=PaymentFulfilmentStatus.applied, **common)
        with_applied = compute_payable_summary(
            db, creator_user_id=creator.id, currency="AUD",
        )
        assert with_applied["payable_cents"] == 9200
        assert with_applied["transaction_count"] == 1
