"""F2 — a first invoice that is charged but cannot be fulfilled stops
collecting.

The behaviour before this change, recorded in the handler's own log
line: *"Payment stands, no access granted, and the schedule is STILL
COLLECTING."* A creator banned a member while their plan was in flight;
the first instalment cleared; Fresh Collective correctly refused to
write any grants — and then Stripe carried on taking the remaining nine
payments for something the member would never receive.

The approved outcome
--------------------
No access. The payment recorded accurately. Remaining instalments
cancelled automatically. The plan terminal, and **not** revived if
eligibility is later restored. No automatic refund — that stays a human
act, and the money stays with Fresh Collective rather than reaching the
creator (see ``test_blocked_fulfilment_not_transferred.py`` for the
payout half of the same guarantee).

Why these are behavioural tests
-------------------------------
This file replaces the source-inspection assertion in
``test_checkout_membership_safeguard.py`` that required the token
``stripe`` to be absent from this branch. That test pinned a deliberate
decision not to make an unreviewed provider call, and it was correct at
the time. It is replaced rather than deleted because the rule it
encoded has changed: the branch *should* now call Stripe, and what
needs pinning is the outcome, not the absence of a call.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_blocked_first_invoice_is_terminal.py
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import stripe

from app.models.access_pass import AccessPass
from app.models.payment import (
    PaymentFulfilmentStatus,
    PaymentTransaction,
    PaymentTransactionStatus,
)
from app.models.platform import SpaceMembership, SpaceMembershipStatus, SpaceRole
from app.models.purchase_plan import PurchasePlan, PurchasePlanStatus
from app.webhooks.finite_plan_handlers import handle_invoice_payment_succeeded

# Reuse the established first-invoice harness rather than rebuilding it.
from tests.test_finite_plan_first_invoice import (  # noqa: F401
    _invoice,
    primed_plan,
)

CANCEL_TARGET = (
    "app.services.stripe_finite_plan.cancel_finite_subscription_schedule"
)


def _uid(p: str) -> str:
    return f"{p}_{uuid.uuid4().hex[:12]}"


def _make_ineligible(db, primed) -> None:
    """Put the member in the one state that reaches this branch.

    ``membership_undeliverable_reason`` needs **both** halves, and
    getting only the first is how an earlier draft of this file
    silently tested nothing:

    1. a readmission block on the member — a creator removal with
       ``rejoin_blocked``; and
    2. a purchase that genuinely *depends* on membership to deliver.

    The second is narrower than it sounds. Most purchases survive a
    membership refusal untouched — an Offering, a one-time Pathway, a
    standalone ticket, and a Series term pass all deliver without it.
    Only two shapes qualify: membership sold as the product, or an
    Option unlocking a Pathway whose gate reads membership. The plan
    fixture grants a Series pass, so this adds the second shape on top.

    Note the Option's grants are what eligibility reads; fulfilment
    reads ``snapshot_grants_json``, which is untouched. So this changes
    whether the purchase is deliverable, not what it would deliver.
    """
    from app.models.payment_option_grant import (
        GRANT_KIND_PATHWAY,
        PaymentOptionGrant,
    )
    from app.models.platform import Pathway, PathwayType

    pathway = Pathway(
        id=_uid("pw"), space_id=primed.space.id,
        slug=f"pw-{uuid.uuid4().hex[:8]}", title="Members-only Pathway",
        status="active", access_type="included_with_offer",
        pathway_type=PathwayType.guided_experience,
        pricing_mode="payment_options", currency="AUD",
    )
    db.add(pathway)
    db.flush()
    db.add(PaymentOptionGrant(
        id=_uid("pog"),
        payment_option_id=primed.option.id,
        grant_kind=GRANT_KIND_PATHWAY,
        pathway_id=pathway.id,
    ))
    db.add(SpaceMembership(
        id=_uid("sm"),
        space_id=primed.space.id,
        user_id=primed.member.id,
        role=SpaceRole.learner,
        status=SpaceMembershipStatus.removed,
        source="joined",
        removal_kind="creator",
        rejoin_blocked=True,
        removal_note="Pinned by the test.",
    ))
    db.commit()


def _fire_first_invoice(db, primed, *, amount=2000):
    return handle_invoice_payment_succeeded(
        _invoice(
            invoice_id=f"in_{uuid.uuid4().hex[:12]}",
            subscription_id=primed.subscription_id,
            amount=amount,
        ),
        db,
        provider_event_id=f"evt_{uuid.uuid4().hex}",
        event_livemode=False,
    )


def _txns_for(db, primed) -> list[PaymentTransaction]:
    return (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.purchase_plan_id == primed.plan.id)
        .all()
    )


# ---------------------------------------------------------------------------
# The approved outcome
# ---------------------------------------------------------------------------


class TestABlockedFirstInvoiceStopsCollecting:
    def test_the_schedule_is_cancelled(self, db, primed_plan):
        """The change. Before this, the schedule kept collecting."""
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET) as cancel:
            _fire_first_invoice(db, primed_plan)

        cancel.assert_called_once()
        assert cancel.call_args.kwargs["plan"].id == primed_plan.plan.id

    def test_the_plan_becomes_terminal(self, db, primed_plan):
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET):
            _fire_first_invoice(db, primed_plan)
        db.refresh(primed_plan.plan)

        assert primed_plan.plan.status == PurchasePlanStatus.cancelled
        assert primed_plan.plan.cancelled_at is not None
        assert "first_invoice_blocked" in (primed_plan.plan.cancelled_reason or "")

    def test_no_access_is_granted(self, db, primed_plan):
        """The rule that was already right, and must stay right."""
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET):
            _fire_first_invoice(db, primed_plan)

        passes = (
            db.query(AccessPass)
            .filter(AccessPass.user_id == primed_plan.member.id)
            .all()
        )
        assert passes == []

    def test_the_money_is_recorded_accurately(self, db, primed_plan):
        """Blocked is not 'lost'. The payment succeeded and the ledger
        must say so — it is the evidence an operator resolves from."""
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET):
            _fire_first_invoice(db, primed_plan)

        rows = _txns_for(db, primed_plan)
        assert len(rows) == 1
        txn = rows[0]
        assert txn.status == PaymentTransactionStatus.succeeded
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert txn.gross_amount_cents == 2000
        assert txn.fulfilment_blocked_reason

    def test_nothing_is_refunded_automatically(self, db, primed_plan):
        """A webhook must not acquire the power to move money back.
        Refunds stay a human act."""
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET), \
             patch("stripe.Refund.create") as refund:
            _fire_first_invoice(db, primed_plan)

        refund.assert_not_called()
        rows = _txns_for(db, primed_plan)
        assert rows[0].refunded_amount_cents in (0, None)


# ---------------------------------------------------------------------------
# Terminal means terminal
# ---------------------------------------------------------------------------


class TestTheTerminalStateHolds:
    def test_a_later_invoice_does_not_revive_the_plan(self, db, primed_plan):
        """The hazard this guard exists for.

        ``cancelled`` is deliberately absent from the later-instalment
        status tuple, so without an explicit terminal check a late
        invoice falls through to the *first*-invoice path — which ends
        at ``plan.status = active``. An out-of-order webhook could
        therefore have revived a plan that had just been cancelled.
        """
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET):
            _fire_first_invoice(db, primed_plan)
        db.refresh(primed_plan.plan)
        assert primed_plan.plan.status == PurchasePlanStatus.cancelled

        _fire_first_invoice(db, primed_plan)      # a second, later invoice
        db.refresh(primed_plan.plan)
        assert primed_plan.plan.status == PurchasePlanStatus.cancelled

    def test_a_late_invoice_is_recorded_rather_than_discarded(
        self, db, primed_plan,
    ):
        """Refusing to grant is not a reason to refuse to record.

        An earlier draft of this file asserted the opposite — that a
        late invoice created no transaction at all. That was the wrong
        instinct: Stripe has the member's money either way, and a
        payment that exists only in an ERROR log is a payment nobody
        reconciles. It is written like any other instalment and marked
        ``blocked``, which is already the state meaning "collected,
        delivered nothing".
        """
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET):
            _fire_first_invoice(db, primed_plan)
        before = len(_txns_for(db, primed_plan))

        _fire_first_invoice(db, primed_plan, amount=3300)

        rows = _txns_for(db, primed_plan)
        assert len(rows) == before + 1
        late = max(rows, key=lambda r: r.created_at)
        assert late.fulfilment_status == PaymentFulfilmentStatus.blocked
        assert late.fulfilment_blocked_reason == "plan_cancelled_late_invoice"
        assert late.gross_amount_cents == 3300
        assert late.status == PaymentTransactionStatus.succeeded

    def test_the_late_record_is_not_payable(self, db, primed_plan):
        """The reason one word does all the work: ``blocked`` already
        keeps a row out of the manual batch and out of Connect
        transfers, so recording the money cannot leak it to a creator
        for a purchase that delivered nothing."""
        from app.services.payout_batch_orchestration import (
            compute_payable_summary,
        )

        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET):
            _fire_first_invoice(db, primed_plan)
        _fire_first_invoice(db, primed_plan, amount=3300)

        summary = compute_payable_summary(
            db, creator_user_id=primed_plan.creator.id, currency="AUD",
        )
        assert summary["payable_cents"] == 0

    def test_a_truly_duplicate_delivery_records_once(
        self, db, primed_plan,
    ):
        """Same invoice id twice — a redelivery, not a new payment. The
        recorder is keyed on the invoice for exactly this, because the
        situation that produces a late invoice is by definition one
        where Stripe retries.
        """
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET):
            _fire_first_invoice(db, primed_plan)

        late = _invoice(
            invoice_id="in_the_same_one_twice",
            subscription_id=primed_plan.subscription_id,
            amount=3300,
        )
        for _ in range(2):
            handle_invoice_payment_succeeded(
                late, db,
                provider_event_id=f"evt_{uuid.uuid4().hex}",
                event_livemode=False,
            )

        matching = [
            r for r in _txns_for(db, primed_plan)
            if r.provider_invoice_id == "in_the_same_one_twice"
        ]
        assert len(matching) == 1

    def test_restored_eligibility_does_not_revive_it(self, db, primed_plan):
        """Approved explicitly: the cancelled schedule is not revived if
        eligibility comes back. A fresh purchase is the honest route —
        Stripe does not cleanly resurrect a cancelled schedule, and the
        member's original money is still unresolved."""
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET):
            _fire_first_invoice(db, primed_plan)

        # The creator relents.
        db.query(SpaceMembership).filter(
            SpaceMembership.user_id == primed_plan.member.id,
        ).delete()
        db.commit()

        _fire_first_invoice(db, primed_plan)
        db.refresh(primed_plan.plan)

        assert primed_plan.plan.status == PurchasePlanStatus.cancelled
        assert (
            db.query(AccessPass)
            .filter(AccessPass.user_id == primed_plan.member.id)
            .count() == 0
        )

    def test_a_duplicate_delivery_is_a_no_op(self, db, primed_plan):
        """Same invoice twice — neither grants, nor double-records, nor
        cancels twice in a way that matters."""
        _make_ineligible(db, primed_plan)
        invoice = _invoice(
            invoice_id="in_duplicate_delivery",
            subscription_id=primed_plan.subscription_id,
            amount=2000,
        )
        with patch(CANCEL_TARGET):
            for _ in range(2):
                handle_invoice_payment_succeeded(
                    invoice, db,
                    provider_event_id=f"evt_{uuid.uuid4().hex}",
                    event_livemode=False,
                )
        db.refresh(primed_plan.plan)

        assert primed_plan.plan.status == PurchasePlanStatus.cancelled
        assert len(_txns_for(db, primed_plan)) == 1


# ---------------------------------------------------------------------------
# Provider failure, and durable recovery
# ---------------------------------------------------------------------------


class TestProviderFailureIsRecoverable:
    def test_the_block_survives_a_failed_cancellation(self, db, primed_plan):
        """The block is committed before the provider is called, so
        Stripe being unreachable cannot lose the fact that money bought
        nothing."""
        _make_ineligible(db, primed_plan)
        with patch(
            CANCEL_TARGET,
            side_effect=stripe.APIConnectionError("transient network"),
        ):
            _fire_first_invoice(db, primed_plan)

        rows = _txns_for(db, primed_plan)
        assert len(rows) == 1
        assert rows[0].fulfilment_status == PaymentFulfilmentStatus.blocked
        assert rows[0].status == PaymentTransactionStatus.succeeded

    def test_a_failed_cancellation_does_not_claim_the_plan_is_cancelled(
        self, db, primed_plan,
    ):
        """The one lie that would matter. If Stripe is still collecting,
        the local row must say the plan is still live — otherwise the
        schedule is hidden from everyone looking for it."""
        _make_ineligible(db, primed_plan)
        with patch(
            CANCEL_TARGET,
            side_effect=stripe.APIConnectionError("transient network"),
        ):
            _fire_first_invoice(db, primed_plan)
        db.refresh(primed_plan.plan)

        assert primed_plan.plan.status != PurchasePlanStatus.cancelled
        assert primed_plan.plan.cancelled_at is None

    def test_the_failure_is_visible_to_the_f2_reconciliation_query(
        self, db, primed_plan,
    ):
        """Durable recovery without new machinery: a blocked transaction
        whose plan is still live is exactly what the Phase 0
        reconciliation check looks for, and an operator finishes the job
        through the existing admin plan-cancel endpoint."""
        from sqlalchemy import text

        _make_ineligible(db, primed_plan)
        with patch(
            CANCEL_TARGET,
            side_effect=stripe.APIConnectionError("transient network"),
        ):
            _fire_first_invoice(db, primed_plan)

        found = db.execute(text("""
            SELECT t.id
              FROM payment_transactions t
              JOIN purchase_plans p ON p.id = t.purchase_plan_id
             WHERE t.fulfilment_status = 'blocked'
               AND t.status = 'succeeded'
               AND p.status IN ('pending_setup','active','payment_problem','suspended')
               AND p.id = :plan_id
        """), {"plan_id": primed_plan.plan.id}).all()

        assert len(found) == 1

    def test_a_retry_completes_the_outstanding_cancellation(
        self, db, primed_plan,
    ):
        """Safe retry. The second attempt finishes what the first could
        not, and the helper is idempotent at Stripe either way."""
        _make_ineligible(db, primed_plan)
        with patch(
            CANCEL_TARGET,
            side_effect=stripe.APIConnectionError("transient network"),
        ):
            _fire_first_invoice(db, primed_plan)
        db.refresh(primed_plan.plan)
        assert primed_plan.plan.status != PurchasePlanStatus.cancelled

        # The operator's retry, through the existing convergent path.
        from app.services.finite_plan_lifecycle import cancel_plan_by_admin
        from datetime import datetime

        with patch(CANCEL_TARGET) as cancel:
            cancel_plan_by_admin(
                db,
                plan=primed_plan.plan,
                admin_user_id=primed_plan.creator.id,
                reason="first_invoice_blocked",
                note=None,
                now=datetime.utcnow(),
            )
        db.commit()
        db.refresh(primed_plan.plan)

        cancel.assert_called_once()
        assert primed_plan.plan.status == PurchasePlanStatus.cancelled


# ---------------------------------------------------------------------------
# The happy path is unchanged
# ---------------------------------------------------------------------------


class TestEligiblePurchasesAreUnaffected:
    def test_an_eligible_first_invoice_still_activates_and_grants(
        self, db, primed_plan,
    ):
        """The guard must be narrow. No ban, so nothing changes: the
        plan activates, the pass is written, and Stripe is never asked
        to cancel anything."""
        with patch(CANCEL_TARGET) as cancel:
            _fire_first_invoice(db, primed_plan)
        db.refresh(primed_plan.plan)

        cancel.assert_not_called()
        assert primed_plan.plan.status == PurchasePlanStatus.active
        assert primed_plan.plan.installments_paid == 1

        rows = _txns_for(db, primed_plan)
        assert len(rows) == 1
        assert rows[0].fulfilment_status == PaymentFulfilmentStatus.applied
        assert (
            db.query(AccessPass)
            .filter(AccessPass.user_id == primed_plan.member.id)
            .count() == 1
        )


# ---------------------------------------------------------------------------
# The member is told — F2's last requirement
# ---------------------------------------------------------------------------
#
# Split deliberately into two levels, because the test harness cannot
# carry one end-to-end assertion honestly.
#
# Every backend test runs inside one transaction with savepoints. The
# blocked branch commits the block *first* — on purpose, so the durable
# record that the money bought nothing survives a provider failure a
# line later — and that commit closes the harness's outer transaction
# context. ``comms.emit`` then opens a SAVEPOINT for its dedupe insert
# and raises ``Can't operate on closed transaction``. In production,
# where the session is not wrapped that way, the same sequence is
# ordinary.
#
# Rather than weaken the handler to suit the harness, or write one test
# that passes for the wrong reason, the two halves are asserted where
# each can be asserted truthfully:
#
#   1. **Wiring** — the handler calls the emitter, once, with the right
#      arguments. This is where ``further_payments_stopped`` is pinned
#      to a *confirmed* cancellation, which is the half that could tell
#      a member a lie.
#   2. **Content** — the resolver and template are run against a real
#      event. This is where the forbidden sentences are pinned.


EMIT_TARGET = (
    "app.services.purchase_lifecycle_emit.emit_collected_not_delivered"
)


class TestTheHandlerNotifiesTheBuyer:
    def test_it_emits_once(self, db, primed_plan):
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET), patch(EMIT_TARGET, return_value=None) as emit:
            _fire_first_invoice(db, primed_plan)
        emit.assert_called_once()
        kwargs = emit.call_args.kwargs
        assert kwargs["user"].id == primed_plan.member.id
        assert kwargs["plan"].id == primed_plan.plan.id

    def test_it_reports_the_amount_actually_collected(
        self, db, primed_plan,
    ):
        """The figure comes off the transaction just written, not off
        the plan's nominal instalment — they are the same here because
        the handler refuses an invoice whose total disagrees with the
        plan, which is itself worth knowing: a mismatched amount never
        reaches this branch at all.
        """
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET), patch(EMIT_TARGET, return_value=None) as emit:
            _fire_first_invoice(db, primed_plan)
        kwargs = emit.call_args.kwargs
        assert kwargs["amount_cents"] == 2000
        assert kwargs["currency"] == "AUD"

    def test_stopped_is_true_only_on_a_confirmed_cancellation(
        self, db, primed_plan,
    ):
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET), patch(EMIT_TARGET, return_value=None) as emit:
            _fire_first_invoice(db, primed_plan)
        assert emit.call_args.kwargs["further_payments_stopped"] is True

    def test_stopped_is_false_when_the_provider_refused(
        self, db, primed_plan,
    ):
        """The assertion that stops the member being told their
        payments have stopped while Stripe is still collecting."""
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET, side_effect=RuntimeError("stripe down")), \
                patch(EMIT_TARGET, return_value=None) as emit:
            _fire_first_invoice(db, primed_plan)
        assert emit.call_args.kwargs["further_payments_stopped"] is False

    def test_an_eligible_purchase_sends_no_such_message(
        self, db, primed_plan,
    ):
        with patch(EMIT_TARGET, return_value=None) as emit:
            _fire_first_invoice(db, primed_plan)
        emit.assert_not_called()

    def test_a_comms_failure_does_not_undo_the_financial_record(
        self, db, primed_plan,
    ):
        """The block and the cancellation are the load-bearing parts.
        A raised exception here would make Stripe retry a webhook whose
        financial work was already done."""
        _make_ineligible(db, primed_plan)
        with patch(CANCEL_TARGET), patch(
            EMIT_TARGET, side_effect=RuntimeError("comms down"),
        ):
            _fire_first_invoice(db, primed_plan)

        db.refresh(primed_plan.plan)
        assert primed_plan.plan.status == PurchasePlanStatus.cancelled
        txn = max(_txns_for(db, primed_plan), key=lambda r: r.created_at)
        assert txn.fulfilment_status == PaymentFulfilmentStatus.blocked


def _rendered(db, *, stopped: bool, amount=2000):
    """Run the real resolver and the real template over a real event.

    Built directly rather than through the handler, for the harness
    reason described above. The payload is the one
    ``emit_collected_not_delivered`` constructs.
    """
    from app.comms.models import CommunicationEvent
    from app.comms.routing.resolvers.purchases import (
        CollectedNotDeliveredResolver,
    )
    from app.comms.templates.purchases import (
        CollectedNotDeliveredEmailTemplate,
    )

    event = CommunicationEvent(
        id=f"ce_{uuid.uuid4().hex[:16]}",
        event_type="purchase.collected_not_delivered",
        topic_key="purchases", category_key="transactional",
        source_type="fresh_collective", priority_hint="immediate",
        actor_user_id="u_buyer",
        payload={
            "first_name": "Sam",
            "experience_name": "Morning Practice",
            "amount_cents": amount, "currency": "AUD",
            "further_payments_stopped": stopped,
        },
    )
    recipients = CollectedNotDeliveredResolver().resolve(db, event)
    assert len(recipients) == 1, "the buyer is the only recipient"
    assert recipients[0].user_id == "u_buyer"
    return CollectedNotDeliveredEmailTemplate().render(
        db, event, recipients[0],
    ).body_text.lower()


class TestWhatTheMessageSays:
    def test_it_states_the_five_required_facts(self, db):
        body = _rendered(db, stopped=True)
        assert "went through" in body          # payment was collected
        assert "weren't able to complete" in body
        assert "no access has been granted" in body
        assert "will be in touch" in body
        assert "don't try to buy it again" in body

    def test_it_names_the_amount_collected(self, db):
        assert "aud 45.00" in _rendered(db, stopped=True, amount=4500)

    def test_it_never_claims_a_refund(self, db):
        """The single most damaging thing this email could say, and the
        precise reason the nearest existing event could not be reused:
        ``collective.membership.purchase_undeliverable`` opens with
        "we're returning your payment in full"."""
        body = _rendered(db, stopped=True)
        assert "hasn't been refunded" in body
        assert "on its way" not in body
        assert "returning your payment" not in body
        assert "refund of" not in body

    def test_it_states_the_cancellation_only_when_it_happened(self, db):
        """Phrased as a completed action on their schedule, not as a
        prediction: "no further payments will be taken" is a promise
        about the future that a redone cancellation could falsify,
        while "your remaining scheduled payments have been cancelled"
        states what was actually done.
        """
        assert (
            "your remaining scheduled payments have been cancelled"
            in _rendered(db, stopped=True)
        )

    def test_it_stays_silent_when_the_cancellation_failed(self, db):
        """The schedule genuinely is still live. Saying otherwise would
        be discovered false at the next instalment, so the sentence is
        omitted rather than softened — while the rest of the message,
        which the member needs either way, is unchanged."""
        body = _rendered(db, stopped=False)
        assert "have been cancelled" not in body
        assert "no further payments" not in body
        assert "no access has been granted" in body
        assert "will be in touch" in body

    def test_it_discloses_no_moderation_reason(self, db):
        """Why the member became ineligible is the creator's decision
        to communicate, not a billing email's. The reason code never
        enters the payload, so it cannot leak through a later template
        change either."""
        body = _rendered(db, stopped=True)
        for leak in ("removed", "banned", "blocked", "ineligible", "rejoin"):
            assert leak not in body, f"email leaks {leak!r}"

    def test_the_event_cannot_be_silenced_by_a_preference(self):
        """Somebody's money was taken for something they did not get.
        The only person who would not know is the person who paid."""
        from app.comms.registry import TRANSACTIONAL_EVENT_TYPES

        assert "purchase.collected_not_delivered" in TRANSACTIONAL_EVENT_TYPES
